"""Свидетели: проверки отчёта, правда которых не взята у извлечения (этап 20, шаг 4;
`docs/research/2026-12-24-evals.md`, разд. 5.3).

Остальные проверки сверяют книгу с IR — с тем, что извлечение уже приняло за правду. Если
ошиблось само извлечение (чужой OCR-слой, цифры в символах частного использования,
колонтитул, который не узнали), они этого не видят. Свидетели берут правду в другом месте:

- **сверка с картинкой** — своё распознавание (tesseract) выборки страниц, слова картинки
  против слов книги с той же страницы: ловит чужой плохой OCR-слой, текст, которого нет на
  картинке (невидимый слой), текст картинкой, который в книгу не попал. На страницах, которые
  распознал наш же OCR, свидетель не независим — они не берутся;
- **колонтитулы без разметки** — повторы строк у верхнего и нижнего края страниц, найденные
  заново, без ролей извлечения, и есть ли эти строки в тексте книги;
- **символы** — символы частного использования, управляющие, комбинирующие без основы,
  U+FFFD и разобранная диакритика — прямо в тексте книги;
- **обрывки** — доля коротких абзацев основного текста (не заголовков, пунктов, подписей).

Все — код без моделей; входят в итог отчёта (решение 2026-12-23).
"""

from __future__ import annotations

import json
import re
import statistics
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pdf2fb2.checks.report import OK, WARN, Check, Piece, pieces
from pdf2fb2.model.book import Book
from pdf2fb2.model.ir import DROPPED, Doc, Line
from pdf2fb2.text import norm_key

# --- сверка с картинкой ---------------------------------------------------------------

SAMPLE_EVEN = 12  # страниц равномерно по книге
SAMPLE_SUSPECT = 4  # и ещё столько — по приметам (символы, картинки, мало текста)
DPI = 200
TESS_VERSION = "1"
MIN_LEN = 4  # слова короче не сравниваются: tesseract чаще ошибается в коротких
MIN_WORDS = 25  # меньше слов на картинке — страница не оценивается
# доля слов картинки, найденных в книге (и наоборот), ниже — страница плохая. На рабочем
# наборе (2026-12-24) хороший слой даёт 0.86–1.0, чужой слой IA — 0.58–0.82
PAGE_LOW = 0.85
BAD_PAGES = 2  # плохих страниц в выборке столько — ⚠️: слой плохой не на одной странице
PAGE_LOST = 0.5  # на одной странице ниже — ⚠️ сразу
# в области рисунка строк tesseract не меньше PROSE_LINES и медиана длины от PROSE_CHARS —
# это текст картинкой, а не надписи рисунка
PROSE_LINES = 5
PROSE_CHARS = 30

_OLD = str.maketrans({"ѣ": "е", "і": "и", "ѳ": "ф", "ѵ": "и", "ё": "е", "ї": "и"})
# буквы, которые tesseract путает между латиницей и кириллицей: обе стороны — к кириллице
_LOOK = str.maketrans("aceopxykmthbАВСЕНКМОРТХ", "асеорхукмтнвавсенкмортх")
_TOKEN = re.compile(r"[^\W_]+")


def norm_words(text: str) -> list[str]:
    """Слова для мягкой сверки: регистр, ё, дореформенные буквы, похожие латинские и
    кириллические буквы, ъ на конце слова; переносы склеены."""
    t = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    t = re.sub(r"(\w)[-\u2010\u2011\u00ac]\s*\n\s*(\w)", r"\1\2", t)
    t = t.lower().translate(_OLD).translate(_LOOK)
    t = re.sub(r"ъ\b", "", t)
    # только слова из букв: числа и куски формул tesseract читает плохо (таблицы чисел)
    return [w for w in _TOKEN.findall(t) if len(w) >= MIN_LEN and w.isalpha()]


def _bad_chars(text: str) -> int:
    return sum(1 for i, ch in enumerate(text) if _bad_kind(ch, text[i - 1] if i else " "))


def sample_pages(doc: Doc) -> list[tuple[int, str]]:
    """Страницы для сверки (с нуля) и почему выбраны: равномерно по страницам с текстом и
    по приметам — символы частного использования или управляющие в слое, большая картинка,
    мало строк слоя при большой картинке. Страницы, распознанные нашим OCR, не берутся."""
    lines = doc.page_lines()
    own = {p.index for p in doc.pages if p.ocr}
    cand = [
        p.index
        for p in doc.pages
        if p.index not in own
        and sum(len(ln.text.strip()) for ln in lines.get(p.index, []) if ln.role not in DROPPED)
        >= 200
    ]
    out: dict[int, str] = {}
    if cand:
        k = min(SAMPLE_EVEN, len(cand))
        for i in range(k):
            out[cand[(2 * i + 1) * len(cand) // (2 * k)]] = "равномерно"
    suspect: list[tuple[float, int, str]] = []
    for p in doc.pages:
        if p.index in own or p.index in out:
            continue
        text = "".join(ln.text for ln in lines.get(p.index, []))
        bad = _bad_chars(text)
        if bad >= 3:
            suspect.append((-bad, p.index, "символы в слое"))
        elif p.image_cover > 0.5 and len(text.strip()) < 200:
            suspect.append((-p.image_cover, p.index, "страница-картинка"))
    for _, pno, why in sorted(suspect)[:SAMPLE_SUSPECT]:
        out[pno] = why
    return sorted(out.items())


def _tess_page(pdf: Path, pno: int) -> list[tuple[tuple[float, float, float, float], str]]:
    import pymupdf

    from pdf2fb2.extract.ocr import tesseract

    pg = pymupdf.open(pdf)[pno]
    png = pg.get_pixmap(dpi=DPI, colorspace=pymupdf.csGRAY).tobytes("png")
    return [(t.bbox, t.text) for t in tesseract(png, 72 / DPI)]


def tess_pages(pdf: Path, pages: list[int], cache: Path | None, workers: int = 6) -> dict:
    """Строки tesseract по страницам: {страница: [(bbox, текст)]}; кэш — в `cache`."""
    path = cache / f"tess.v{TESS_VERSION}.d{DPI}.json" if cache else None
    got: dict[int, list] = {}
    if path is not None and path.exists():
        got = {int(k): v for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
    need = [p for p in pages if p not in got]
    if need:
        with ThreadPoolExecutor(workers) as ex:
            for pno, res in zip(need, ex.map(lambda p: _tess_page(pdf, p), need), strict=True):
                got[pno] = res
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
    return {p: got[p] for p in pages}


def _inside(b, r, pad: float = 0.0) -> bool:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return r[0] - pad <= cx <= r[2] + pad and r[1] - pad <= cy <= r[3] + pad


def _prose(tlines: list) -> bool:
    """Строки tesseract похожи на сплошной текст, а не на надписи рисунка."""
    lens = [len(t.strip()) for _, t in tlines]
    return len(lens) >= PROSE_LINES and statistics.median(lens) >= PROSE_CHARS


def _union(boxes: list) -> tuple[float, float, float, float]:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def compare_page(doc: Doc, book_pieces: list[Piece], pno: int, tlines: list) -> tuple:
    """Слова одной страницы: (картинки, книги рядом, строк слоя в книге). Без колонтитулов,
    выброшенных извлечением, и без надписей рисунков: рисунок в книге картинкой, его
    надписи и не должны стать текстом. Рисунок со сплошным текстом (строки длинные) — это
    текст картинкой: он сравнивается. «Книги рядом» — все куски книги со строками страницы
    (абзац может уйти на соседнюю страницу — лишнее не мешает); «строк слоя в книге» — для
    обратной сверки: слова книги, которых нет на картинке."""
    pg = doc.pages[pno]
    lines = [ln for ln in doc.lines if ln.page == pno]
    by_id = {ln.id: ln for ln in lines}
    regions = [tuple(r) for r in pg.images + pg.figures]
    near: list[str] = []
    used: set[str] = set()
    for p in book_pieces:
        hit = [s for s in p.sources if s in by_id]
        if not hit:
            continue
        if p.kind in ("image", "formula"):
            regions.append(_union([by_id[s].bbox for s in hit]))
        elif p.text:
            near.append(p.text)
            used.update(hit)
    dropped = [ln.bbox for ln in lines if ln.role in DROPPED]
    skip = {i for i, (b, _) in enumerate(tlines) if any(_inside(b, d, 2.0) for d in dropped)}
    off: set[str] = set()
    for r in regions:
        idx = [i for i, (b, _) in enumerate(tlines) if _inside(b, r)]
        if not _prose([tlines[i] for i in idx]):
            skip.update(idx)
            off.update(ln.id for ln in lines if _inside(ln.bbox, r))
    img = norm_words("\n".join(t for i, (_, t) in enumerate(tlines) if i not in skip))
    mine = norm_words("\n".join(ln.text for ln in lines if ln.id in used and ln.id not in off))
    return img, norm_words("\n".join(near)), mine


def _missing(have: list[str], pool: list[str]) -> list[str]:
    c = Counter(pool)
    out = []
    for w in have:
        if c[w] > 0:
            c[w] -= 1
        else:
            out.append(w)
    return out


def share(have: list[str], pool: Iterable[str]) -> float:
    c = Counter(pool)
    n = 0
    for w in have:
        if c[w] > 0:
            c[w] -= 1
            n += 1
    return n / len(have) if have else 1.0


def check_image(doc: Doc, book: Book, pdf: Path | None, cache: Path | None = None) -> Check:
    name = "сверка с картинкой"
    own = sum(1 for p in doc.pages if p.ocr)
    if pdf is None:
        return Check(name, OK, "не выполнялась: нет PDF")
    sample = sample_pages(doc)
    if not sample:
        why = "все страницы распознаны нашим OCR — свидетель не независим" if own else "нет"
        return Check(name, OK, f"страниц для сверки нет ({why})", numbers={"pages": 0})
    t0 = time.monotonic()
    tess = tess_pages(pdf, [p for p, _ in sample], cache)
    rows = []  # (страница, почему, слов картинки, доля в книге, доля книги на картинке)
    words = {}
    ps = list(pieces(book))
    for pno, why in sample:
        img, near, mine = words[pno] = compare_page(doc, ps, pno, tess[pno])
        if len(img) < MIN_WORDS and len(mine) < MIN_WORDS:
            continue
        rows.append((pno, why, len(img), share(img, near), share(mine, img)))
    bad = [r for r in rows if min(r[3], r[4]) < PAGE_LOW]
    rec = statistics.median(r[3] for r in rows) if rows else 1.0
    prec = statistics.median(r[4] for r in rows) if rows else 1.0
    # массово — слой плохой (чужой OCR); на одной странице половины текста нет — текст
    # картинкой, потерян или невидим
    worst = [r for r in bad if min(r[3], r[4]) < PAGE_LOST]
    status = WARN if len(bad) >= BAD_PAGES or worst else OK
    summary = (
        f"{len(rows)} стр.: слов картинки есть в книге {rec:.0%}, слов книги есть на картинке"
        f" {prec:.0%} (медиана); страниц ниже {PAGE_LOW:.0%}: {len(bad)}"
    )
    if own:
        summary += f"; {own} стр. распознаны нашим OCR — их не сверяем (свидетель не независим)"
    details = [
        f"стр. {p + 1} ({why}): слов картинки в книге {a:.0%}, слов книги на картинке {b:.0%}"
        for p, why, _, a, b in sorted(bad, key=lambda r: min(r[3], r[4]))
    ]
    if status == WARN:
        for p, *_ in bad[:3]:
            img, near, mine = words[p]
            miss, extra = _missing(img, near)[:6], _missing(mine, img)[:6]
            details.append(
                f"стр. {p + 1}: на картинке, но не в книге: {', '.join(miss) or '—'};"
                f" в книге, но не на картинке: {', '.join(extra) or '—'}"
            )
    numbers = {
        "pages": len(rows),
        "bad_pages": len(bad),
        "recall": round(rec, 4),
        "precision": round(prec, 4),
        "own_ocr_pages": own,
        "seconds": round(time.monotonic() - t0, 1),
    }
    return Check(name, status, summary, details, numbers)


# --- колонтитулы без разметки ---------------------------------------------------------------

EDGE_ROWS = 2  # строк у края страницы
EDGE_ZONE = 0.15  # и не дальше этой доли высоты страницы от края
RUN_PAGES = 0.05  # строка повторяется у края хотя бы на такой доле страниц (и на 3+)
RUN_Y = 0.03  # на одной высоте (± доля высоты страницы)
RUN_GAP = 0.8  # отступ от текста (в высотах строки, медиана) меньше — не колонтитул
LEAK_MIN = 5  # одного повтора в тексте книги столько — ⚠️ (как «колонтитулы»)
LEAK_ALL = 0.8  # повтор (от 3 строк) в тексте на такой доле своих мест — ⚠️ при любом числе


def _rows(lines: list[Line]) -> list[list[Line]]:
    rows: list[list[Line]] = []
    for ln in sorted(lines, key=lambda x: x.bbox[1]):
        if rows and abs(rows[-1][0].bbox[1] - ln.bbox[1]) < 3:
            rows[-1].append(ln)
        else:
            rows.append([ln])
    return rows


def running_lines(doc: Doc) -> dict[str, list[Line]]:
    """Строки, повторяющиеся у верхнего или нижнего края многих страниц на одной высоте,
    — по всем строкам слоя, без ролей извлечения. {ключ (цифры — «#»): строки}."""
    groups: dict[tuple[str, str], list[tuple[Line, float]]] = {}
    for pno, lines in doc.page_lines().items():
        lines = [ln for ln in lines if ln.text.strip()]
        rows = _rows(lines)
        if not rows:
            continue
        h = doc.pages[pno].height or 1.0
        # первые и последние ряды; сторону решает высота (на почти пустой странице ряд
        # колонтитула может быть и вторым сверху, и последним)
        for i in sorted({*range(min(EDGE_ROWS, len(rows))), *range(len(rows))[-EDGE_ROWS:]}):
            row = rows[i]
            top, bottom = min(x.bbox[1] for x in row), max(x.bbox[3] for x in row)
            gaps = [rows[i + 1][0].bbox[1] - bottom] if i + 1 < len(rows) else []
            gaps += [top - max(x.bbox[3] for x in rows[i - 1])] if i > 0 else []
            for ln in row:
                # отступ от соседней строки в высотах строки: колонтитул стоит особняком
                gap = min(gaps) / max(ln.bbox[3] - ln.bbox[1], 1.0) if gaps else 9.0
                y = ln.bbox[1] / h
                side = "top" if y <= EDGE_ZONE else "bottom" if y >= 1 - EDGE_ZONE else ""
                if not side:
                    continue
                key = norm_key(ln.text)
                if sum(ch.isalpha() for ch in key) < 4:
                    continue  # номера страниц и обрывки
                groups.setdefault((side, key), []).append((ln, gap))
    need = max(3, RUN_PAGES * len(doc.pages))
    out: dict[str, list[Line]] = {}
    for (_, key), found in groups.items():
        if statistics.median(g for _, g in found) < RUN_GAP:
            continue  # шапка рамки, подпись оси вверху страниц — внутри текста, не колонтитул
        lines = [ln for ln, _ in found]
        hs = [ln.bbox[1] / (doc.pages[ln.page].height or 1.0) for ln in lines]
        mode = statistics.median(hs)
        same = [ln for ln, y in zip(lines, hs, strict=True) if abs(y - mode) <= RUN_Y]
        if len({ln.page for ln in same}) >= need:
            out.setdefault(key, []).extend(same)
    return out


def check_running(doc: Doc, book: Book) -> Check:
    name = "колонтитулы без разметки"
    run = running_lines(doc)
    where: dict[str, Piece] = {}
    for p in pieces(book):
        if p.kind in ("title", "image", "formula", "empty"):
            continue  # заголовок главы вверху страницы — не колонтитул
        for s in p.sources:
            where.setdefault(s, p)
    leaked = {k: [ln for ln in lines if ln.id in where] for k, lines in run.items()}
    leaked = {k: v for k, v in leaked.items() if v}
    total = sum(len(v) for v in leaked.values())
    # много строк-повторов в тексте — или один повтор в тексте почти везде, где он стоит
    many = any(len(v) >= LEAK_MIN for v in leaked.values())
    whole = any(len(v) >= 3 and len(v) >= LEAK_ALL * len(run[k]) for k, v in leaked.items())
    status = WARN if total > 0.02 * len(doc.pages) and total >= 3 or many or whole else OK
    summary = f"повторов у края страниц {len(run)}, их строк в тексте книги {total}"
    details = [
        f"«{v[0].text.strip()[:60]}» — {len(v)} раз из {len(run[k])}, стр."
        f" {', '.join(str(ln.page + 1) for ln in v[:5])}{'…' if len(v) > 5 else ''}"
        for k, v in sorted(leaked.items(), key=lambda kv: -len(kv[1]))
    ]
    numbers = {"running": len(run), "leaked": total}
    return Check(name, status, summary, details if status == WARN else details[:3], numbers)


# --- символы ---------------------------------------------------------------

# квадратиков на 10 тыс. знаков книги больше — ⚠️ (и не меньше SYMBOLS_MIN); реже —
# единичные в формулах, для сведения. Разобранная диакритика (мелочь) — свой порог
SYMBOLS_DENSITY = 2.0
SYMBOLS_MIN = 20
DIACRITICS_DENSITY = 3.0
SYMBOLS_PUA = 10  # частного использования столько — ⚠️ при любой плотности
# знак диакритики отдельной буквой между буквами: «f¨ur», «Ив´анов» (TeX)
_DIACRITIC = re.compile(r"[^\W\d_][¨´ˆ˜¸˘ˇ˙˚˝˛][^\W\d_]")


def _bad_kind(ch: str, prev: str) -> str | None:
    o = ord(ch)
    if 0xE000 <= o <= 0xF8FF or o >= 0xF0000:
        return "частного использования"
    if ch == "\ufffd":
        return "U+FFFD"
    cat = unicodedata.category(ch)
    if cat == "Cc" and ch not in "\t\n\r":
        return "управляющие"
    if cat in ("Cs", "Cn"):
        return "неназначенные"
    if cat == "Mn" and not (prev.isalpha() or unicodedata.category(prev) == "Mn"):
        return "комбинирующие без основы"
    return None


def check_symbols(book: Book) -> Check:
    """Символы, которые читалка покажет квадратиком или мусором: частного использования
    (старинные цифры, куски скобок формул), управляющие, комбинирующие без буквы, U+FFFD,
    разобранная диакритика. Прямо по тексту книги — что бы ни решило извлечение."""
    name = "символы"
    kinds: Counter[str] = Counter()
    pages: dict[str, list[str]] = {}
    chars = 0
    for p in pieces(book):
        chars += len(p.text)
        found = [
            k for i, ch in enumerate(p.text) if (k := _bad_kind(ch, p.text[i - 1] if i else " "))
        ]
        found += ["диакритика отдельно от буквы"] * len(_DIACRITIC.findall(p.text))
        for k in found:
            kinds[k] += 1
            pg = _page(p)
            if pg and pg not in pages.setdefault(k, []):
                pages[k].append(pg)
    total = sum(kinds.values())
    diacr = kinds["диакритика отдельно от буквы"]
    density = 1e4 * (total - diacr) / chars if chars else 0.0
    ddens = 1e4 * diacr / chars if chars else 0.0
    bad = total - diacr >= SYMBOLS_MIN and density >= SYMBOLS_DENSITY
    # символ частного использования не бывает правильным: квадратик в читалке
    bad = bad or kinds["частного использования"] >= SYMBOLS_PUA
    status = WARN if bad or (diacr >= SYMBOLS_MIN and ddens >= DIACRITICS_DENSITY) else OK
    parts = [f"{k} {n}" for k, n in kinds.most_common()]
    summary = (
        f"{', '.join(parts)}; квадратиков {density:.1f} на 10 тыс. знаков"
        if parts
        else "плохих символов нет"
    )
    details = [
        f"{k}: стр. {', '.join(v[:12])}{'…' if len(v) > 12 else ''} ({len(v)} стр.)"
        for k, v in pages.items()
    ]
    numbers = {
        "bad": total,
        "pua": kinds["частного использования"],
        "fffd": kinds["U+FFFD"],
        "diacritics": diacr,
        "density": round(density, 2),
        "pages": len({pg for v in pages.values() for pg in v}),
    }
    return Check(name, status, summary, details, numbers)


def _page(p: Piece) -> str:
    m = re.match(r"p(\d+)l", p.sources[0]) if p.sources else None
    return str(int(m.group(1)) + 1) if m else ""


# --- обрывки ---------------------------------------------------------------

SHORT = 25  # знаков: абзац короче — обрывок, если он не пункт и не подпись
SHORT_WARN = 0.30  # доля коротких среди абзацев основного текста
LINES_WARN = 0.40  # доля абзацев-строк: без точки в конце, следующий — со строчной
FRAG_MIN = 50  # и обрывков не меньше стольких
CODE_TEXT = 0.8  # «код» больше этой доли абзацев — это текст книги моноширинным (слой IA)
_ITEM = re.compile(
    r"^\s*(?:[•·▪◦●○■□–—\-*]|\(?\d{1,3}[.)]|\(?[a-zа-я][.)]|[ivxlc]{1,5}[.)]|"
    r"(?:рис|fig|figure|табл|table|chart|схема)\b)",
    re.I,
)
_END = '.!?…:;»"”)]'


def check_fragments(book: Book) -> Check:
    """Обрывки: абзацы основного текста, которые не абзацы, — короткие куски (формулы,
    надписи рисунков, слова) и строки страницы, ставшие абзацами (без точки в конце, а
    следующий начинается со строчной). Считаются все длины — «форма абзацев» смотрит только
    абзацы от 40 знаков и потому молчит, когда абзацев-предложений почти нет."""
    name = "обрывки"
    allp = [p for p in pieces(book) if p.text.strip() and p.kind in ("para", "code")]
    code = sum(p.kind == "code" for p in allp)
    as_text = bool(allp) and code > CODE_TEXT * len(allp)
    ps = [p for p in allp if p.kind == "para" or as_text]
    short = [p for p in ps if len(p.text.strip()) < SHORT and not _ITEM.match(p.text)]
    lines = [
        a
        for a, b in zip(ps, ps[1:], strict=False)
        if a.text.strip()[-1] not in _END and b.text.lstrip()[:1].islower()
    ]
    n = len(ps) or 1
    rs, rl = len(short) / n, len(lines) / n
    bad_s = len(short) >= FRAG_MIN and rs > SHORT_WARN
    bad_l = len(lines) >= FRAG_MIN and rl > LINES_WARN
    status = WARN if bad_s or bad_l else OK
    summary = (
        f"из {len(ps)} абзацев короче {SHORT} знаков {rs:.0%}, строк страницы абзацами {rl:.0%}"
    )
    if as_text:
        summary += "; текст книги набран как код (моноширинный слой) — посчитан как абзацы"
    details = []
    if status == WARN:
        bad = (short if bad_s else []) + (lines if bad_l else [])
        by_page = Counter(_page(p) for p in bad)
        details = [
            "больше всего на стр. "
            + ", ".join(f"{pg} ({k})" for pg, k in by_page.most_common(8) if pg)
        ]
        details += [
            f"стр. {_page(p)}: «{p.text.strip()[:60]}»" for p in bad[:: max(1, len(bad) // 6)][:6]
        ]
    numbers = {
        "paras": len(ps),
        "short": len(short),
        "short_share": round(rs, 4),
        "line_paras": len(lines),
        "line_share": round(rl, 4),
    }
    return Check(name, status, summary, details, numbers)


def run(doc: Doc, book: Book, pdf: Path | None = None, cache: Path | None = None) -> list[Check]:
    return [
        check_image(doc, book, pdf, cache),
        check_running(doc, book),
        check_symbols(book),
        check_fragments(book),
    ]
