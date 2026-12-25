"""Оценка книги по эталону справочного набора (`refgold.py`): метрики, которые меряют книгу
против независимой правды, а не против извлечения.

- **Текст с учётом порядка.** Слова эталона и книги (основной текст, без сносок)
  выравниваются: опоры — 4-граммы, единственные в обеих последовательностях, их
  наибольшая возрастающая цепочка, между опорами — `difflib`. Расхождение — число правок
  на уровне слов (пропуск, лишнее, замена) к длине большей из последовательностей.
  Отдельно — пропущено (слов эталона нет на своём месте в книге), лишнее (слов книги нет
  в эталоне) и порядок (слово в книге есть, но не на своём месте).
- **Пропущено: в слое PDF или нет** (если дан PDF). Пропущенное слово эталона, которое
  вместе с соседями (3-грамма) есть в текстовом слое PDF, потерял конвейер; которого в слое
  нет — расхождение эталона с PDF (служебное HTML, примечания транскрибера, другое издание),
  текст без слоя (картинка, шрифт без Unicode) или ошибка распознавания. У скана без слоя
  всё пропущенное — «нет в слое».
- **Границы абзацев** — F1: граница в эталоне там, где в книге, и наоборот. Считаются только
  границы, обе стороны которых выровнены и стоят рядом в другой последовательности.
  Лишние границы — оборванные абзацы (P1, P2), пропущенные — склеенные (P3).
- **Заголовки** — `outline.compare` по заголовкам эталона: полнота, точность, уровни.
- **Сноски** — F1 привязки: текст сноски книги совпал с текстом сноски эталона (по
  словам), и ссылка стоит после того же слова (±2 слова через выравнивание).
- **Служебное** — лишние слова книги, которые повторяются кусками ≥ 3 раз (колонтитулы,
  подписи страниц): доля от слов книги.

Слова — как в покрытии (`text.words`), без чисел и однобуквенных (номера страниц,
формул, ссылок на литературу и буквы формул в эталоне не воспроизводимы), дореформенные
буквы приведены (ѣ→е, і→и, ъ на конце), æ→ae, œ→oe; дефис с пробелом после склеен.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from pdf2fb2.text import words

_OLD = str.maketrans({"ѣ": "е", "і": "и", "ѳ": "ф", "ѵ": "и", "ё": "е"})
_LIG = (("æ", "ae"), ("œ", "oe"), ("ﬁ", "fi"), ("ﬂ", "fl"), ("ﬀ", "ff"))
_HYPH = re.compile(r"[-\u2010\u2011\u00ad]\s+")


def toks(s: str) -> list[str]:
    s = _HYPH.sub("", s.replace("\x01", " "))
    out = []
    for w in words(s):
        w = w.translate(_OLD)
        for a, b in _LIG:
            w = w.replace(a, b)
        if w.endswith("ъ"):
            w = w[:-1]
        if len(w) < 2 or w.isdigit():
            continue
        out.append(w)
    return out


# --- выравнивание -----------------------------------------------------------------------


def _lis(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Наибольшая возрастающая по второй координате цепочка (пары упорядочены по первой)."""
    tails: list[int] = []
    tails_idx: list[int] = []
    prev = [-1] * len(pairs)
    for k, (_, j) in enumerate(pairs):
        p = bisect_left(tails, j)
        if p == len(tails):
            tails.append(j)
            tails_idx.append(k)
        else:
            tails[p] = j
            tails_idx[p] = k
        prev[k] = tails_idx[p - 1] if p else -1
    out = []
    k = tails_idx[-1] if tails_idx else -1
    while k >= 0:
        out.append(pairs[k])
        k = prev[k]
    return out[::-1]


def align(a: list[str], b: list[str], n: int = 4) -> list[tuple[int, int]]:
    """Пары (i, j) совпавших слов a[i] == b[j], возрастающие по обеим координатам."""
    if not a or not b:
        return []
    ga: dict[tuple, list[int]] = defaultdict(list)
    gb: dict[tuple, list[int]] = defaultdict(list)
    for i in range(len(a) - n + 1):
        ga[tuple(a[i : i + n])].append(i)
    for j in range(len(b) - n + 1):
        gb[tuple(b[j : j + n])].append(j)
    anchors = sorted(
        (v[0], gb[k][0]) for k, v in ga.items() if len(v) == 1 and len(gb.get(k, ())) == 1
    )
    chain = _lis(anchors)
    pairs: list[tuple[int, int]] = []
    pi = pj = 0
    for i, j in chain + [(len(a), len(b))]:
        if i < pi or j < pj:
            continue  # опора внутри уже выровненного куска
        _gap(a, b, pi, i, pj, j, pairs)
        if i < len(a):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                pairs.append((i + k, j + k))
                k += 1
            pi, pj = i + k, j + k
    return pairs


def _gap(a, b, i0, i1, j0, j1, out) -> None:
    if i0 >= i1 or j0 >= j1:
        return
    if (i1 - i0) * (j1 - j0) > 4e8:  # огромная дыра: только общие начало и конец
        k = 0
        while i0 + k < i1 and j0 + k < j1 and a[i0 + k] == b[j0 + k]:
            out.append((i0 + k, j0 + k))
            k += 1
        return
    sm = SequenceMatcher(None, a[i0:i1], b[j0:j1], autojunk=False)
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            out.append((i0 + blk.a + k, j0 + blk.b + k))


# --- две стороны ------------------------------------------------------------------------


@dataclass
class Side:
    tokens: list[str]
    starts: set[int]  # индексы слов, с которых начинается блок
    opt: list[bool]  # слово служебного блока (только у эталона)
    soft: set[int] = field(default_factory=set)  # после выключной формулы: граница не в счёт
    page: list[int] = field(default_factory=list)  # страница PDF слова (только у книги)


def gold_side(gold: dict) -> tuple[Side, list[dict], list[tuple[int, str]]]:
    tokens: list[str] = []
    starts: set[int] = set()
    opt: list[bool] = []
    block_start: list[int] = []
    heads: list[tuple[int, str]] = []
    soft: set[int] = set()
    prev_head = False
    for b in gold["blocks"]:
        block_start.append(len(tokens))
        t = toks(b["text"])
        if t:
            starts.add(len(tokens))
        for off in b.get("dm", []):
            soft.add(len(tokens) + len(toks(b["text"][:off])))
        tokens += t
        opt += [bool(b.get("opt"))] * len(t)
        if b["k"] == "h" and not b.get("opt") and b["text"].strip():
            # заголовок из двух подряд одного уровня («CHAPTER I» + «FED UP») — один
            if heads and prev_head and heads[-1][0] == int(b.get("level", 1)):
                heads[-1] = (heads[-1][0], heads[-1][1] + " / " + b["text"])
            else:
                heads.append((int(b.get("level", 1)), b["text"]))
        if t:
            prev_head = b["k"] == "h" and not b.get("opt")
    notes = []
    for n in gold.get("notes", []):
        bi = n["block"]
        before = len(toks(gold["blocks"][bi]["text"][: n["offset"]]))
        notes.append({"tokens": toks(n["text"]), "anchor": block_start[bi] + before - 1})
    return Side(tokens, starts, opt, soft), notes, heads


_BIBLIO = re.compile(r"^\W*(references|bibliography|literatur|литература|список литер)", re.I)


def has_biblio(gold: dict) -> bool:
    return any(b["k"] == "h" and _BIBLIO.match(b["text"]) for b in gold["blocks"])


def book_side(fb2: Path, drop_biblio: bool = False) -> tuple[Side, list[dict]]:
    """Слова основного текста книги и её сноски. `drop_biblio` — без раздела «References»
    (до следующего заголовка): в эталоне его нет, если pandoc не прочёл `.bbl`."""
    from pdf2fb2_lab.assertions import NOTE, load_book

    book = load_book(fb2)
    tokens: list[str] = []
    starts: set[int] = set()
    refs: dict[str, list[int]] = defaultdict(list)
    note_text: dict[str, list[str]] = defaultdict(list)
    skipping = False
    pages: list[int] = []
    for b in book.blocks:
        if b.notes:
            note_text[b.note_id] += toks(b.text)
            continue
        if drop_biblio and "title" in b.anc:
            skipping = bool(_BIBLIO.match(b.text))
        if skipping:
            continue
        parts = b.marked.split(NOTE)
        t0 = len(tokens)
        for k, part in enumerate(parts):
            tokens += toks(part)
            if k < len(parts) - 1 and k < len(b.links):
                refs[b.links[k]].append(len(tokens) - 1)
        if len(tokens) > t0:
            starts.add(t0)
            pages += [b.page] * (len(tokens) - t0)
    notes = [{"id": i, "tokens": t, "anchors": refs.get(i, [])} for i, t in note_text.items()]
    return Side(tokens, starts, [False] * len(tokens), page=pages), notes


# --- метрики ----------------------------------------------------------------------------


def _f1(p: float | None, r: float | None) -> float | None:
    if p is None or r is None:
        return None
    return 2 * p * r / (p + r) if p + r else 0.0


def text_metrics(g: Side, b: Side, pairs: list[tuple[int, int]]) -> dict:
    req = [not o for o in g.opt]
    n_req = sum(req)
    gm = {i for i, _ in pairs}
    bm = {j for _, j in pairs}
    matched_req = sum(1 for i in gm if req[i])
    missing = n_req - matched_req
    extra = len(b.tokens) - len(bm)
    # правки: в каждой дыре между совпадениями — max(пропущено обязательных, лишних)
    dist = 0
    pi = pj = -1
    for i, j in pairs + [(len(g.tokens), len(b.tokens))]:
        gi = sum(1 for x in range(pi + 1, i) if req[x])
        dist += max(gi, j - pj - 1)
        pi, pj = i, j
    denom = max(n_req, len(b.tokens)) or 1
    # порядок: слово есть в книге (мешком), но не на месте
    bag = Counter(b.tokens)
    for j in bm:
        bag[b.tokens[j]] -= 1
    moved = 0
    for i in range(len(g.tokens)):
        if req[i] and i not in gm and bag[g.tokens[i]] > 0:
            bag[g.tokens[i]] -= 1
            moved += 1
    # служебное: лишние куски книги, повторённые ≥ 3 раз
    runs: list[tuple[int, int]] = []
    j = 0
    while j < len(b.tokens):
        if j in bm:
            j += 1
            continue
        k = j
        while k < len(b.tokens) and k not in bm:
            k += 1
        runs.append((j, k))
        j = k
    keys = Counter(" ".join(b.tokens[x:y][:8]) for x, y in runs if y - x <= 12)
    service = sum(y - x for x, y in runs if y - x <= 12 and keys[" ".join(b.tokens[x:y][:8])] >= 3)
    return {
        "gold_words": n_req,
        "book_words": len(b.tokens),
        "text_dist": round(dist / denom, 4),
        "missing": round(missing / (n_req or 1), 4),
        "extra": round(extra / (len(b.tokens) or 1), 4),
        "order": round(moved / (n_req or 1), 4),
        "service": round(service / (len(b.tokens) or 1), 4),
        "_runs": runs,
        "_keys": keys,
    }


def para_metrics(g: Side, b: Side, pairs: list[tuple[int, int]]) -> dict:
    """Границы между соседними совпавшими словами. Пара соседних совпадений, у которой хотя
    бы одна сторона идёт подряд (между словами на другой стороне — только лишнее или
    пропущенное: колонтитул, номер страницы), сравнивает «есть ли граница» с обеих сторон."""
    gs, bs = sorted(g.starts), sorted(b.starts)

    def any_start(starts: list[int], lo: int, hi: int) -> bool:  # есть начало в (lo, hi]
        k = bisect_left(starts, lo + 1)
        return k < len(starts) and starts[k] <= hi

    tp = 0
    missed: list[int] = []
    false: list[int] = []
    for (i0, j0), (i1, j1) in zip(pairs, pairs[1:], strict=False):
        if i1 != i0 + 1 and j1 != j0 + 1:
            continue
        if g.soft and any(x in g.soft for x in range(i0 + 1, min(i1, i0 + 50) + 1)):
            continue  # выключная формула: абзац в книге вправе прерваться
        in_g = any_start(gs, i0, i1)
        in_b = any_start(bs, j0, j1)
        if in_g and in_b:
            tp += 1
        elif in_g:
            missed.append(i1)
        elif in_b:
            false.append(j1)
    ev_g, tp_g = tp + len(missed), tp
    ev_b, tp_b = tp + len(false), tp
    r = tp_g / ev_g if ev_g else None
    p = tp_b / ev_b if ev_b else None
    return {
        "para_recall": None if r is None else round(r, 4),
        "para_precision": None if p is None else round(p, 4),
        "para_f1": None if _f1(p, r) is None else round(_f1(p, r), 4),
        "para_glued": len(missed),
        "para_broken": len(false),
        "_missed": missed,
        "_false": false,
    }


def _sim(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 0.0
    ca, cb = Counter(a), Counter(b)
    inter = sum((ca & cb).values())
    return inter / max(len(a), len(b))


def note_metrics(gnotes: list[dict], bnotes: list[dict], pairs) -> dict:
    if not gnotes and not bnotes:
        return {"notes_gold": 0, "notes_book": 0}
    g2b = dict(pairs)
    gi_sorted = sorted(g2b)

    def mapped(i: int) -> int | None:
        if i in g2b:
            return g2b[i]
        k = bisect_left(gi_sorted, i)
        near = [gi_sorted[x] for x in (k - 1, k) if 0 <= x < len(gi_sorted)]
        if not near:
            return None
        best = min(near, key=lambda x: abs(x - i))
        return g2b[best] + (i - best) if abs(best - i) <= 3 else None

    # сначала — по месту ссылки (одинаковых по тексту сносок бывает много: «Qur'án 2:255»),
    # потом оставшиеся — только по тексту; одна сноска книги — одной сноске эталона
    by_pos: dict[int, list[int]] = defaultdict(list)
    for k, bn in enumerate(bnotes):
        for a in bn["anchors"]:
            by_pos[a].append(k)
    used_g: set[int] = set()
    used_b: set[int] = set()
    anchored = 0
    for gi, gn in enumerate(gnotes):
        want = mapped(gn["anchor"])
        if want is None:
            continue
        near = {k for d in range(-2, 3) for k in by_pos.get(want + d, ()) if k not in used_b}
        best = max(near, key=lambda k: _sim(gn["tokens"], bnotes[k]["tokens"]), default=None)
        if best is not None and _sim(gn["tokens"], bnotes[best]["tokens"]) >= 0.5:
            used_g.add(gi)
            used_b.add(best)
            anchored += 1
    index: dict[str, list[int]] = defaultdict(list)
    for k, bn in enumerate(bnotes):
        if k not in used_b:
            for w in set(bn["tokens"]):
                index[w].append(k)
    cands = []
    for gi, gn in enumerate(gnotes):
        if gi in used_g:
            continue
        seen: Counter = Counter()
        for w in set(gn["tokens"]):
            seen.update(index.get(w, ()))
        for k, _ in seen.most_common(50):
            sc = _sim(gn["tokens"], bnotes[k]["tokens"])
            if sc >= 0.5:
                cands.append((sc, gi, k))
    cands.sort(reverse=True)
    text_ok = anchored
    for _s, gi, k in cands:
        if gi in used_g or k in used_b:
            continue
        used_g.add(gi)
        used_b.add(k)
        text_ok += 1
    r = anchored / len(gnotes) if gnotes else None
    p = anchored / len(bnotes) if bnotes else None
    # в книге сносок нет совсем, а в эталоне есть — это ноль, а не «не оценивается»
    # (синтетика: метки — старинные цифры, ни одна сноска не распознана)
    f1 = 0.0 if gnotes and not bnotes else _f1(p, r)
    return {
        "notes_gold": len(gnotes),
        "notes_book": len(bnotes),
        "notes_text": text_ok,
        "notes_anchored": anchored,
        "notes_recall": None if r is None else round(r, 4),
        "notes_precision": None if p is None else round(p, 4),
        "notes_f1": None if f1 is None else round(f1, 4),
    }


def layer_tokens(pdf: Path) -> list[str]:
    """Слова текстового слоя PDF (как `toks`), все страницы подряд."""
    import pymupdf

    out: list[str] = []
    with pymupdf.open(pdf) as d:
        for pg in d:
            out += toks(pg.get_text("text"))
    return out


def missing_in_layer(g: Side, pairs: list[tuple[int, int]], layer: list[str]) -> dict:
    """Пропущенное делится на то, что есть в слое PDF (3-грамма слова с соседями), и
    остальное."""
    tri = {tuple(layer[k : k + 3]) for k in range(len(layer) - 2)}
    gm = {i for i, _ in pairs}
    n_req = sum(1 for o in g.opt if not o)
    found = 0
    for i in range(len(g.tokens)):
        if g.opt[i] or i in gm:
            continue
        if any(s >= 0 and tuple(g.tokens[s : s + 3]) in tri for s in (i - 2, i - 1, i)):
            found += 1
    missing = n_req - sum(1 for i in gm if not g.opt[i])
    return {
        "missing_layer": round(found / (n_req or 1), 4),
        "missing_nolayer": round((missing - found) / (n_req or 1), 4),
    }


def evaluate(fb2: Path, gold: dict, examples: int = 0, pdf: Path | None = None) -> dict:
    from pdf2fb2.checks import outline

    g, gnotes, heads = gold_side(gold)
    b, bnotes = book_side(fb2, drop_biblio=not has_biblio(gold))
    pairs = align(g.tokens, b.tokens)
    out: dict = {"slice": gold.get("slice"), "scored": True}
    tm = text_metrics(g, b, pairs)
    pm = para_metrics(g, b, pairs)
    out.update({k: v for k, v in tm.items() if not k.startswith("_")})
    out.update({k: v for k, v in pm.items() if not k.startswith("_")})
    if heads:
        sc = outline.compare(outline.read(fb2), heads)
        out.update(
            head_recall=round(sc.recall, 4),
            head_precision=round(sc.precision, 4),
            head_levels=round(sc.levels, 4),
            head_expected=sc.expected,
            head_found=sc.found,
            head_missing=sc.missing[:10],
            head_extra=sc.extra[:10],
        )
    out.update(note_metrics(gnotes, bnotes, pairs))
    if pdf is not None:
        out.update(missing_in_layer(g, pairs, layer_tokens(pdf)))
    if examples:
        out["examples"] = _examples(g, b, pairs, tm, pm, examples)
    return out


def _ctx(tokens: list[str], i: int, w: int = 6) -> str:
    return " ".join(tokens[max(0, i - w) : i]) + " ‖ " + " ".join(tokens[i : i + w])


def _examples(g: Side, b: Side, pairs, tm: dict, pm: dict, n: int) -> dict:
    """Места для глаз: лишние границы (книга рвёт абзац), пропущенные (склеила), самые
    длинные куски лишнего и пропущенного текста, повторяющееся служебное."""
    out: dict = {}
    out["broken"] = [_ctx(b.tokens, j) for j in sorted(pm["_false"])[:n]]
    out["glued"] = [_ctx(g.tokens, i) for i in sorted(pm["_missed"])[:n]]
    runs = sorted(tm["_runs"], key=lambda r: r[0] - r[1])[:n]
    out["extra"] = [" ".join(b.tokens[x:y][:30]) for x, y in runs]
    gm = {i for i, _ in pairs}
    miss_runs = []
    i = 0
    while i < len(g.tokens):
        if i in gm or g.opt[i]:
            i += 1
            continue
        k = i
        while k < len(g.tokens) and k not in gm and not g.opt[k]:
            k += 1
        miss_runs.append((i, k))
        i = k
    out["missing"] = [
        " ".join(g.tokens[x:y][:30]) for x, y in sorted(miss_runs, key=lambda r: r[0] - r[1])[:n]
    ]
    out["service"] = [k for k, c in tm["_keys"].most_common(n) if c >= 3]
    return out


def score(fb2: Path, ref: Path, pdf: Path | None = None) -> dict:
    """Оценщик для `bench.SCORERS`: FB2 и файл эталона (`gold/<имя>.json`); `pdf` —
    исходник, чтобы разделить пропущенное на «в слое PDF» и «нет в слое»."""
    gold = json.loads(ref.read_text(encoding="utf-8"))
    out = evaluate(fb2, gold, examples=5, pdf=pdf)
    out["reference"] = ref.name
    return out


# --- сводка по срезам -------------------------------------------------------------------

SUMMARY = (
    ("text_dist", "текст: расхождение", False),
    ("missing", "пропущено", False),
    ("missing_layer", "пропущено: есть в слое PDF", False),
    ("extra", "лишнее", False),
    ("order", "не на месте", False),
    ("service", "служебное", False),
    ("para_f1", "абзацы F1", True),
    ("head_recall", "заголовки: полнота", True),
    ("head_precision", "заголовки: точность", True),
    ("notes_f1", "сноски F1", True),
)


def by_slice(rows: list[dict]) -> dict[str, dict[str, float]]:
    """Средние метрик по срезам (и «все») — каждая книга с одним весом."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r and r.get("scored"):
            groups[r.get("slice") or "?"].append(r)
            groups["все"].append(r)
    out: dict[str, dict[str, float]] = {}
    for name, rs in groups.items():
        row: dict[str, float] = {"books": len(rs)}
        for key, _, _ in SUMMARY:
            vals = [r[key] for r in rs if r.get(key) is not None]
            if vals:
                row[key] = round(sum(vals) / len(vals), 4)
        out[name] = row
    return out
