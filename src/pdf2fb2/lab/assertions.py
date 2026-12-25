"""Утверждения о страницах (по образцу olmOCR-Bench): проверяемые кодом факты «как должно
быть» о конкретных местах книги, у каждого — класс дефекта из каталога (`defects.py`).

Файл `~/books/samples/assertions/<имя>.txt` (имя — как у эталонов скелетов,
`bench.find_reference`), строка — одно утверждение:

    <стр.> <вид> <аргументы…> <класс> [# комментарий]

    43  para    "а точнее —" "вызубрить философию"   P1  # фраза не разорвана подписью
    *   absent  "free-culture.org/get-it"             T5  # колонтитул
    12  heading "Предуведомление" level=2 page=12   S4
    *   nochars U+E000-U+F8FF                         T3

Страница — номер страницы PDF (с единицы, как в отчёте), диапазон «12-14» или `*` (вся
книга). Для большинства видов это адрес для человека (где сверять с PDF); область поиска
она задаёт только у `absent`, `nochars`, `short` (страница ±1 по якорям `page-N` FB2).
Фразы — в двойных кавычках; сравниваются после нормализации, как в покрытии слов: NFKC,
регистр, ё→е, только слова (пунктуация и переносы не важны). Флаг `raw` — сравнивать
текст как есть (NFKC, регистр, пробелы): для «Batch- Normalized» и «= =». Ссылки на сноски
(`<a type="note">`) в текст абзаца не входят.

Виды (подробно — `docs/research/2026-12-24-evals.md`, разд. 5.2 А):
    present "A" [min=N]          фраза есть в тексте книги (в одном абзаце)
    absent "A" [max=N]           фразы нет (не больше N абзацев с ней)
    para "A" "B" …               фразы в одном абзаце, в этом порядке
    apart "A" "B"                фразы есть и в разных абзацах (подпись не вклеена)
    before "A" "B"               A раньше B в порядке чтения
    heading "A" [level=N] [page=N] [tol=N] [under="B"]
                                 A — заголовок раздела (title) нужного уровня, на странице
                                 PDF (±tol), внутри раздела с заголовком B
    noheading "A"                A — не заголовок и не подзаголовок
    footnote "A" [ref="слово"]   A — в тексте сноски; ссылка на неё стоит после слова
    noteref "слово"              после слова стоит ссылка на сноску
    in ЭЛЕМЕНТ "A"               A внутри элемента FB2: cite, epigraph, poem, subtitle,
                                 table, text-author, title, notes
    notin ЭЛЕМЕНТ "A"            A есть в книге и не внутри элемента
    nochars U+XXXX-U+YYYY [max=N]  символов из диапазона не больше N
    short [len=40] max=0.2       доля абзацев короче len знаков не больше max
    count ЧТО [min=N] [max=N]    число элементов: notes, noterefs, tables, images, cites,
                                 poems, epigraphs, headings, subtitles
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from pdf2fb2.text import words

KINDS = (
    "present",
    "absent",
    "para",
    "apart",
    "before",
    "heading",
    "noheading",
    "footnote",
    "noteref",
    "in",
    "notin",
    "nochars",
    "short",
    "count",
)
ELEMENTS = ("cite", "epigraph", "poem", "subtitle", "table", "text-author", "title", "notes")
COUNTS = (
    "notes",
    "noterefs",
    "tables",
    "images",
    "cites",
    "poems",
    "epigraphs",
    "headings",
    "subtitles",
)
LEAVES = ("p", "v", "subtitle", "text-author", "td", "th")
_COUNTED = {
    "table": "tables",
    "image": "images",
    "cite": "cites",
    "poem": "poems",
    "epigraph": "epigraphs",
}
_CLASS = re.compile(r"^[A-Z]\d+$")
_TOKEN = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"|"((?:[^"\\]|\\.)*)"|(#.*)$|(\S+)')
_OPT = re.compile(r'^(\w+)=(?:"((?:[^"\\]|\\.)*)"|(\S*))$')
_PAGE = re.compile(r"^(\*|\d+(?:-\d+)?)$")
_RANGE = re.compile(r"^U\+([0-9A-Fa-f]{4,6})(?:-U\+([0-9A-Fa-f]{4,6}))?$")
NOTE = "\x01"  # место ссылки на сноску в тексте абзаца


# --- разбор файла -----------------------------------------------------------------------


@dataclass
class Assertion:
    line: int
    page: str
    kind: str
    args: list[str]
    opts: dict[str, str]
    cls: str
    comment: str = ""
    source: str = ""

    @property
    def key(self) -> str:
        """Устойчивое имя утверждения для сравнения прогонов (строка без комментария)."""
        return self.source


@dataclass
class Parsed:
    items: list[Assertion] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _unq(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def parse_line(raw: str, no: int = 0) -> Assertion | None:
    """Одна строка → утверждение; пустая или комментарий → None; ошибка — ValueError."""
    toks: list[tuple[str, str]] = []  # (вид, значение): q — фраза, w — слово
    comment = ""
    body = raw
    for m in _TOKEN.finditer(raw):
        if m.group(1) is not None:
            toks.append(("o", f"{m.group(1)}={_unq(m.group(2))}"))
        elif m.group(3) is not None:
            toks.append(("q", _unq(m.group(3))))
        elif m.group(4) is not None:
            comment = m.group(4)[1:].strip()
            body = raw[: m.start()]
            break
        else:
            toks.append(("w", m.group(5)))
    if not toks:
        return None
    if len(toks) < 3 or toks[0][0] != "w" or toks[1][0] != "w":
        raise ValueError("ожидается «страница вид … класс»")
    page, kind = toks[0][1], toks[1][1]
    if not _PAGE.match(page):
        raise ValueError(f"страница {page!r}: число, «N-M» или «*»")
    if kind not in KINDS:
        raise ValueError(f"неизвестный вид {kind!r}")
    rest = toks[2:]
    if not rest or rest[-1][0] != "w" or not _CLASS.match(rest[-1][1]):
        raise ValueError("в конце строки нужен класс дефекта (P1, T5 …)")
    cls = rest.pop()[1]
    args: list[str] = []
    opts: dict[str, str] = {}
    i = 0
    while i < len(rest):
        t, v = rest[i]
        if t == "o" or (t == "w" and "=" in v):
            name, _, val = v.partition("=")
            opts[name] = val
        elif t == "w" and v == "raw":
            opts["raw"] = "1"
        else:
            args.append(v)
        i += 1
    source = " ".join(body.split())
    a = Assertion(no, page, kind, args, opts, cls, comment, source)
    _validate(a)
    return a


def _validate(a: Assertion) -> None:
    need = {
        "present": 1,
        "absent": 1,
        "para": 2,
        "apart": 2,
        "before": 2,
        "heading": 1,
        "noheading": 1,
        "footnote": 1,
        "noteref": 1,
        "in": 2,
        "notin": 2,
        "nochars": 1,
        "short": 0,
        "count": 1,
    }[a.kind]
    if len(a.args) < need:
        raise ValueError(f"{a.kind}: нужно аргументов не меньше {need}")
    phrases = a.args[1:] if a.kind in ("in", "notin", "nochars", "count") else a.args
    if a.kind in ("nochars", "count", "short"):
        phrases = []
    for ph in phrases + [v for k, v in a.opts.items() if k in ("under", "ref")]:
        if "raw" not in a.opts and not words(_HYPHEN.sub("", ph)):
            raise ValueError(f"во фразе {ph!r} нет слов — сравнивать как есть: raw")
    if a.kind in ("in", "notin") and a.args[0] not in ELEMENTS:
        raise ValueError(f"элемент {a.args[0]!r} не из {ELEMENTS}")
    if a.kind == "nochars" and not _RANGE.match(a.args[0]):
        raise ValueError("диапазон символов: U+E000-U+F8FF")
    if a.kind == "count" and a.args[0] not in COUNTS:
        raise ValueError(f"count: {a.args[0]!r} не из {COUNTS}")
    if a.kind == "short" and "max" not in a.opts:
        raise ValueError("short: нужен max=доля")
    for k in ("min", "max", "level", "page", "tol", "len"):
        if k in a.opts:
            try:
                float(a.opts[k])
            except ValueError:
                raise ValueError(f"{k}={a.opts[k]!r}: нужно число") from None


def parse(text: str, known: set[str] | None = None) -> Parsed:
    """Файл утверждений; `known` — id классов каталога (иначе класс не проверяется)."""
    out = Parsed()
    for no, raw in enumerate(text.splitlines(), 1):
        try:
            a = parse_line(raw, no)
        except ValueError as e:
            out.errors.append(f"стр. {no}: {e}")
            continue
        if a is None:
            continue
        if known is not None and a.cls not in known:
            out.errors.append(f"стр. {no}: класса {a.cls} нет в каталоге")
            continue
        out.items.append(a)
    return out


# --- книга ------------------------------------------------------------------------------


@dataclass
class Blk:
    tag: str
    text: str  # без ссылок на сноски
    marked: str  # NOTE на месте ссылок
    page: int  # страница PDF с единицы по ближайшему якорю, 0 — неизвестна
    anc: frozenset[str]  # элементы-предки (и сам тег)
    notes: bool  # в теле сносок
    note_id: str = ""  # id сноски, если в теле сносок
    links: tuple[str, ...] = ()  # id сносок, на которые ссылается абзац, по порядку


@dataclass
class Heading:
    text: str
    level: int
    page: int
    parent: str


@dataclass
class Book:
    blocks: list[Blk]
    headings: list[Heading]
    counts: Counter


def _local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _leaf_text(el) -> tuple[str, str, list[str]]:
    plain: list[str] = []
    marked: list[str] = []
    links: list[str] = []

    def rec(e, top: bool) -> None:
        if not top:
            if _local(e) == "a" and e.get("type") == "note":
                href = next((v for k, v in e.attrib.items() if k.endswith("href")), "")
                links.append(href.lstrip("#"))
                marked.append(NOTE)
                if e.tail:
                    plain.append(e.tail)
                    marked.append(e.tail)
                return
        if e.text:
            plain.append(e.text)
            marked.append(e.text)
        for c in e:
            rec(c, False)
        if not top and e.tail:
            plain.append(e.tail)
            marked.append(e.tail)

    rec(el, True)
    return "".join(plain), "".join(marked), links


def load_book(fb2: Path) -> Book:
    root = etree.parse(str(fb2)).getroot()
    blocks: list[Blk] = []
    headings: list[Heading] = []
    counts: Counter = Counter()
    page = 0

    def walk(el, anc: tuple[str, ...], notes: bool, note_id: str, depth: int, parent: str):
        nonlocal page
        tag = _local(el)
        if not tag:
            return
        pid = el.get("id") or ""
        if pid.startswith("page-") and pid[5:].isdigit():
            page = int(pid[5:])
        here = (*anc, tag)
        if tag in LEAVES and not (notes and "title" in anc):
            text, marked, links = _leaf_text(el)
            blocks.append(
                Blk(
                    tag,
                    text,
                    marked,
                    0 if notes else page,
                    frozenset(here),
                    notes,
                    note_id,
                    tuple(links),
                )
            )
            counts["noterefs"] += len(links)
            if tag == "subtitle" and not notes:
                counts["subtitles"] += 1
            # абзацы внутри ячеек и строк стихов не вкладываются глубже
            return
        if not notes and tag in _COUNTED:
            counts[_COUNTED[tag]] += 1
        if tag == "section":
            title = next((c for c in el if _local(c) == "title"), None)
            if notes:
                if el.get("id"):
                    counts["notes"] += 1
                    note_id = el.get("id")
            elif title is not None:
                ttext = " ".join(_leaf_text(p)[0] for p in title if _local(p) == "p")
                # страница заголовка — якорь первой его строки или текущая
                first = next((p for p in title if _local(p) == "p"), None)
                fid = first.get("id") if first is not None else ""
                hpage = int(fid[5:]) if fid and fid.startswith("page-") else page
                headings.append(Heading(ttext, depth + 1, hpage, parent))
                counts["headings"] += 1
                for c in el:
                    walk(c, here, notes, note_id, depth + 1, ttext)
                return
            for c in el:
                walk(c, here, notes, note_id, depth + 1, parent)
            return
        for c in el:
            walk(c, here, notes, note_id, depth, parent)

    for body in (c for c in root if _local(c) == "body"):
        notes = body.get("name") == "notes"
        for c in body:
            if notes and _local(c) == "title":
                continue
            walk(c, ("body",), notes, "", 0, "")
    return Book(blocks, headings, counts)


# --- сравнение текста -------------------------------------------------------------------


_HYPHEN = re.compile(r"[-\u2010\u2011\u00ad]\s*")


def norm(s: str, raw: bool = False) -> str:
    """Нормализованный текст с пробелами по краям (поиск по границам слов). Без `raw`
    дефисы с пробелом после них убираются: «стра- ницу», «стра-ницу» и «страницу» равны."""
    if raw:
        s = unicodedata.normalize("NFKC", s).lower().replace("ё", "е").replace("\u00ad", "")
        return " " + " ".join(s.split()) + " "
    return " " + " ".join(words(_HYPHEN.sub("", s))) + " "


def _has(text: str, phrase: str, raw: bool) -> bool:
    p = norm(phrase, raw)
    if raw:
        return p.strip() in norm(text, raw)
    return p in norm(text, raw)


def _pages(a: Assertion) -> tuple[int, int] | None:
    if a.page == "*":
        return None
    lo, _, hi = a.page.partition("-")
    return int(lo) - 1, int(hi or lo) + 1


def _in_pages(b: Blk, span: tuple[int, int] | None) -> bool:
    return span is None or (b.page and span[0] <= b.page <= span[1])


@dataclass
class Result:
    assertion: Assertion
    ok: bool
    detail: str = ""


def _short(s: str, n: int = 60) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def check(a: Assertion, book: Book) -> Result:
    raw = "raw" in a.opts
    k = a.kind
    main = [b for b in book.blocks if not b.notes]
    if k == "present":
        n = sum(_has(b.text, a.args[0], raw) for b in book.blocks)
        need = int(float(a.opts.get("min", 1)))
        return Result(a, n >= need, f"абзацев с фразой: {n}")
    if k == "absent":
        span = _pages(a)
        hits = [b for b in book.blocks if _in_pages(b, span) and _has(b.text, a.args[0], raw)]
        lim = int(float(a.opts.get("max", 0)))
        where = ", ".join(str(p) for p in sorted({b.page for b in hits})[:8])
        return Result(
            a,
            len(hits) <= lim,
            f"абзацев с фразой: {len(hits)}" + (f" (стр. {where})" if hits else ""),
        )
    if k == "para":
        for b in book.blocks:
            t = norm(b.text, raw)
            pos = 0
            for ph in a.args:
                p = norm(ph, raw)
                p = p.strip() if raw else p
                i = t.find(p, pos)
                if i < 0:
                    break
                pos = i + len(p) - (0 if raw else 1)
            else:
                return Result(a, True, f"стр. {b.page}")
        first = [b for b in book.blocks if _has(b.text, a.args[0], raw)]
        if not first:
            return Result(a, False, "первой фразы нет в книге")
        return Result(a, False, f"не в одном абзаце: «{_short(first[0].text)}»")
    if k == "apart":
        x = [b for b in book.blocks if _has(b.text, a.args[0], raw)]
        y = [b for b in book.blocks if _has(b.text, a.args[1], raw)]
        if not x or not y:
            return Result(a, False, "нет " + ("первой" if not x else "второй") + " фразы")
        both = [b for b in x if _has(b.text, a.args[1], raw)]
        return Result(a, not both, f"в одном абзаце: стр. {both[0].page}" if both else "")
    if k == "before":

        def first(ph: str) -> tuple[int, int] | None:
            for i, b in enumerate(main):
                t = norm(b.text, raw)
                j = t.find(norm(ph, raw).strip() if raw else norm(ph, raw))
                if j >= 0:
                    return i, j
            return None

        x, y = first(a.args[0]), first(a.args[1])
        if x is None or y is None:
            return Result(a, False, "нет " + ("первой" if x is None else "второй") + " фразы")
        return Result(a, x < y, f"абзацы {x[0]} и {y[0]}")
    if k == "heading":
        cands = [h for h in book.headings if _has(h.text, a.args[0], raw)]
        if not cands:
            subs = [b for b in main if b.tag == "subtitle" and _has(b.text, a.args[0], raw)]
            return Result(a, False, "не заголовок" + (" (подзаголовок)" if subs else ""))
        tol = int(float(a.opts.get("tol", 0)))

        def fits(h: Heading) -> list[str]:
            bad = []
            if "level" in a.opts and h.level != int(float(a.opts["level"])):
                bad.append(f"уровень {h.level}")
            if "page" in a.opts and abs(h.page - int(float(a.opts["page"]))) > tol:
                bad.append(f"стр. {h.page}")
            if "under" in a.opts and not _has(h.parent, a.opts["under"], raw):
                bad.append(f"внутри «{_short(h.parent, 40)}»")
            return bad

        for h in cands:
            if not fits(h):
                return Result(a, True, f"уровень {h.level}, стр. {h.page}")
        return Result(a, False, "; ".join(fits(cands[0])))
    if k == "noheading":
        hs = [h.text for h in book.headings if _has(h.text, a.args[0], raw)]
        hs += [b.text for b in main if b.tag == "subtitle" and _has(b.text, a.args[0], raw)]
        return Result(a, not hs, f"заголовков с фразой: {len(hs)}")
    if k == "footnote":
        notes = [b for b in book.blocks if b.notes and _has(b.text, a.args[0], raw)]
        if not notes:
            inmain = any(_has(b.text, a.args[0], raw) for b in main)
            return Result(a, False, "в основном тексте, не в сноске" if inmain else "нет в книге")
        if "ref" not in a.opts:
            return Result(a, True, f"сноска {notes[0].note_id}")
        ids = {b.note_id for b in notes}
        w = norm(a.opts["ref"], raw)
        for b in main:
            parts = b.marked.split(NOTE)
            for part, nid in zip(parts, b.links, strict=False):
                if nid in ids and norm(part, raw).endswith(w):
                    return Result(a, True, f"сноска {nid}, стр. {b.page}")
        linked = any(nid in ids for b in main for nid in b.links)
        return Result(a, False, "ссылка не после слова" if linked else "на сноску нет ссылки")
    if k == "noteref":
        w = norm(a.args[0], raw)
        for b in main:
            parts = b.marked.split(NOTE)
            for part in parts[:-1]:
                if norm(part, raw).endswith(w):
                    return Result(a, True, f"стр. {b.page}")
        return Result(a, False, "ссылки после слова нет")
    if k in ("in", "notin"):
        elem, ph = a.args[0], a.args[1]
        hits = [b for b in book.blocks if _has(b.text, ph, raw)]
        if not hits:
            return Result(a, False, "фразы нет в книге")

        def inside(b: Blk) -> bool:
            return b.notes if elem == "notes" else elem in b.anc

        n = sum(inside(b) for b in hits)
        if k == "in":
            return Result(a, n > 0, f"внутри {elem}: {n} из {len(hits)}")
        return Result(a, n == 0, f"внутри {elem}: {n} из {len(hits)}")
    if k == "nochars":
        m = _RANGE.match(a.args[0])
        lo = int(m.group(1), 16)
        hi = int(m.group(2) or m.group(1), 16)
        span = _pages(a)
        n = 0
        pages: Counter = Counter()
        for b in book.blocks:
            if not _in_pages(b, span):
                continue
            c = sum(lo <= ord(ch) <= hi for ch in b.text)
            if c:
                n += c
                pages[b.page] += c
        lim = int(float(a.opts.get("max", 0)))
        top = ", ".join(str(p) for p, _ in pages.most_common(5))
        return Result(a, n <= lim, f"символов: {n}" + (f" (стр. {top})" if n else ""))
    if k == "short":
        span = _pages(a)
        ln = int(float(a.opts.get("len", 40)))
        ps = [
            b
            for b in main
            if b.tag == "p"
            and not (b.anc & {"title", "table", "poem", "epigraph"})
            and _in_pages(b, span)
            and b.text.strip()
        ]
        if not ps:
            return Result(a, False, "абзацев нет")
        n = sum(len(b.text.strip()) < ln for b in ps)
        share = n / len(ps)
        return Result(
            a, share <= float(a.opts["max"]), f"короче {ln}: {n} из {len(ps)} ({share:.0%})"
        )
    if k == "count":
        n = book.counts.get(a.args[0], 0)
        ok = True
        if "min" in a.opts:
            ok &= n >= float(a.opts["min"])
        if "max" in a.opts:
            ok &= n <= float(a.opts["max"])
        return Result(a, ok, f"{a.args[0]}: {n}")
    raise ValueError(k)  # pragma: no cover — вид проверен при разборе


def evaluate(fb2: Path, parsed: Parsed) -> list[Result]:
    book = load_book(fb2)
    return [check(a, book) for a in parsed.items]


def known_classes() -> set[str] | None:
    from pdf2fb2.lab import defects

    try:
        return set(defects.load())
    except (OSError, defects.CatalogError):
        return None


def score(fb2: Path, ref: Path) -> dict:
    """Оценщик bench: FB2 и файл утверждений → итог по утверждениям и классам."""
    parsed = parse(ref.read_text(encoding="utf-8"), known_classes())
    results = evaluate(fb2, parsed)
    by: dict[str, list[int]] = {}
    for r in results:
        row = by.setdefault(r.assertion.cls, [0, 0])
        row[0] += r.ok
        row[1] += 1
    return {
        "reference": ref.name,
        "scored": True,
        "total": len(results),
        "passed": sum(r.ok for r in results),
        "by_class": dict(sorted(by.items())),
        "errors": parsed.errors,
        "results": [
            {
                "key": r.assertion.key,
                "cls": r.assertion.cls,
                "ok": r.ok,
                "line": r.assertion.line,
                "detail": r.detail,
            }
            for r in results
        ],
    }


def changes(old: dict | None, new: dict | None) -> tuple[list[dict], list[dict]]:
    """Утверждения, которые стали выполняться и перестали, между двумя итогами `score`."""
    if not old or not new:
        return [], []
    was = {r["key"]: r["ok"] for r in old.get("results", [])}
    fixed = [r for r in new.get("results", []) if r["ok"] and was.get(r["key"]) is False]
    broke = [r for r in new.get("results", []) if not r["ok"] and was.get(r["key"]) is True]
    return fixed, broke
