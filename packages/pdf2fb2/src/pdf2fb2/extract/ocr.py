"""Этап 9: страницы без текстового слоя (скан) или с испорченным слоем (шрифты без Unicode).

Два независимых распознавания одной страницы:

- **tesseract** (локально, бесплатно) — строки с координатами, но с ошибками (путает латиницу
  и кириллицу, не знает дореформенной орфографии);
- **VLM** (qwen через Zen, ~$0.0007/стр.) — точный текст строка в строку, но без координат и
  без гарантии, что ничего не пропущено и не выдумано.

Строки сопоставляются строка к строке по похожести букв — по порядку, потом вне порядка
(поле, колонтитул, колонки tesseract и VLM читают по-разному), остаток — по словам (`merge_lines`):
строка tesseract получает текст VLM, а доля подтверждённых слов — проверка обоих. Строка,
которую увидел только tesseract, остаётся с его текстом (VLM пропустил); текст строки только VLM
дописывается к соседней (tesseract пропустил). Дальше страница идёт по обычному конвейеру, как
с текстовым слоем.

Какие страницы распознавать: скан без слоя (в слое меньше 30 букв — знаки препинания и
цифры не в счёт: бывает слой, где кириллица потеряна в однобайтовой кодировке и остались
одни «,.-1»), испорченный слой (меньше 60% букв — латиница или кириллица) и скан с чужим
плохим слоем (`foreign_layer`: tesseract выборки страниц не совпадает со слоем).
"""

from __future__ import annotations

import os
import re
import statistics
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import combinations, product
from pathlib import Path

import pymupdf

from pdf2fb2.extract.textlayer import analyze
from pdf2fb2.llm.client import BudgetExceeded, Client, LLMError, NotCached
from pdf2fb2.model.ir import BODY, Doc, Line, Span, Tick

DPI_TESS = 300
DPI_VLM = 150
# доля слов tesseract, подтверждённых VLM, ниже которой страница — под подозрение. Порог
# низкий: tesseract не знает дореформенной орфографии и путает алфавиты, а VLM прав
WEAK = 0.5

PROMPT = """Перепиши текст страницы дословно, строка в строку: каждая напечатанная строка —
отдельной строкой ответа, в том же порядке, с переносами слов как в оригинале (дефис в конце
строки).
Если текст в две колонки — сначала вся левая колонка сверху вниз, потом вся правая; строки
двух колонок не соединяй.
Ничего не пропускай, не исправляй и не добавляй. Сохраняй орфографию оригинала, в том числе
дореформенную (ѣ, і, ъ, ѳ). Колонтитул и номер страницы тоже перепиши. Без Markdown и пояснений."""
# прежние промпты: их ответы лежат в кэше моделей, по ним сведение строк пересобирается без
# нового распознавания (`cache_only`). До 23c — без строки о колонках
PROMPTS_BEFORE = (
    """Перепиши текст страницы дословно, строка в строку: каждая напечатанная строка —
отдельной строкой ответа, в том же порядке, с переносами слов как в оригинале (дефис в конце
строки).
Ничего не пропускай, не исправляй и не добавляй. Сохраняй орфографию оригинала, в том числе
дореформенную (ѣ, і, ъ, ѳ). Колонтитул и номер страницы тоже перепиши. Без Markdown и пояснений.""",
)
# версия сведения строк tesseract и VLM — в имени кэша распознавания. Кэш прежней версии
# пересобирается из ответов VLM в кэше моделей, без оплаты (`Job.ocr`)
MERGE_VERSION = 2


@dataclass
class TLine:
    """Строка tesseract в координатах страницы PDF (пункты)."""

    bbox: tuple[float, float, float, float]
    text: str


@dataclass
class OcrResult:
    pages: list[int] = field(default_factory=list)
    words: int = 0  # слов tesseract
    matched: int = 0  # из них подтверждены VLM
    tess_only: int = 0  # строк, оставшихся с текстом tesseract
    weak_pages: list[str] = field(default_factory=list)  # «стр. N: 62%»
    cost: float = 0.0
    errors: list[str] = field(default_factory=list)


# --- какие страницы -----------------------------------------------------------------

SCAN_LETTERS = 30  # букв слоя на странице-картинке меньше — скан без слоя
# чужой слой скана: столько страниц выборки распознаёт tesseract; медиана совпадения слов
# (в обе стороны, меньшая доля) ниже LAYER_BAD — слой плохой, все страницы скана со слоем
# распознаются заново. Рабочий набор (2026-12-25): хороший слой 0.79–0.89 (Google со
# склеенными словами, Викитека), чужой — 0.04–0.65 (IA по дореформенному тексту, синтетика)
LAYER_SAMPLE = 6
LAYER_BAD = 0.7
LAYER_MIN_WORDS = 25  # меньше слов и в слое, и на картинке — страница не оценивается
# дореформенный слой (ѣ, і, ѳ, ѵ — не меньше LAYER_OLD букв выборки): tesseract (rus) этих
# букв не знает, и слово, верное в слое, у него выходит с ошибкой — сверка учитывает его
# обычные замены (`_old_forms`, 23c2), а порог выше: LAYER_BAD_OLD. Синтетика: слой с 0–6%
# испорченных слов — 0.87–0.94 (без поправки 0.77–0.91), с 19–30% — 0.57–0.72. Слой
# дореформенного текста без этих букв (IA) сверяется как прежде: «ъ» вместо «ѣ» — его ошибка
LAYER_OLD = 0.003
LAYER_BAD_OLD = 0.75
_OLD_LETTERS = frozenset("ѣіѳѵ")


def pages_to_ocr(doc: Doc) -> list[int]:
    """Сканы (картинка на полстраницы и в слое меньше SCAN_LETTERS букв) и страницы с
    испорченным слоем (меньше 60% букв — латиница/кириллица)."""
    good: dict[int, int] = {}
    alpha: dict[int, int] = {}
    for ln in doc.lines:
        for ch in ln.text:
            if ch == "\ufffd" or ch.isalpha():
                alpha[ln.page] = alpha.get(ln.page, 0) + 1
                lo = ch.lower()
                if "a" <= lo <= "z" or "а" <= lo <= "я" or lo == "ё":
                    good[ln.page] = good.get(ln.page, 0) + 1
    out = []
    for p in doc.pages:
        n = alpha.get(p.index, 0)
        scan = p.scanned or (not p.ocr and p.image_cover > 0.5 and n < SCAN_LETTERS)
        if scan or (n >= 50 and good.get(p.index, 0) / n < 0.6):
            out.append(p.index)
    return out


def layer_scan_pages(doc: Doc) -> list[int]:
    """Страницы-картинки со слоем, которые сами по себе не идут в OCR: кандидаты на чужой
    слой."""
    own = set(pages_to_ocr(doc))
    return [p.index for p in doc.pages if p.image_cover > 0.5 and not p.ocr and p.index not in own]


@dataclass
class LayerCheck:
    pages: list[int] = field(default_factory=list)  # распознать заново (слой плохой)
    sampled: int = 0  # страниц выборки оценено
    agreement: float | None = None  # медиана совпадения слоя с tesseract
    old: bool = False  # слой дореформенный — сверка с поправкой на ошибки tesseract


def _old_forms(w: str):
    """Чем могло быть слово tesseract в дореформенной орфографии (после `norm_words`: ѣ → е,
    і → и, ъ на конце снят), от меньшего числа замен к большему. tesseract (rus) читает ѣ
    как «ь», «ъ», «б», «в» или «ы», ъ на конце — как «ь», і — как латинскую i, «й», «ні» —
    как «ш» или теряет её («свиданя»), г — как латинскую r."""
    pos = [i for i, ch in enumerate(w) if ch in _OLD_ALT][:5]
    seen = {w}
    for k in range(1, min(3, len(pos)) + 1):
        for sub in combinations(pos, k):
            for alt in product(*(_OLD_ALT[w[i]] for i in sub)):
                s = list(w)
                for i, a in zip(sub, alt, strict=True):
                    s[i] = a
                v = "".join(s)
                if v not in seen:
                    seen.add(v)
                    yield v
    for i in range(1, len(w)):  # пропущенная і перед гласной
        if w[i] in "аеюяо" and w[i - 1] not in "аеиоуыэюя":
            v = w[:i] + "и" + w[i:]
            if v not in seen:
                seen.add(v)
                yield v


# замены tesseract по дореформенному тексту → буквы после `norm_words`: «ь» — это и ѣ, и
# ъ на конце (снят); «ш» — «ні», «ю» — «кі»
_OLD_ALT = {
    "ь": ("е", ""),
    "ъ": ("е",),
    "б": ("е",),
    "в": ("е",),
    "ы": ("е",),
    "й": ("и",),
    "i": ("и",),
    "u": ("и",),
    "r": ("г",),
    "ш": ("ни",),
    "ю": ("ки",),
}


def layer_agreement(img: list[str], lay: list[str], old: bool = False) -> float:
    """Совпадение слов картинки (tesseract) и слоя: меньшая из двух долей, слова сопоставлены
    один к одному. `old` — слой дореформенный: слово tesseract, не найденное в слое как есть,
    ищется в слое в одной из своих дореформенных форм (`_old_forms`)."""
    from pdf2fb2.checks.witness import MIN_LEN

    if old:  # «такь» — это «такъ», а в слое короткие слова не считаются
        img = [w for w in img if len(w.rstrip("ьъ")) >= MIN_LEN]
    pool = Counter(lay)
    rest = []
    n = 0
    for w in img:
        if pool[w] > 0:
            pool[w] -= 1
            n += 1
        else:
            rest.append(w)
    for w in rest if old else []:
        for v in _old_forms(w):
            if pool[v] > 0:
                pool[v] -= 1
                n += 1
                break
    return min(n / len(img) if img else 1.0, n / len(lay) if lay else 1.0)


def foreign_layer(doc: Doc, pdf_path: Path, cache: Path | None = None) -> LayerCheck:
    """Чужой OCR-слой скана: tesseract выборки страниц-картинок против их слоя. Если
    совпадение слов (медиана, меньшая из двух долей; у дореформенного слоя — с поправкой на
    ошибки tesseract, `layer_agreement`) ниже LAYER_BAD (LAYER_BAD_OLD) — все такие страницы
    распознаются заново. tesseract тот же, что у свидетеля «сверка с картинкой», и кэш
    общий (`cache` — папка свидетеля): страницы выборки не распознаются дважды."""
    from pdf2fb2.checks.witness import norm_words, tess_pages

    cand = layer_scan_pages(doc)
    lines = doc.page_lines()
    texts = {p: "\n".join(ln.text for ln in lines.get(p, [])) for p in cand}
    rich = [p for p in cand if len(texts[p].strip()) >= 200]
    if not rich:
        return LayerCheck()
    k = min(LAYER_SAMPLE, len(rich))
    pick = sorted({rich[(2 * i + 1) * len(rich) // (2 * k)] for i in range(k)})
    letters = [ch.lower() for p in pick for ch in texts[p] if ch.isalpha()]
    old = sum(ch in _OLD_LETTERS for ch in letters) >= LAYER_OLD * max(1, len(letters))
    tess = tess_pages(pdf_path, pick, cache)
    scores = []
    for p in pick:
        lay = norm_words(texts[p])
        img = norm_words("\n".join(t[1] for t in tess[p]))
        if len(lay) < LAYER_MIN_WORDS and len(img) < LAYER_MIN_WORDS:
            continue
        scores.append(layer_agreement(img, lay, old))
    if not scores:
        return LayerCheck()
    med = round(statistics.median(scores), 3)
    bad = LAYER_BAD_OLD if old else LAYER_BAD
    return LayerCheck(cand if med < bad else [], len(scores), med, old)


# --- tesseract ------------------------------------------------------------------------


def tesseract(png: bytes, scale: float, langs: str = "rus+eng") -> list[TLine]:
    """Строки tesseract (TSV): слова одной строки — (блок, абзац, строка)."""
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}  # страницы и так идут параллельно
    r = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", langs, "--psm", "1", "tsv"],
        input=png,
        capture_output=True,
        env=env,
        check=True,
    )
    words: dict[tuple[str, ...], list[tuple[float, float, float, float, str]]] = {}
    for row in r.stdout.decode("utf-8", "replace").splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or c[0] != "5" or not c[11].strip():
            continue
        x, y, w, h = (int(v) * scale for v in c[6:10])
        words.setdefault((c[1], c[2], c[3], c[4]), []).append((x, y, x + w, y + h, c[11]))
    out = []
    for ws in words.values():
        out.append(
            TLine(
                (
                    round(min(w[0] for w in ws), 1),
                    round(min(w[1] for w in ws), 1),
                    round(max(w[2] for w in ws), 1),
                    round(max(w[3] for w in ws), 1),
                ),
                " ".join(w[4] for w in ws),
            )
        )
    return out  # порядок чтения tesseract (блоки, колонки) — не сортировать по высоте


# --- сопоставление ----------------------------------------------------------------------

_OLD = str.maketrans({"ѣ": "е", "і": "и", "ѳ": "ф", "ѵ": "и", "ё": "е"})
# буквы, которые tesseract путает между латиницей и кириллицей
_LOOK = str.maketrans("aceopxykmthbАВСЕНКМОРТХ", "асеорхукмтнвавсенкмортх")


def _key(s: str) -> str:
    s = s.lower().translate(_OLD).translate(_LOOK)
    s = re.sub(r"ъ\b", "", s)
    return re.sub(r"[^\w]", "", s)


def _words(s: str) -> list[str]:
    return s.split()


def _fill_runs(owner: list[int | None], counts: list[int]) -> None:
    """Несопоставленные слова VLM между двумя опорами (строки la и lr) раскладываются по
    строкам la..lr пропорционально числу слов tesseract в них: иначе строка, где не
    совпало ни одного слова, осталась бы с текстом tesseract, а её слова VLM ушли бы к
    соседке — текст задвоился бы."""
    n = len(owner)
    j = 0
    while j < n:
        if owner[j] is not None:
            j += 1
            continue
        k = j
        while k < n and owner[k] is None:
            k += 1
        la = owner[j - 1] if j > 0 else 0
        lr = owner[k] if k < n else len(counts) - 1
        assert la is not None and lr is not None
        lines = list(range(la, max(la, lr) + 1))
        weights = [max(1, counts[i]) for i in lines]
        total = sum(weights)
        run = k - j
        acc, li = weights[0], 0
        for m in range(run):
            pos = (m + 0.5) / run * total
            while pos > acc and li < len(lines) - 1:
                li += 1
                acc += weights[li]
            owner[j + m] = lines[li]
        j = k


# сходство строк tesseract и VLM (по буквам, после нормализации), выше которого строки
# считаются одной напечатанной строкой. Плохой tesseract (дореформенный текст, подтверждено
# слов меньше половины) по буквам всё равно похож на VLM на 0.6–0.9, разные строки — ниже 0.4
LINE_SIM = 0.5
# то же для строк не по порядку (поле, колонтитул, колонка, прочитанные в другом порядке)
LINE_SIM_MOVED = 0.65
# длины строк пары различаются не больше чем во столько раз: иначе строка VLM — склейка
# нескольких строк, и её слова раскладываются по словам
LINE_LEN = 1.5


def _similar(a: str, b: str, floor: float) -> float | None:
    """Сходство строк по буквам, если не ниже `floor` и длины сравнимы."""
    if not a or not b or max(len(a), len(b)) > LINE_LEN * min(len(a), len(b)):
        return None
    sm = SequenceMatcher(None, a, b, autojunk=False)
    if sm.real_quick_ratio() < floor or sm.quick_ratio() < floor:
        return None
    r = sm.ratio()
    return r if r >= floor else None


def _line_key(s: str) -> str:
    return "".join(_key(w) for w in _words(s))


def _align_lines(tk: list[str], vk: list[str]) -> list[tuple[int, int]]:
    """Пары (строка tesseract, строка VLM) по порядку: динамика, сумма сходства пар не ниже
    LINE_SIM — наибольшая. Строки, прочитанные в другом порядке, сюда не попадают."""
    n, m = len(tk), len(vk)
    sim: dict[tuple[int, int], float] = {}
    for i, a in enumerate(tk):
        for j, b in enumerate(vk):
            if (r := _similar(a, b, LINE_SIM)) is not None:
                sim[i, j] = r
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            v = max(best[i + 1][j], best[i][j + 1])
            r = sim.get((i, j))
            if r is not None:
                v = max(v, r + best[i + 1][j + 1])
            best[i][j] = v
    pairs, i, j = [], 0, 0
    while i < n and j < m:
        r = sim.get((i, j))
        if r is not None and best[i][j] == r + best[i + 1][j + 1]:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return pairs


def _moved_lines(
    tk: list[str], vk: list[str], pairs: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Строки вне порядка: несопоставленная строка VLM — с самой похожей несопоставленной
    строкой tesseract, если сходство не ниже LINE_SIM_MOVED (жадно, от самых похожих)."""
    ti = {i for i, _ in pairs}
    vj = {j for _, j in pairs}
    cand = []
    for i, a in enumerate(tk):
        if i in ti:
            continue
        for j, b in enumerate(vk):
            if j not in vj and (r := _similar(a, b, LINE_SIM_MOVED)) is not None:
                cand.append((r, i, j))
    out = []
    for _, i, j in sorted(cand, reverse=True):
        if i not in ti and j not in vj:
            out.append((i, j))
            ti.add(i)
            vj.add(j)
    return out


def _merge_words(idx: list[int], tess: list[TLine], vw: list[str], texts: list[list[str]]) -> int:
    """Слова VLM `vw` — по строкам tesseract `idx` (по порядку): общие слова находит diff,
    каждое слово VLM уходит в строку своего сопоставленного соседа слева (или справа — в
    начале). Вернуть число сопоставленных слов."""
    tw = [(k, w) for k, i in enumerate(idx) for w in _words(tess[i].text)]
    a = [_key(w) or w for _, w in tw]
    b = [_key(w) or w for w in vw]
    owner: list[int | None] = [None] * len(vw)
    matched = 0
    for blk in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            owner[blk.b + k] = tw[blk.a + k][0]
            matched += 1
    _fill_runs(owner, [len(_words(tess[i].text)) for i in idx])
    for w, o in zip(vw, owner, strict=True):
        texts[idx[o]].append(w)  # type: ignore[index]
    return matched


def _split_rows(tess: list[TLine], texts: list[list[str]]) -> list[tuple[int, int, bool]]:
    """VLM прочёл поперёк строки: помету на полях (или соседнюю колонку) и строку текста —
    одной строкой. Тогда строка tesseract на полях осталась без слов VLM, а её слова — в
    начале (поле слева) или в конце (справа) строки на той же высоте. Переносим их; вернуть
    (строка на полях, строка текста, поле слева) — помета встаёт в порядке чтения рядом."""
    moves: list[tuple[int, int, bool]] = []
    for k, t in enumerate(tess):
        tk = _line_key(t.text)
        if texts[k] or sum(c.isalpha() for c in tk) < 3:
            continue  # метка страницы «[41]» на полях — не помета, её место решает сборка
        n = len(_words(t.text))
        best: tuple[float, int, int, bool] | None = None
        for i, o in enumerate(tess):
            if i == k or len(texts[i]) <= n:
                continue
            top, bottom = max(t.bbox[1], o.bbox[1]), min(t.bbox[3], o.bbox[3])
            if bottom - top < 0.5 * min(t.bbox[3] - t.bbox[1], o.bbox[3] - o.bbox[1]):
                continue
            left = t.bbox[2] <= o.bbox[0] + 2
            if not left and t.bbox[0] < o.bbox[2] - 2:
                continue  # не сбоку
            for m in range(max(1, n - 1), min(n + 1, len(texts[i]) - 1) + 1):
                part = texts[i][:m] if left else texts[i][-m:]
                r = _similar(tk, "".join(_key(w) for w in part), LINE_SIM)
                if r is not None and (best is None or r > best[0]):
                    best = (r, i, m, left)
        if best is not None:
            _, i, m, left = best
            if left:
                texts[k], texts[i] = texts[i][:m], texts[i][m:]
            else:
                texts[k], texts[i] = texts[i][-m:], texts[i][:-m]
            moves.append((k, i, left))
    return moves


def merge_lines(pno: int, tess: list[TLine], vlm: list[str] | None) -> tuple[list[Line], dict]:
    """Строки IR страницы: координаты и разбиение на строки — tesseract, текст — VLM.

    Сначала строка к строке (VLM переписывает строку в строку): пары похожих по буквам строк
    по порядку, потом похожие строки не по порядку — пометы на полях, колонтитул, колонки
    tesseract и VLM читают в разном порядке. Строка tesseract из пары получает строку VLM
    целиком. Остаток между парами — по словам (VLM мог склеить строки в абзац): общие слова
    находит diff, слово VLM уходит в строку сопоставленного соседа. Строка VLM без пары и без
    строк tesseract рядом дописывается к предыдущей строке пары. Строка без слов VLM остаётся
    с текстом tesseract."""
    st = {"words": sum(len(_words(t.text)) for t in tess), "matched": 0, "tess_only": 0}
    texts: list[list[str]] = [[] for _ in tess]
    if vlm is not None and tess:
        vl = [v for v in vlm if v.strip()]
        tk = [_line_key(t.text) for t in tess]
        vk = [_line_key(v) for v in vl]
        pairs = _align_lines(tk, vk)
        moved = _moved_lines(tk, vk, pairs)
        for i, j in pairs + moved:
            texts[i] = _words(vl[j])
            a = [_key(w) or w for w in _words(tess[i].text)]
            b = [_key(w) or w for w in texts[i]]
            st["matched"] += sum(
                x.size for x in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
            )
        used_t = {i for i, _ in pairs + moved}
        used_v = {j for _, j in pairs + moved}
        bounds = [(-1, -1), *pairs, (len(tess), len(vl))]
        for (i0, j0), (i1, j1) in zip(bounds, bounds[1:], strict=False):
            idx = [i for i in range(i0 + 1, i1) if i not in used_t]
            vw = [w for j in range(j0 + 1, j1) if j not in used_v for w in _words(vl[j])]
            if not vw:
                continue
            if idx:
                st["matched"] += _merge_words(idx, tess, vw, texts)
            elif i0 >= 0:
                texts[i0] += vw  # строка, которую tesseract не увидел, — к соседу сверху
            else:
                texts[i1][:0] = vw
        order = list(range(len(tess)))
        for k, i, left in _split_rows(tess, texts):
            order.remove(k)
            order.insert(order.index(i) + (0 if left else 1), k)
        tess, texts = [tess[i] for i in order], [texts[i] for i in order]
    out: list[Line] = []
    h = statistics.median([t.bbox[3] - t.bbox[1] for t in tess] or [12.0])
    for i, t in enumerate(tess):
        text = " ".join(texts[i]) if texts[i] else t.text
        if not texts[i]:
            st["tess_only"] += 1
        box = t.bbox
        # кегль по высоте строки; высота скачет от выносных элементов («у», «Б»), поэтому
        # строки, близкие к обычной высоте страницы, получают один кегль — иначе каждая
        # «смена кегля» рвёт абзац
        hh = box[3] - box[1]
        size = round(max(4.0, (h if 0.75 * h <= hh <= 1.3 * h else hh) * 0.8), 1)
        span = Span(text, "OCR", size, 0, box[0], box[2], box[3])
        out.append(Line(f"p{pno:04d}l{len(out):03d}", pno, 0, box, [span], BODY))
    return out, st


# --- страница и документ ----------------------------------------------------------------


def _vlm(
    png: bytes, client: Client, cache_only: bool = False
) -> tuple[list[str] | None, float, str | None]:
    """Строки VLM, цена, ошибка. `cache_only` — только ответ из кэша моделей, на нынешний
    промпт или на прежний (`PROMPTS_BEFORE`); нет — ошибка `NotCached`."""
    try:
        if not cache_only:
            r = client.chat("ocr", PROMPT, images=[png])
        else:
            for prompt in (PROMPT, *PROMPTS_BEFORE):
                try:
                    r = client.chat("ocr", prompt, images=[png], cache_only=True)
                    break
                except NotCached:
                    continue
            else:
                raise NotCached("ответа VLM нет в кэше")
    except BudgetExceeded:
        raise
    except NotCached:
        raise
    except LLMError as e:
        return None, 0.0, str(e)
    lines = [ln.rstrip() for ln in r.text.replace("```", "").splitlines()]
    return lines, r.cost, None


def ocr_page(pdf: pymupdf.Document, pno: int, client: Client | None, cache_only: bool = False):
    """Строки страницы, счётчики сведения, цена, ошибка. `cache_only` и ответа VLM нет в кэше
    — строки None (страница остаётся как была)."""
    pg = pdf[pno]
    vlm, cost, err = (None, 0.0, None)
    if client is not None:
        vpng = pg.get_pixmap(dpi=DPI_VLM, colorspace=pymupdf.csGRAY).tobytes("png")
        try:
            vlm, cost, err = _vlm(vpng, client, cache_only)
        except NotCached:
            return pno, None, {}, 0.0, None
    tpng = pg.get_pixmap(dpi=DPI_TESS, colorspace=pymupdf.csGRAY).tobytes("png")
    tess = tesseract(tpng, 72 / DPI_TESS)
    lines, st = merge_lines(pno, tess, vlm)
    return pno, lines, st, cost, err


def ocr_doc(
    doc: Doc,
    pdf_path: Path,
    client: Client | None,
    workers: int = 6,
    progress: Tick | None = None,
    pages: list[int] | None = None,
    cache_only: bool = False,
) -> OcrResult:
    """Распознать нужные страницы (по умолчанию — все из `pages_to_ocr`) и заменить их строки
    в IR (на месте); заново `analyze`. `cache_only` — пересобрать сведение строк по ответам
    VLM из кэша моделей: страница без ответа в кэше не меняется и в `pages` не входит."""
    res = OcrResult(pages=pages_to_ocr(doc) if pages is None else pages)
    if not res.pages:
        return res
    pdf = pymupdf.open(pdf_path)
    new: dict[int, list[Line]] = {}

    def one(pno: int):
        # у каждого потока свой документ: PyMuPDF не потокобезопасен
        return ocr_page(pymupdf.open(pdf_path), pno, client, cache_only)

    with ThreadPoolExecutor(workers) as ex:
        for k, (pno, lines, st, cost, err) in enumerate(ex.map(one, res.pages), 1):
            if progress:
                progress(k, len(res.pages))
            if lines is None:
                continue
            new[pno] = lines
            res.words += st["words"]
            res.matched += st["matched"]
            res.tess_only += st["tess_only"]
            res.cost += cost
            if err:
                res.errors.append(f"стр. {pno + 1}: {err}")
            if client is not None and st["words"] >= 30 and st["matched"] / st["words"] < WEAK:
                res.weak_pages.append(f"стр. {pno + 1}: {st['matched'] / st['words']:.0%} слов")
    pdf.close()
    res.pages = sorted(new)
    doc.lines = [ln for ln in doc.lines if ln.page not in new]
    for pno in sorted(new):
        doc.lines += new[pno]
        page = doc.pages[pno]
        page.ocr = "vlm" if client is not None else "tesseract"
        page.chars = sum(len(ln.text.strip()) for ln in new[pno])
    doc.lines.sort(key=lambda ln: ln.id)
    finish(doc)
    return res


def _sizes(lines: list[Line]) -> None:
    """Кегль строк страницы по плотности знаков: при одном шрифте знаков на пункт ширины
    поровну, а высота строки на скане врёт (перекос делает строку «выше»). Строки с обычной
    плотностью (0.7–1.6 медианы: так разбросаны обычные строки сканов Киселёва, 5–95%) —
    основной кегль страницы; реже знаки — крупнее (заголовок), чаще —
    мельче (сноска). Короткие строки — по высоте."""
    heights = [ln.bbox[3] - ln.bbox[1] for ln in lines]
    if not heights:
        return
    h = statistics.median(heights)
    dens = {
        ln.id: len(ln.text.strip()) / (ln.bbox[2] - ln.bbox[0])
        for ln in lines
        if len(ln.text.strip()) >= 15 and ln.bbox[2] - ln.bbox[0] > 20
    }
    med = statistics.median(dens.values()) if dens else 0.0
    for ln in lines:
        hh = ln.bbox[3] - ln.bbox[1]
        if ln.id in dens and med:
            r = med / dens[ln.id]
            size = h * 0.8 * (1.0 if 0.7 <= r <= 1.6 else r)
        else:
            size = (h if 0.75 * h <= hh <= 1.3 * h else hh) * 0.8
        for sp in ln.spans:
            sp.size = round(max(4.0, size), 1)


_INNER = re.compile(r"(\w+)- (\w+)")


def _inner_hyphens(lines: list[Line]) -> None:
    """«при- шла» внутри строки: перенос VLM, а строки tesseract разбиты иначе. Склеиваем,
    дефис оставляем, только если дефисная форма в документе встречается, а слитная — нет."""
    vocab: dict[str, int] = {}
    for ln in lines:
        for w in re.findall(r"\w+(?:-\w+)*", ln.text.lower()):
            vocab[w] = vocab.get(w, 0) + 1

    def fix(m: re.Match[str]) -> str:
        a, b = m[1], m[2]
        if not b[:1].islower():
            return m[0]
        joined, hyph = (a + b).lower(), f"{a}-{b}".lower()
        return f"{a}-{b}" if vocab.get(hyph) and not vocab.get(joined) else a + b

    for ln in lines:
        for sp in ln.spans:
            if "- " in sp.text:
                sp.text = _INNER.sub(fix, sp.text)


def finish(doc: Doc) -> None:
    """Общий кегль распознанных страниц и заново роли (колонтитулы, номера страниц).

    Кегль OCR — по высоте строки, а масштаб сканов от страницы к странице чуть разный:
    «обычная» высота страницы приводится к общей медиане, иначе каждая граница страницы —
    «смена кегля» и разрыв абзаца. Повторный вызов ничего не меняет."""
    pages = {p.index for p in doc.pages if p.ocr}
    by_page: dict[int, list[Line]] = {}
    for ln in doc.lines:
        if ln.page in pages:
            by_page.setdefault(ln.page, []).append(ln)
    for lns in by_page.values():
        _sizes(lns)
    _inner_hyphens([ln for lns in by_page.values() for ln in lns])
    meds = {p: statistics.median(ln.spans[0].size for ln in lns) for p, lns in by_page.items()}
    if meds:
        common = statistics.median(meds.values())
        for p, lns in by_page.items():
            k = common / meds[p] if meds[p] else 1.0
            for ln in lns:
                for sp in ln.spans:
                    sp.size = round(sp.size * k, 1)
    for ln in doc.lines:
        ln.role = BODY
    analyze(doc)
