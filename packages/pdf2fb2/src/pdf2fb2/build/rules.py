"""Этап 6: чистка и сборка книги по правилам (без LLM).

Из IR (`extract.Doc`) — модель книги (`book.Book`): абзацы через границы страниц, переносы,
сноски внизу страницы с привязкой к маркерам, заголовки по закладкам (или по кеглю), код,
картинки. Каждый элемент несёт `sources` — id строк PDF; проверки (этап 4) по ним убеждаются,
что ничего не потеряно и не задвоено.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from pdf2fb2.build.headings import find as find_headings
from pdf2fb2.build.headings import fix_levels, is_label
from pdf2fb2.model.book import (
    Author,
    Binary,
    Book,
    Cell,
    Cite,
    Epigraph,
    Image,
    Inline,
    Note,
    NoteRef,
    Para,
    Poem,
    Section,
    Styled,
    Table,
    Text,
)
from pdf2fb2.model.ir import BODY, Doc, Line, Span
from pdf2fb2.text import words

# --- что собираем по ходу ---------------------------------------------------------------


@dataclass
class Item:
    """Элемент потока книги до раскладки по секциям."""

    kind: str  # heading, para, image
    sources: list[str] = field(default_factory=list)
    inlines: list[Inline] = field(default_factory=list)
    level: int = 0  # для heading
    title: list[Para] = field(default_factory=list)  # для heading
    image: Image | None = None
    table: Table | None = None
    subtitle: bool = False
    block: object | None = None  # готовый блок книги (Cite, Poem, Epigraph) — этап 17
    lines_inl: list[list[Inline]] = field(default_factory=list)  # строки абзаца (для стихов)
    # состояние открытого абзаца
    last: Line | None = None
    line_x0: float | None = None  # левый край видимой строки, частью которой была `last`
    bullet_x: float | None = None
    # рисунок или таблица: края по горизонтали — встать в поток перед строкой своей колонки
    x_span: tuple[float, float] | None = None


@dataclass
class Margins:
    left: float
    right: float


@dataclass
class Ctx:
    doc: Doc
    pdf: pymupdf.Document
    body_size: float
    vocab: Counter[str]  # частоты слов документа — для решений о переносах
    hyph_vocab: Counter[str]  # «мир-системы» как слово с дефисом внутри строки
    by_page: dict[int, list[Line]] = field(default_factory=dict)
    binaries: list[Binary] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    stats: Counter[str] = field(default_factory=Counter)
    dropped: dict[str, str] = field(default_factory=dict)  # id строки -> причина
    hyphen_guesses: Counter[tuple[str, str]] = field(default_factory=Counter)  # (до, после)
    # заголовки без строк: страница -> (высота, перед которой встать; -1 — в начало)
    synthetic: dict[int, list[tuple[float, Item]]] = field(default_factory=dict)
    heading_source: str = ""  # откуда структура: закладки, печатное оглавление, оформление
    structure: dict = field(default_factory=dict)  # источник структуры, см. Built.structure
    flow: dict[int, list[Line]] = field(default_factory=dict)  # строки текста страницы
    page_margins: dict[int, Margins] = field(default_factory=dict)
    _margin_cache: dict[str, Margins] = field(default_factory=dict)
    _lines: dict[str, Line] = field(default_factory=dict)

    def margin_for(self, ln: Line) -> Margins | None:
        m = self._margin_cache.get(ln.id)
        if m is None and ln.page in self.flow:
            m = line_margins(ln, self.flow[ln.page], self.page_margins.get(ln.page))
            self._margin_cache[ln.id] = m
        return m

    def line(self, lid: str) -> Line | None:
        if not self._lines:
            self._lines = {ln.id: ln for ln in self.doc.lines}
        return self._lines.get(lid)

    def line_size(self, lid: str) -> float | None:
        ln = self.line(lid)
        return ln.size if ln else None


@dataclass
class Built:
    book: Book
    stats: dict
    dropped: dict[str, str]  # строки, выброшенные сборкой, с причиной (для проверок)
    hyphen_guesses: Counter[tuple[str, str]] = field(default_factory=Counter)
    # откуда взята структура и что обещал источник: (уровень, заголовок) — для проверки
    structure: dict = field(default_factory=dict)
    blocks: object | None = None  # blocks.Result: виды блоков (этап 17)
    # текст ячейки таблицы из строк PDF по id (этап 19, `repair`): переносы — как в абзацах
    cell: Callable[[list[str]], list[Inline]] | None = None


_BULLET = re.compile(r"^\s*([•▪◦●■–—\-*]|\d{1,2}[.)]|[a-zа-я]\))[\s\t]", re.I)
_NOTE_LABEL = re.compile(r"^\s*(\d{1,3}|[*∗]{1,3}|[†‡§])\s*$")
_NOTE_START = re.compile(r"^\s*(\d{1,3}|[*∗]{1,3}|[†‡§])[\s.)]")
_END_PUNCT = tuple('.!?…:;»"”)')


# --- вход -------------------------------------------------------------------------------


def build(
    doc: Doc, pdf_path: Path, revise: Callable | None = None, classify: Callable | None = None
) -> Built:
    """Собрать книгу; плюс счётчики правил и выброшенные строки (для отчёта).

    `revise(doc, by_page, found, body_size)` — правка найденных заголовков до сборки
    (этап 17, `structure.revise`): меняет `found` на месте.
    `classify(groups, pdf) -> blocks.Result` — роли групп блоков (этап 17, `blocks`):
    ставит `Group.role`; без него группы только считаются."""
    pdf = pymupdf.open(pdf_path)
    by_page = doc.page_lines()
    ctx = Ctx(doc, pdf, doc.stats.get("body_size") or 10.0, *_vocab(doc), by_page=by_page)
    for lid in _page_marks(doc, by_page, ctx.body_size):
        ctx.dropped[lid] = PAGE_MARK
    ctx.stats["page_marks"] = sum(r == PAGE_MARK for r in ctx.dropped.values())
    headings = _headings(doc, by_page, ctx, revise)

    items: list[Item] = []
    emitted: set[int] = set()  # заголовки, уже вставленные в поток
    open_para: Item | None = None
    for pno in range(len(doc.pages)):
        lines = [ln for ln in by_page.get(pno, []) if ln.role == BODY and ln.id not in ctx.dropped]
        notes_zone = _footnotes(lines, ctx)
        labels, note_ids = _attach_notes(pno, notes_zone, ctx)
        flow = [ln for ln in lines if ln.id not in note_ids]
        figs, fig_lines = _figures(pno, flow, ctx, headings)
        flow = [ln for ln in flow if ln.id not in fig_lines]
        tabs, tab_lines = _tables(pno, flow, ctx, headings)
        figs += tabs
        flow = [ln for ln in flow if ln.id not in tab_lines]
        forms, form_lines = _formulas(pno, flow, ctx, headings)
        figs += forms
        flow = [ln for ln in flow if ln.id not in form_lines]
        _count_layout_as_text(pno, lines, flow, ctx)
        if not flow and not figs and doc.pages[pno].images and not doc.pages[pno].scanned:
            figs = [_page_image(pno, ctx)]  # страница-картинка (обложка, вклейка)
        margin = _page_margins(pno, flow, ctx)
        synth = sorted(ctx.synthetic.get(pno, []), key=lambda x: x[0])
        while synth and synth[0][0] < 0:
            items.append(synth.pop(0)[1])
            emitted.add(id(items[-1]))
            open_para = None
        pending = sorted(figs, key=lambda f: f[0])
        for ln in flow:
            while synth and synth[0][0] <= ln.bbox[1]:
                items.append(synth.pop(0)[1])
                emitted.add(id(items[-1]))
                open_para = None
            while pending and pending[0][0] <= ln.bbox[1] and _beside(pending[0][1], ln, flow):
                items.append(pending.pop(0)[1])
                open_para = None
            h = headings.get(ln.id)
            if h is not None:
                if h.kind == "heading":
                    if id(h) in emitted:
                        continue
                    emitted.add(id(h))
                    _heading_refs(h, labels, ctx)
                    items.append(h)
                    open_para = None
                continue  # строка уже вошла в заголовок
            if _is_code(ln):
                items.append(Item("para", [ln.id], _code_inlines(ln)))
                open_para = None
                continue
            if open_para is not None and _drop_cap(open_para, ln, ctx):
                _append_line(open_para, ln, pno, labels, ctx, joiner="")
                ctx.stats["drop_caps"] += 1
                continue
            if open_para is not None and _continues(
                open_para, ln, ctx.margin_for(ln) or margin, ctx
            ):
                _append_line(open_para, ln, pno, labels, ctx)
                continue
            open_para = Item("para")
            if _BULLET.match(ln.text):
                open_para.bullet_x = ln.bbox[0]
            if _is_subtitle(ln, ctx):
                open_para.subtitle = True
            _append_line(open_para, ln, pno, labels, ctx)
            items.append(open_para)
        for _, img in pending:
            items.append(img)
            open_para = None
        for _, h in synth:
            items.append(h)
            emitted.add(id(h))
            open_para = None

    items = _endnotes(items, ctx)
    items = fix_levels(items, _title_text, typographic=ctx.heading_source == "оформление")
    items, block_res = _blockify(items, ctx, classify)
    book = Book(
        title=doc_title(doc),
        lang=doc.stats.get("lang", "ru"),
        authors=doc_authors(doc),
        sections=_nest(items),
        notes=ctx.notes,
        notes_title="Примечания" if doc.stats.get("lang") == "ru" else "Notes",
        binaries=ctx.binaries,
    )
    if ctx.binaries and doc.pages and (not by_page.get(0) or ctx.stats["ocr_cover"]):
        book.cover_id = ctx.binaries[0].id
    lines_by_id = {ln.id: ln for ln in doc.lines}

    def cell(ids: list[str]) -> list[Inline]:
        it = Item("para")
        for ln in sorted(
            (lines_by_id[i] for i in ids), key=lambda x: (round(x.bbox[1]), x.bbox[0])
        ):
            _append_line(it, ln, ln.page, {}, ctx)
        return it.inlines

    return Built(
        book, dict(ctx.stats), ctx.dropped, ctx.hyphen_guesses, ctx.structure, block_res, cell
    )


# --- метки страниц оригинала ------------------------------------------------------------

PAGE_MARK = "метка страницы оригинала"
_PAGE_MARK_RE = re.compile(r"^\s*\[\s*([0-9]{1,4}|[ivxlcdm]{1,6})\s*\]\s*$", re.I)


def _page_marks(doc: Doc, by_page: dict[int, list[Line]], body: float) -> list[str]:
    """Номера страниц печатного оригинала на полях («[241]» у книг Gutenberg из HTML):
    отдельная строка мельче основного кегля, левее или правее полосы набора. В потоке они
    рвут абзац посреди предложения, поэтому выбрасываются с причиной до сборки абзацев.
    Чтобы не задеть метки списка литературы или ячейки таблиц («[0101]»), нужна серия: не
    меньше 5 на книгу, не больше 3 на страницу, числа в основном растут."""
    cands: list[Line] = []
    for lines in by_page.values():
        main = [
            ln
            for ln in lines
            if ln.role == BODY and abs(ln.size - body) < 0.6 and len(ln.text.strip()) > 20
        ]
        if len(main) < 3:
            continue
        left = Counter(round(ln.bbox[0]) for ln in main).most_common(1)[0][0]
        rights = sorted(ln.bbox[2] for ln in main)
        right = rights[int(0.9 * (len(rights) - 1))]
        for ln in lines:
            if ln.role != BODY or not _PAGE_MARK_RE.match(ln.text) or ln.size > body - 0.5:
                continue
            if ln.bbox[2] <= left + 1 or ln.bbox[0] >= right - 1:
                cands.append(ln)
    per = Counter(ln.page for ln in cands)
    if len(cands) < 5 or max(per.values()) > 3:
        return []
    nums = [
        int(m.group(1))
        for ln in cands
        if (m := _PAGE_MARK_RE.match(ln.text)) and m.group(1).isdigit()
    ]
    ups = sum(b > a for a, b in zip(nums, nums[1:], strict=False))
    if len(nums) > 1 and ups < 0.8 * (len(nums) - 1):
        return []
    return [ln.id for ln in cands]


# --- словарь документа ------------------------------------------------------------------


def _vocab(doc: Doc) -> tuple[Counter[str], Counter[str]]:
    vocab: Counter[str] = Counter()
    hyph: Counter[str] = Counter()
    for ln in doc.lines:
        if ln.role != BODY:
            continue
        t = ln.text.replace("\u00ad", "")
        vocab.update(words(t))
        for m in re.finditer(r"([^\W\d_]+)-([^\W\d_]+)", t.lower().replace("ё", "е")):
            hyph[m.group(1) + "-" + m.group(2)] += 1
    return vocab, hyph


# --- текст строки -> строчные элементы --------------------------------------------------


def _span_style(s: Span, line_size: float, base: float | None = None) -> str | None:
    """Надстрочный (флаг PDF или мелкий кегль) или подстрочный: мелкий span, низ которого
    ниже низа основного текста строки (`base`) — индекс «PSL₂», «log₂», а не метка сноски."""
    small = s.size < 0.8 * line_size
    if small and not s.flags & 1 and base is not None and s.y1 > base + 0.05 * line_size:
        return "sub"
    if s.flags & 1 or small:
        return "sup"
    return None


def _base(ln: Line) -> float | None:
    """Низ основного текста строки — медиана низа span обычного кегля."""
    ys = [s.y1 for s in ln.spans if s.text.strip() and s.size >= 0.8 * ln.size]
    return statistics.median(ys) if ys else None


def _line_inlines(ln: Line, pno: int, labels: dict[str, str], ctx: Ctx) -> list[Inline]:
    """Строка -> inlines: курсив/полужирный, надстрочные; маркеры сносок -> NoteRef."""
    size = ln.size
    base = _base(ln)
    code_line = _is_code(ln)  # строка кода целиком — у неё своё оформление
    out: list[Inline] = []
    for i, s in enumerate(ln.spans):
        text = s.text  # мягкие переносы решаются при склейке строк
        if not text:
            continue
        style = _span_style(s, size, base)
        if style and text.strip() == NOT_SIGN:
            style = None  # знак переноса FineReader мелким span («раз¬») — не надстрочный
        sup = style == "sup"
        m = _NOTE_LABEL.match(text) if sup else None
        if m and m.group(1) in labels:
            # каждая сноска — один маркер; повторная «2» на странице — это степень
            out.append(NoteRef(labels.pop(m.group(1)), m.group(1)))
            ctx.stats["note_refs"] += 1
            out += _gap_after(ln, i, out[:-1])
            continue
        star = re.search(r"([*∗]{1,3})(\s*)$", text) if not sup else None
        if star and star.group(1) in labels and text[: star.start()].strip():
            # «Заголовок*»: звёздочка обычным кеглем — маркер сноски
            out.append(Text(text[: star.start()]))
            out.append(NoteRef(labels.pop(star.group(1)), star.group(1)))
            out.append(Text(star.group(2)))
            ctx.stats["note_refs"] += 1
            continue
        lead = trail = ""
        mono = s.mono and not code_line and bool(text.strip())
        if mono:
            # «файл hello.c»: моноширинное слово в строке (T7) — <code>, пробелы вокруг — нет
            core = text.strip()
            i0 = text.index(core)
            lead, trail = text[:i0], text[i0 + len(core) :]
            text = core
        node: Inline = Text(text)
        if style and text.strip():
            node = Styled(style, [node])
        if mono:
            node = Styled("code", [node])
        if s.italic and text.strip():
            node = Styled("emphasis", [node])
        if s.bold and text.strip() and not _all_bold(ln):
            node = Styled("strong", [node])
        out += [x for x in (Text(lead), node, Text(trail)) if not isinstance(x, Text) or x.text]
        if sup:
            out += _gap_after(ln, i, out[:-1])
    return _merge(_join_code(out))


def _is_code_inline(x: Inline) -> bool:
    return isinstance(x, Styled) and x.style == "code"


def _join_code(xs: list[Inline]) -> list[Inline]:
    """«<code>The</code> <code>copyright</code>» (span на слово) → один <code> с пробелами."""
    out: list[Inline] = []
    for x in xs:
        if (
            _is_code_inline(x)
            and len(out) >= 2
            and isinstance(out[-1], Text)
            and not out[-1].text.strip()
            and _is_code_inline(out[-2])
        ):
            gap = out.pop()
            prev = out.pop()
            assert isinstance(prev, Styled) and isinstance(x, Styled)
            x = Styled("code", _merge(prev.children + [gap] + x.children))
        out.append(x)
    return out


def _gap_after(ln: Line, i: int, before: list[Inline]) -> list[Inline]:
    """Пробел после надстрочного span — если в PDF он только промежутком, без глифа: метка
    сноски станет ссылкой, и слова вокруг неё слиплись бы («так²создается»)."""
    nxt = ln.spans[i + 1] if i + 1 < len(ln.spans) else None
    if (
        nxt is not None
        and nxt.text[:1].isalnum()
        and before
        and not _ends_space(before[-1])
        and nxt.x0 - ln.spans[i].x1 >= 0.2 * ln.size
    ):
        return [Text(" ")]
    return []


def _ends_space(x: Inline) -> bool:
    t = _last_text([x])
    return t is None or not t.text or t.text[-1].isspace()


def _all_bold(ln: Line) -> bool:
    return all(s.bold for s in ln.spans if s.text.strip())


def _merge(xs: list[Inline]) -> list[Inline]:
    """Склеить соседние одинаково оформленные куски — меньше мусорных тегов в FB2."""
    out: list[Inline] = []
    for x in xs:
        if out and type(x) is type(out[-1]):
            prev = out[-1]
            if isinstance(x, Text) and isinstance(prev, Text):
                out[-1] = Text(prev.text + x.text)
                continue
            if (
                isinstance(x, Styled)
                and isinstance(prev, Styled)
                and x.style == prev.style
                and len(x.children) == len(prev.children) == 1
            ):
                merged = _merge(prev.children + x.children)
                out[-1] = Styled(x.style, merged)
                continue
        out.append(x)
    return out


def _last_text(inlines: list[Inline]) -> Text | None:
    for x in reversed(inlines):
        if isinstance(x, Text):
            return x
        if isinstance(x, Styled):
            t = _last_text(x.children)
            if t is not None:
                return t
        if isinstance(x, NoteRef):
            return None
    return None


def _first_text(inlines: list[Inline]) -> Text | None:
    for x in inlines:
        if isinstance(x, Text):
            return x
        if isinstance(x, Styled):
            t = _first_text(x.children)
            if t is not None:
                return t
    return None


def _drop_cap(item: Item, ln: Line, ctx: Ctx) -> bool:
    """Буквица: абзац — одна крупная буква, следующая строка начинается со строчной."""
    prev = item.last
    if prev is None or len(item.sources) != 1:
        return False
    t = prev.text.strip()
    return (
        len(t) == 1
        and t.isalpha()
        and prev.size >= 2 * ctx.body_size
        and ln.text.lstrip()[:1].islower()
        and prev.page == ln.page
    )


def _append_line(
    item: Item, ln: Line, pno: int, labels: dict[str, str], ctx: Ctx, joiner: str | None = None
) -> None:
    new = _line_inlines(ln, pno, labels, ctx)
    item.lines_inl.append(list(new))
    if item.inlines and joiner == "":
        tail = _last_text(item.inlines)
        head = _first_text(new)
        if tail is not None:
            tail.text = tail.text.strip()
        if head is not None:
            head.text = head.text.lstrip()
        item.inlines = _merge(item.inlines + new)
    elif item.inlines:
        tail = _last_text(item.inlines)
        head = _first_text(new)
        joiner = " "
        if tail is not None and head is not None:
            t = tail.text.rstrip()
            h = head.text.lstrip()
            joiner, t = _dehyphenate(t, h, ctx)
            tail.text = t
            head.text = h
        else:
            if tail is not None:
                tail.text = tail.text.rstrip()
            if head is not None:
                head.text = head.text.lstrip()
        item.inlines = (
            _merge(item.inlines + [Text(joiner)] + new) if joiner else _merge(item.inlines + new)
        )
    else:
        head = _first_text(new)
        if head is not None:
            head.text = head.text.lstrip()
        item.inlines = new
    prev = item.last
    if prev is None or not _same_line(prev, ln):
        item.line_x0 = ln.bbox[0]
    item.sources.append(ln.id)
    item.last = ln


def _same_line(prev: Line, ln: Line) -> bool:
    """`ln` — продолжение той же видимой строки, что и `prev` (P6): PDF разрезал строку
    широким пробелом (TeX без \\frenchspacing ставит его после точки) или формулой в строке
    на несколько строк извлечения на одной высоте. Новый абзац посреди строки не начинается.
    Части одного блока — с просветом до `SAME_LINE_GAP`; разных блоков (формула с индексами
    разбивает и блоки) — только вплотную: просвет между колонками шире."""
    if prev.page != ln.page or abs(prev.size - ln.size) >= 0.5:
        return False
    em = max(ln.size, 6.0)
    top, bottom = max(prev.bbox[1], ln.bbox[1]), min(prev.bbox[3], ln.bbox[3])
    height = min(prev.bbox[3] - prev.bbox[1], ln.bbox[3] - ln.bbox[1])
    if height <= 0 or bottom - top < 0.7 * height:
        return False
    gap = ln.bbox[0] - prev.bbox[2]
    if prev.block == ln.block:
        return -0.3 * em <= gap < SAME_LINE_GAP * em
    return -0.3 * em <= gap < SAME_LINE_GAP_BLOCKS * em


SAME_LINE_GAP = 1.5  # просвет между частями строки одного блока, em (ячейки таблицы — дальше)
SAME_LINE_GAP_BLOCKS = 0.6  # то же для частей из разных блоков, em


def _dehyphenate(tail: str, head: str, ctx: Ctx) -> tuple[str, str]:
    """Стык строк: вернуть (соединитель, хвост без переноса)."""
    if tail.endswith("\u00ad"):
        ctx.stats["hyphen_soft"] += 1
        return "", tail[:-1]
    if tail.endswith(NOT_SIGN) and len(tail) >= 2 and tail[-2].isalpha() and head[:1].isalpha():
        # «¬» после буквы в конце строки — знак переноса FineReader (P4): слово склеивается
        ctx.stats["hyphen_not_sign"] += 1
        return "", tail[:-1]
    if not tail.endswith(("-", "\u2010")) or len(tail) < 2 or not tail[-2].isalpha():
        return " ", tail
    m1 = re.search(r"([^\W\d_]+)[-\u2010]$", tail)
    m2 = re.match(r"([^\W\d_]+)", head)
    if not m1 or not m2:
        return " ", tail
    a, b = m1.group(1).lower().replace("ё", "е"), m2.group(1).lower().replace("ё", "е")
    joined, hyph = ctx.vocab[a + b], ctx.hyph_vocab[a + "-" + b]
    if head[:1].isupper() or (hyph > joined):
        ctx.stats["hyphen_kept"] += 1
        return "", tail  # «мир-системы», «Северо-Западный»: дефис настоящий
    ctx.stats["hyphen_joined" if joined else "hyphen_guess"] += 1
    if not joined:
        ctx.hyphen_guesses[(m1.group(1), m2.group(1))] += 1  # спросим у модели
    return "", tail[:-1]


NOT_SIGN = "\u00ac"  # «¬»: FineReader ставит его на перенос слова
# «¬» после буквы перед пробелом или в конце — перенос, не склеенный со следующей строкой
# (конец абзаца, страница); логическое «¬P» стоит перед буквой, его не трогаем
_STRAY_NOT_SIGN = re.compile(r"(?<=[^\W\d_])\u00ac(?=\s|$)")


def _sanitize_inlines(xs: list[Inline]) -> list[Inline]:
    """Мягкие переносы и оставшиеся знаки переноса «¬» внутри строк в книге не нужны."""
    for x in xs:
        if isinstance(x, Text):
            x.text = x.text.replace("\u00ad", "").replace("\t", " ")
            x.text = _STRAY_NOT_SIGN.sub("", x.text)
        elif isinstance(x, Styled):
            _sanitize_inlines(x.children)
    return xs


# --- абзацы -----------------------------------------------------------------------------


def _margins(lines: list[Line], ctx: Ctx) -> Margins:
    xs = [round(ln.bbox[0]) for ln in lines if abs(ln.size - ctx.body_size) < 0.6]
    rs = [round(ln.bbox[2]) for ln in lines if abs(ln.size - ctx.body_size) < 0.6]
    if not xs:
        xs = [round(ln.bbox[0]) for ln in lines] or [0]
        rs = [round(ln.bbox[2]) for ln in lines] or [0]
    left = Counter(xs).most_common(1)[0][0]
    right = sorted(rs)[int(len(rs) * 0.9)] if rs else 0
    return Margins(left, right)


def _page_margins(pno: int, lines: list[Line], ctx: Ctx) -> Margins:
    """Поля страницы в целом; строки получают свои поля через ctx.margin_for."""
    ctx.flow[pno] = lines
    ctx.page_margins[pno] = _margins(lines, ctx)
    return ctx.page_margins[pno]


def _mode(xs: list[float]) -> tuple[float, int]:
    c = Counter(round(x / 2) * 2 for x in xs)
    v, n = c.most_common(1)[0]
    return float(v), n


def line_margins(ln: Line, lines: list[Line], page: Margins | None = None) -> Margins:
    """Поля «по соседям»: строки того же кегля на странице, начинающиеся там же.
    Правое поле — мода правых краёв (строки с выключкой кончаются в одной точке): так
    колонки, аннотации, цитаты и сноски получают свои поля без явного поиска колонок.
    Левое — мода левых краёв строк, начинающихся там же или левее (красная строка — правее)."""
    em = max(ln.size, 6.0)
    same = [x for x in lines if abs(x.size - ln.size) < 1.0]
    rpeers = [x for x in same if abs(x.bbox[0] - ln.bbox[0]) <= 1.0 * em] or [ln]
    lpeers = [x for x in same if ln.bbox[0] - 3 * em <= x.bbox[0] <= ln.bbox[0] + 0.5 * em]
    right, n = _mode([x.bbox[2] for x in rpeers])
    if n < 3:
        # соседей мало (строка по центру, одиночная): поле страницы, а не свой край
        right = page.right if page else max(x.bbox[2] for x in rpeers)
    left, _ = _mode([x.bbox[0] for x in lpeers or [ln]])
    return Margins(left, right)


def _continues(item: Item, ln: Line, m: Margins, ctx: Ctx) -> bool:
    reason = _break_reason(item, ln, m, ctx)
    if reason is not None and item.last is not None:
        t = item.last.text.rstrip()
        if t and (t[-1].isalpha() or t[-1] in ",-"):
            ctx.stats[f"break_midsentence:{reason}"] += 1  # для разбора правил
    return reason is None


def _break_reason(item: Item, ln: Line, m: Margins, ctx: Ctx) -> str | None:
    """Почему строка не продолжает открытый абзац (None — продолжает)."""
    prev = item.last
    if prev is None:
        return "start"
    size = ln.size
    em = max(size, 6.0)
    if _same_line(prev, ln) and not item.subtitle:
        return None  # часть той же строки (P6)
    if item.subtitle:
        # заголовок в несколько строк: тот же кегль, вплотную, на той же странице
        ok = (
            _is_subtitle(ln, ctx)
            and abs(size - prev.size) < 0.5
            and prev.page == ln.page
            and 0 <= ln.bbox[1] - prev.bbox[3] < 0.9 * em
        )
        return None if ok else "after_subtitle"
    if _BULLET.match(ln.text) and ln.bbox[0] <= m.left + 3 * em:
        return "bullet"
    if abs(size - prev.size) > 1.2:
        return "size"  # сменился кегль: цитата, подпись, сноска
    if abs(size - prev.size) >= 0.3 and _font_change(prev, ln):
        return "font"  # другая гарнитура и кегль: врезка, пояснение мелким шрифтом
    if _is_subtitle(ln, ctx):
        return "subtitle"
    same_page = prev.page == ln.page
    pm = ctx.margin_for(prev) or m
    if same_page:
        gap = ln.bbox[1] - prev.bbox[3]
        if gap > 0.9 * em:
            return "gap"  # пустая строка между абзацами
        if ln.bbox[1] < prev.bbox[1] - 2:
            # строка выше предыдущей: новая колонка — продолжаем, если абзац не кончился
            if prev.text.rstrip().endswith(_END_PUNCT) and _short(prev, pm, em):
                return "column_end"
            return None if not _indented(ln, m, em) else "column_indent"
    if _short(prev, pm, em):
        if same_page or prev.text.rstrip().endswith(_END_PUNCT):
            return "short"  # абзац кончился короткой строкой (внизу прошлой страницы тоже)
    px0 = item.line_x0 if item.line_x0 is not None else prev.bbox[0]
    if item.bullet_x is not None:
        # внутри пункта сдвиг вправо от прошлой строки (кроме второй строки пункта с висячим
        # отступом) — красная строка следующего абзаца
        if len(item.sources) > 1 and ln.bbox[0] > px0 + 0.6 * em:
            return "indent"
        # продолжение пункта списка: висячий отступ (правее маркера) или от левого поля
        if ln.bbox[0] > item.bullet_x + 0.3 * em or abs(ln.bbox[0] - m.left) < 0.6 * em:
            return None
        return None if not same_page else "bullet_shape"
    if _indented(ln, m, em) and ln.bbox[0] > px0 + 0.6 * em:
        return "indent"  # красная строка (сдвиг и от поля, и от прошлой строки)
    return None


def _line_family(ln: Line) -> str | None:
    """Гарнитура строки, если ею набрано ≥ 80% знаков (моноширинный — None)."""
    c: Counter[str] = Counter()
    for sp in ln.spans:
        if sp.text.strip():
            if sp.mono:
                return None
            c[_family(sp.font)] += len(sp.text.strip())
    if not c:
        return None
    fam, n = c.most_common(1)[0]
    return fam if n >= 0.8 * sum(c.values()) else None


def _font_change(prev: Line, ln: Line) -> bool:
    a, b = _line_family(prev), _line_family(ln)
    return a is not None and b is not None and a != b


def _indented(ln: Line, m: Margins, em: float) -> bool:
    return ln.bbox[0] - m.left > 0.6 * em


def _short(prev: Line, m: Margins, em: float) -> bool:
    return prev.bbox[2] < m.right - 2.5 * em


def _is_subtitle(ln: Line, ctx: Ctx) -> bool:
    """Одиночный выделенный заголовок, не попавший в закладки."""
    t = ln.text.strip()
    if not t or len(t) > 120 or t.endswith((",", ";")):
        return False
    if ln.size >= ctx.body_size * 1.15 and len(t) > 1:
        return True
    return False


# --- код --------------------------------------------------------------------------------


def _is_code(ln: Line) -> bool:
    chars = sum(len(s.text.strip()) for s in ln.spans)
    mono = sum(len(s.text.strip()) for s in ln.spans if s.mono)
    return chars > 0 and mono / chars >= 0.8


def _code_inlines(ln: Line) -> list[Inline]:
    t = ln.text.rstrip().replace("\t", "    ")
    lead = len(t) - len(t.lstrip(" "))
    return [Styled("code", [Text("\u00a0" * lead + t.lstrip(" "))])]


# --- сноски -----------------------------------------------------------------------------


def _footnotes(lines: list[Line], ctx: Ctx) -> list[Line]:
    """Строки сносок внизу страницы: снизу вверх, пока кегль меньше основного."""
    if not lines:
        return []
    by_y = sorted(lines, key=lambda x: x.bbox[1])
    zone: list[Line] = []
    for ln in reversed(by_y):
        if ln.size < ctx.body_size - 0.3:
            zone.append(ln)
        else:
            break
    zone.reverse()
    if not zone or len(zone) == len(by_y):
        return []  # вся страница мелким кеглем — список литературы, а не сноски
    zone = _labels_first(zone)
    if not _starts_note(zone[0]):
        return []
    return zone


def _label_line(ln: Line) -> str | None:
    """Метка сноски отдельной строкой: «2» левее текста сноски (Успенский: x=42 против 58)."""
    t = ln.text.strip()
    m = _NOTE_LABEL.match(t)
    return m.group(1) if m and ln.bbox[2] - ln.bbox[0] < 3 * max(ln.size, 6.0) else None


def _label_partner(lab: Line, zone: list[Line]) -> Line | None:
    """Строка справа от метки на той же высоте — первая строка текста сноски."""
    h = max(lab.bbox[3] - lab.bbox[1], 4.0)
    cands = [
        x
        for x in zone
        if x is not lab
        and x.bbox[0] > lab.bbox[2] - 0.5
        and x.bbox[0] - lab.bbox[2] < 4 * max(x.size, 6.0)
        and abs(x.bbox[1] - lab.bbox[1]) < 1.5 * h
        and not _label_line(x)
    ]
    return min(cands, key=lambda x: abs(x.bbox[1] - lab.bbox[1])) if cands else None


def _labels_first(zone: list[Line]) -> list[Line]:
    """Метка отдельной строкой встаёт прямо перед строкой справа от неё (по высоте метка
    бывает и чуть ниже начала текста)."""
    pairs = {}
    for ln in zone:
        if _label_line(ln):
            partner = _label_partner(ln, zone)
            if partner is not None:
                pairs[partner.id] = ln
    if not pairs:
        return zone
    labels = {lab.id for lab in pairs.values()}
    out: list[Line] = []
    for ln in zone:
        if ln.id in labels:
            continue
        if ln.id in pairs:
            out.append(pairs[ln.id])
        out.append(ln)
    return out


def _starts_note(ln: Line) -> str | None:
    first = next((s for s in ln.spans if s.text.strip()), None)
    if first is None:
        return None
    if _label_line(ln):
        return ln.text.strip()  # метка отдельной строкой; её пара идёт следом (_labels_first)
    if (first.flags & 1 or first.size < 0.8 * ln.size) and _NOTE_LABEL.match(first.text):
        return first.text.strip()
    m = _NOTE_START.match(ln.text)
    return m.group(1) if m else None


def _attach_notes(pno: int, zone: list[Line], ctx: Ctx) -> tuple[dict[str, str], set[str]]:
    """Разобрать зону сносок на сноски. Вернуть метку -> id для маркеров этой страницы и id
    строк, ставших сносками (только они уходят из основного текста)."""
    labels: dict[str, str] = {}
    if not zone:
        return labels, set()
    # в тексте страницы должны быть надстрочные маркеры с теми же метками
    body_marks = set()
    zone_ids = {ln.id for ln in zone}
    for ln in ctx.by_page[pno]:
        if ln.id in zone_ids:
            continue
        for s in ln.spans:
            if (s.flags & 1 or s.size < 0.8 * ln.size) and _NOTE_LABEL.match(s.text):
                body_marks.add(s.text.strip())
        m = re.search(r"[^\s*∗]([*∗]{1,3})\s*$", ln.text)
        if m:  # «Заголовок*» — звёздочка обычным кеглем в конце строки
            body_marks.add(m.group(1))
    groups: list[tuple[str, list[Line]]] = []
    for ln in zone:
        label = _starts_note(ln)
        after_label = bool(groups) and len(groups[-1][1]) == 1 and _label_line(groups[-1][1][0])
        if after_label:
            label = None  # строка справа от метки — текст сноски, даже если начат числом
        if label is not None and label in body_marks and all(g[0] != label for g in groups):
            groups.append((label, [ln]))
        elif groups:
            groups[-1][1].append(ln)
        else:
            return {}, set()  # начало зоны без метки: не сноски (или продолжение — пока не берём)
    for label, lines in groups:
        nid = f"n{pno + 1}_{_safe(label)}"
        item = Item("para")
        for ln in lines:
            _append_line(item, ln, pno, {}, ctx)
        inl = item.inlines
        _strip_label(inl, label)
        note = Note(nid, label, [Para(_sanitize_inlines(inl), item.sources)])
        ctx.notes.append(note)
        labels[label] = nid
        ctx.stats["notes"] += 1
    return labels, {ln.id for _, lines in groups for ln in lines}


def _strip_label(inl: list[Inline], label: str) -> None:
    """Убрать метку из начала текста сноски (она уйдёт в <title> сноски)."""
    head = inl[0] if inl else None
    if isinstance(head, Styled) and head.style == "sup":
        t = _first_text(head.children)
        if t is not None and t.text.strip() == label:
            inl.pop(0)
            first = _first_text(inl)
            if first is not None:
                first.text = first.text.lstrip()
            return
    first = _first_text(inl)
    if first is not None:
        lab = re.escape(label)
        first.text = re.sub(rf"^\s*(\[{lab}\]|{lab})[\s.)]*", "", first.text, count=1)


_BLOCK_END = re.compile(
    r"^(литература|библиография|список литературы|references|bibliography|works cited)\.?$",
    re.I,
)
# «Notes to Volume I.», «Примечания к главе 3», «FOOTNOTES:» — тоже заголовок блока (23g)
NOTES_TITLE = re.compile(
    r"^(примечания|комментарии|сноски|notes|endnotes|end notes|footnotes)"
    r"(\s+(to|on|к)\s+\S.{0,60})?[.:]?$",
    re.I,
)
# метка Gutenberg «[12]»: в начале примечания и обычным кеглем в тексте (23g)
_BRACKET_START = re.compile(r"^\s*\[(\d{1,4})\]")
_BRACKET_REF = re.compile(r"\[(\d{1,4})\]")


def _plain(inl: list[Inline]) -> str:
    out = []
    for x in inl:
        if isinstance(x, Text):
            out.append(x.text)
        elif isinstance(x, Styled):
            out.append(_plain(x.children))
        elif isinstance(x, NoteRef):
            out.append(x.label)
    return "".join(out)


def _lead_label(inl: list[Inline]) -> str | None:
    """Метка в начале абзаца примечаний: надстрочная «1» или «1.», «1)», «*»."""
    head = inl[0] if inl else None
    if isinstance(head, Styled) and head.style == "sup":
        t = _plain(head.children).strip()
        if _NOTE_LABEL.match(t):
            return t
    text = _plain(inl)
    m = _NOTE_START.match(text) or _BRACKET_START.match(text)
    return m.group(1) if m else None


def _label_key(t: str) -> str:
    """Надстрочная метка «1)», «(1)», «[1]» — та же метка «1» (23g: Einstein, Gutenberg)."""
    return t.strip().strip("()[]").strip()


def _split_bracket_notes(paras: list[Item], nxt: int, ctx: Ctx) -> list[Item]:
    """Абзацы блока примечаний «[N] …»: несколько примечаний, слитых в один абзац
    («[1] … [2] … [5] …» — строки PDF без отступа), разрезать перед строкой, которая
    начинается со следующей по порядку метки. Куски собираются из своих строк заново."""
    out: list[Item] = []
    for para_ in paras:
        lines = [ctx.line(lid) for lid in para_.sources]
        if para_.kind != "para" or para_.subtitle or None in lines:
            out.append(para_)
            continue
        groups: list[list[Line]] = []
        for ln in lines:
            m = _BRACKET_START.match(ln.text)  # type: ignore[union-attr]
            if m and int(m.group(1)) == nxt:
                nxt += 1
                groups.append([ln])  # type: ignore[list-item]
            elif groups:
                groups[-1].append(ln)  # type: ignore[arg-type]
            else:
                groups.append([ln])  # type: ignore[list-item]
        if len(groups) == 1:
            out.append(para_)
            continue
        for g in groups:
            piece = Item("para")
            for ln in g:
                _append_line(piece, ln, ln.page, {}, ctx)
            out.append(piece)
    return out


def _demote(h: Item, after: list[Item], ctx: Ctx) -> Item | None:
    """Заголовок по оформлению посреди блока примечаний «[N]» (строка прописными в тексте
    примечания: надпись, слово-рубрика), если через 1–3 абзаца без заголовков идёт
    примечание «[N] …», — снова абзац из своих строк."""
    lines = [ctx.line(lid) for lid in h.sources]
    if not lines or None in lines:
        return None
    for it in after:
        if it.kind != "para" or it.subtitle:
            return None
        if _BRACKET_START.match(_plain(it.inlines)):
            break
    else:
        return None
    out = Item("para")
    for ln in lines:
        _append_line(out, ln, ln.page, {}, ctx)  # type: ignore[union-attr]
    ctx.stats["endnote_headings_demoted"] += 1
    return out


def _rejoin(a: Item, b: Item, ctx: Ctx) -> Item:
    """Абзац из строк двух абзацев подряд — заново, со склейкой переносов."""
    lines = [ctx.line(lid) for lid in a.sources + b.sources]
    if None in lines:
        return a
    out = Item("para")
    for ln in lines:
        _append_line(out, ln, ln.page, {}, ctx)  # type: ignore[union-attr]
    return out


def _endnotes(items: list[Item], ctx: Ctx) -> list[Item]:
    """Концевые примечания: блок «Примечания» в конце главы/статьи. Абзацы с метками после
    заголовка блока — сноски; надстрочные метки в тексте от прошлого блока — ссылки на них."""
    out: list[Item] = []
    scope_start = 0  # с какого элемента out искать маркеры
    i = 0
    n_block = 0
    last = 0  # последняя метка прошлого блока: нумерация бывает сквозной по книге (Einstein)
    while i < len(items):
        it = items[i]
        title = _plain(it.inlines).strip() if it.kind == "para" else ""
        if it.kind == "heading":
            title = " ".join(_plain(p.inlines) for p in it.title).strip()
        if not NOTES_TITLE.match(title):
            out.append(it)
            i += 1
            continue
        # абзацы блока: метки идут по порядку (1, 2, 3… — «*» в начале), абзац без метки
        # (или с меткой не по порядку — нумерованный список внутри сноски) продолжает сноску,
        # если набран тем же кеглем; заголовок «ЛИТЕРАТУРА» или смена кегля — конец блока
        j = i + 1
        first = items[j] if j < len(items) and items[j].kind == "para" else None
        first_label = _lead_label(first.inlines) if first is not None else None
        start = int(first_label) if first_label and first_label.isdigit() else 1
        if start != 1 and start <= last:  # сквозная нумерация растёт; пропуск — не беда
            start = 1
        bracket = first is not None and bool(_BRACKET_START.match(_plain(first.inlines)))
        if bracket:
            k = j
            while k < len(items):
                if items[k].kind == "heading":
                    demoted = _demote(items[k], items[k + 1 : k + 4], ctx)
                    if demoted is not None:  # «GRANNO.» внутри примечания — не заголовок
                        items = items[:k] + [demoted] + items[k + 1 :]
                if items[k].kind != "para" or items[k].subtitle:
                    break
                k += 1
            items = items[:j] + _split_bracket_notes(items[j:k], start, ctx) + items[k:]
        notes: list[tuple[str, list[Item]]] = []
        expect = start
        note_size: float | None = None
        while j < len(items) and items[j].kind == "para" and not items[j].subtitle:
            para_ = items[j]
            text = _plain(para_.inlines).strip()
            caps = text.isupper() and len(text) < 60 and sum(c.isalpha() for c in text) >= 3
            caps = caps and not bracket  # у «[N]» блок кончается заголовком или сбоем порядка
            if _BLOCK_END.match(text) or caps:  # «V. 703.» — не заголовок (mythology)
                break
            size = ctx.line_size(para_.sources[0]) if para_.sources else None
            label = _lead_label(para_.inlines)
            body = re.sub(rf"^\s*{re.escape(label)}[\s.)]*", "", text) if label else text
            fresh = (
                label is not None
                and body
                and (
                    (label.isdigit() and int(label) == expect)
                    or (not label.isdigit() and not notes)
                )
            )
            if fresh:
                notes.append((label, [para_]))  # type: ignore[arg-type]
                if label.isdigit():  # type: ignore[union-attr]
                    expect += 1
                note_size = size
            elif (
                notes and size is not None and note_size is not None and abs(size - note_size) < 0.3
            ):
                if bracket:  # «[N]» без отступа: строка-продолжение — та же фраза (N4)
                    notes[-1][1][-1] = _rejoin(notes[-1][1][-1], para_, ctx)
                else:
                    notes[-1][1].append(para_)
            else:
                break
            j += 1
        if not notes:
            grouped = _grouped_endnotes(items, i + 1, ctx)
            if grouped is None:
                out.append(it)
                i += 1
                continue
            groups, kept, j = grouped
            n_block += 1
            gids = []
            for g, notes_ in enumerate(groups):
                gids.append(_make_notes(notes_, f"e{n_block}g{g + 1}", ctx))
            ctx.stats["endnote_refs"] += _link_grouped(out[scope_start:], gids)
            out.append(it)  # заголовок «NOTES» и вступление остаются разделом
            out += kept
            scope_start = len(out)
            i = j
            continue
        n_block += 1
        ids: dict[str, str] = {}
        for label, paras in notes:
            nid = f"e{n_block}_{_safe(label)}"
            if label in ids:
                nid += f"_{len(ctx.notes)}"
            ids.setdefault(label, nid)
            _strip_label(paras[0].inlines, label)
            content = [Para(_sanitize_inlines(p.inlines), p.sources) for p in paras]
            ctx.notes.append(Note(nid, label, content))
            ctx.stats["endnotes"] += 1
        last = expect - 1
        linked = _link_refs(out[scope_start:], ids, ctx, bracket=bracket)
        ctx.stats["endnote_refs"] += linked
        if it.kind == "para":
            for sid in it.sources:
                ctx.dropped[sid] = "заголовок блока примечаний"
        else:
            out.append(it)
        scope_start = len(out)
        i = j
    return out


def _make_notes(notes: list[tuple[str, list[Item]]], prefix: str, ctx: Ctx) -> dict[str, str]:
    ids: dict[str, str] = {}
    for label, paras in notes:
        nid = f"{prefix}_{_safe(label)}"
        if label in ids:
            nid += f"_{len(ctx.notes)}"
        ids.setdefault(label, nid)
        _strip_label(paras[0].inlines, label)
        content = [Para(_sanitize_inlines(p.inlines), p.sources) for p in paras]
        ctx.notes.append(Note(nid, label, content))
        ctx.stats["endnotes"] += 1
    return ids


def _grouped_endnotes(
    items: list[Item], j: int, ctx: Ctx
) -> tuple[list[list[tuple[str, list[Item]]]], list[Item], int] | None:
    """Раздел NOTES в конце книги, примечания сгруппированы по главам (Lessig, 23g):
    короткая строка-рубрика («PREFACE», «CHAPTER ONE: CREATORS»), за ней «1. …», «2. …» —
    в каждой группе нумерация с 1. Перед первой группой — до трёх абзацев вступления.
    Короткий абзац без метки, за которым нумерация продолжается (колонтитул, попавший в
    поток), остаётся в разделе, а не в примечании. Нужно не меньше двух групп."""
    kept: list[Item] = []

    def label_of(it: Item) -> str | None:
        if it.kind != "para" or it.subtitle:
            return None
        lab = _lead_label(it.inlines)
        return lab if lab and lab.isdigit() else None

    def short(it: Item) -> bool:
        return it.kind == "para" and not it.subtitle and len(_plain(it.inlines).strip()) < 70

    n = len(items)
    k = j
    while k < n and k - j < 3 and items[k].kind == "para" and label_of(items[k]) is None:
        if k + 1 < n and short(items[k]) and label_of(items[k + 1]) == "1":
            break
        kept.append(items[k])
        k += 1
    groups: list[list[tuple[str, list[Item]]]] = []
    expect = 1
    note_size: float | None = None
    seen = Counter(_plain(it.inlines).strip() for it in items[j:] if short(it))
    while k < n and items[k].kind == "para" and not items[k].subtitle:
        it = items[k]
        lab = label_of(it)
        nxt = label_of(items[k + 1]) if k + 1 < n else None
        size = ctx.line_size(it.sources[0]) if it.sources else None
        if lab is None and short(it) and seen[_plain(it.inlines).strip()] >= 3:
            kept.append(it)  # колонтитул в потоке
        elif lab is None and short(it) and nxt == "1":
            groups.append([])  # рубрика группы — в книге её место займёт ссылка
            for sid in it.sources:
                ctx.dropped[sid] = "заголовок блока примечаний"
            expect = 1
        elif lab is not None and groups and int(lab) == expect:
            groups[-1].append((lab, [it]))
            expect += 1
            note_size = size
        elif (
            lab is None
            and groups
            and groups[-1]
            and short(it)
            and (
                nxt == str(expect)
                or (
                    nxt is None
                    and k + 2 < n
                    and short(items[k + 1])
                    and label_of(items[k + 2]) == "1"
                )
            )
        ):
            kept.append(it)
        elif (
            lab is None
            and groups
            and groups[-1]
            and size is not None
            and note_size is not None
            and abs(size - note_size) < 0.3
        ):
            groups[-1][-1][1].append(it)
        else:
            break
        k += 1
    groups = [g for g in groups if g]
    if len(groups) < 2:
        return None
    return groups, kept, k


def _link_grouped(items: list[Item], groups: list[dict[str, str]]) -> int:
    """Ссылки на сгруппированные примечания: надстрочные цифры в тексте по порядку —
    «1», «2», … первой группы, потом снова «1» — следующей. Цифра не по порядку
    (степень, номер) не трогается; «1» раньше конца группы — переход к следующей."""
    gi, expect, n = 0, 1, 0

    def walk(xs: list[Inline]) -> list[Inline]:
        nonlocal gi, expect, n
        res: list[Inline] = []
        for x in xs:
            if isinstance(x, Styled) and x.style == "sup" and gi < len(groups):
                t = _label_key(_plain(x.children))
                if t == "1" and expect > 1 and gi + 1 < len(groups):
                    gi, expect = gi + 1, 1
                if t == str(expect) and t in groups[gi]:
                    res.append(NoteRef(groups[gi][t], t))
                    n += 1
                    expect += 1
                    if str(expect) not in groups[gi]:
                        gi, expect = gi + 1, 1
                    continue
            if isinstance(x, Styled):
                x.children = walk(x.children)
            res.append(x)
        return res

    for it in items:
        if it.kind == "para":
            it.inlines = walk(it.inlines)
        elif it.kind == "heading":
            for p in it.title:
                p.inlines = walk(p.inlines)
    return n


def _link_refs(items: list[Item], ids: dict[str, str], ctx: Ctx, bracket: bool = False) -> int:
    """Надстрочные метки в абзацах -> NoteRef; каждая метка — один раз, по порядку.
    `bracket` — у блока метки «[N]»: ссылки в тексте — «[N]» обычным кеглем (Gutenberg)."""
    left = dict(ids)
    n = 0

    def brackets(x: Text) -> list[Inline]:
        nonlocal n
        res: list[Inline] = []
        pos = 0
        for m in _BRACKET_REF.finditer(x.text):
            if m.group(1) not in left:
                continue
            if m.start() > pos:
                res.append(Text(x.text[pos : m.start()]))
            res.append(NoteRef(left.pop(m.group(1)), m.group(1)))
            n += 1
            pos = m.end()
        if not res:
            return [x]
        if pos < len(x.text):
            res.append(Text(x.text[pos:]))
        return res

    def walk(xs: list[Inline]) -> list[Inline]:
        nonlocal n
        res: list[Inline] = []
        for x in xs:
            if isinstance(x, Styled) and x.style == "sup":
                t = _label_key(_plain(x.children))
                if t in left:
                    res.append(NoteRef(left.pop(t), t))
                    n += 1
                    continue
            if isinstance(x, Styled):
                x.children = walk(x.children)
            elif isinstance(x, Text) and x.text.rstrip().endswith(("*", "∗")):
                m = re.search(r"([*∗]{1,3})(\s*)$", x.text)
                if m and m.group(1) in left:
                    res += [Text(x.text[: m.start()]), NoteRef(left.pop(m.group(1)), m.group(1))]
                    if m.group(2):
                        res.append(Text(m.group(2)))
                    n += 1
                    continue
            if bracket and isinstance(x, Text) and "[" in x.text:
                res += brackets(x)
                continue
            res.append(x)
        return res

    for it in items:
        if it.kind == "para":
            it.inlines = walk(it.inlines)
        elif it.kind == "heading":
            for p in it.title:
                p.inlines = walk(p.inlines)
    return n


def _safe(label: str) -> str:
    return "".join(c if c.isalnum() else f"x{ord(c):x}" for c in label)


# --- рисунки ----------------------------------------------------------------------------


def _render(pno: int, rect: pymupdf.Rect, ctx: Ctx, dpi: int = 150) -> str:
    pg = ctx.pdf[pno]
    pix = pg.get_pixmap(clip=rect, dpi=dpi, colorspace=pymupdf.csGRAY)
    bid = f"img{len(ctx.binaries) + 1}.png"
    ctx.binaries.append(Binary(bid, "image/png", pix.tobytes("png")))
    return bid


def _page_image(pno: int, ctx: Ctx) -> tuple[float, Item]:
    bid = _render(pno, ctx.pdf[pno].rect, ctx)
    ctx.stats["page_images"] += 1
    return (0.0, Item("image", [], image=Image(bid, sources=[f"img:p{pno}"])))


def _beside(it: Item, ln: Line, flow: list[Line]) -> bool:
    """Рисунок или таблица встаёт перед строкой своей колонки: в две колонки таблица правой
    колонки иначе разрежет абзац левой (синтетика syn-en-twocol). Если ниже рисунка нет ни
    одной строки его колонки — как раньше, по высоте."""
    if it.x_span is None:
        return True
    x0, x1 = it.x_span

    def over(x: Line) -> bool:
        return min(x1, x.bbox[2]) - max(x0, x.bbox[0]) > 0

    return over(ln) or not any(over(x) and x.bbox[1] >= ln.bbox[1] for x in flow)


def _region_lines(r: tuple, lines: list[Line]) -> list[Line]:
    """Строки, центр которых — в области `r` модели разметки."""
    out = []
    for ln in lines:
        cx, cy = (ln.bbox[0] + ln.bbox[2]) / 2, (ln.bbox[1] + ln.bbox[3]) / 2
        if r[0] - 2 <= cx <= r[2] + 2 and r[1] - 2 <= cy <= r[3] + 2:
            out.append(ln)
    return out


def _count_layout_as_text(pno: int, lines: list[Line], flow: list[Line], ctx: Ctx) -> None:
    """Счётчик для замеров (этап 23e): области «таблица» и «рисунок» модели разметки, чьи
    строки (больше половины) остались абзацами — рисунок или таблица стали строками текста."""
    page = ctx.doc.pages[pno]
    if page.scanned:
        return
    left = {ln.id for ln in flow}
    for r in page.layout:
        if r[4] not in ("table", "picture"):
            continue
        got = _region_lines(r, lines)
        if len(got) < 3:
            continue
        ctx.stats[f"layout_{r[4]}s"] += 1
        if sum(ln.id in left for ln in got) > len(got) / 2:
            ctx.stats[f"layout_{r[4]}s_as_text"] += 1


def _share(a: pymupdf.Rect, b: pymupdf.Rect) -> float:
    """Доля меньшего из прямоугольников, накрытая пересечением."""
    small = min(a.get_area(), b.get_area())
    return (a & b).get_area() / small if small > 0 else 0.0


def _prose(inside: list[Line], headings: dict[str, Item]) -> bool:
    """В области — текст книги, а не подписи: заголовок, строка длиннее 60 знаков или три
    строки длиннее 40. Подписи рисунков и ячейки таблиц короче (Брайант, рис. 1.13: 27 знаков)."""
    lens = [len(ln.text.strip()) for ln in inside]
    return (
        any(ln.id in headings for ln in inside)
        or any(n > 60 for n in lens)
        or sum(n > 40 for n in lens) >= 3
    )


# столько длинных строк поверх картинки — это текст на фоне, а не подписи рисунка
TEXT_OVER_IMAGE = 8


def _figures(
    pno: int, lines: list[Line], ctx: Ctx, headings: dict[str, Item]
) -> tuple[list[tuple[float, Item]], set[str]]:
    """Растровые картинки и векторные рисунки страницы. Подписи внутри рисунка (короткие
    строки не основным шрифтом) уходят в картинку — их id становятся её источниками."""
    page = ctx.doc.pages[pno]
    if page.scanned:
        return [], set()
    out: list[tuple[float, Item]] = []
    taken: set[str] = set()
    area = page.width * page.height
    fam = _family(ctx.doc.stats.get("body_font", ""))

    def inside_of(r: pymupdf.Rect) -> list[Line]:
        return [ln for ln in lines if pymupdf.Rect(ln.bbox) in r + (-2, -2, 2, 2)]

    def background(inside: list[Line], raster: bool = False) -> bool:
        """Поверх картинки — заголовок или основной текст: это фон/рамка, а не рисунок.
        Поверх растровой картинки много длинных строк — тоже текст, каким бы кеглем он ни был:
        скан статьи со скрытым текстовым слоем, набранный мельче книги (сборник: 15 страниц
        ушли в «рисунок»). Векторным схемам это не грозит — у них подписи бывают длинными."""
        long = [ln for ln in inside if len(ln.text.strip()) > 25]
        return (
            any(ln.id in headings for ln in inside)
            or any(
                _family(ln.spans[0].font) == fam and abs(ln.size - ctx.body_size) < 0.6
                for ln in long
            )
            or (raster and len(long) >= TEXT_OVER_IMAGE)
        )

    rects: list[pymupdf.Rect] = []
    for r in (pymupdf.Rect(x) for x in page.images):
        if r.get_area() <= 0.01 * area:
            continue
        if page.ocr and r.get_area() > 0.5 * area:
            if pno == 0:  # обложка-скан: картинкой, распознанный текст — её источники
                rects.append(r)
                ctx.stats["ocr_cover"] += 1
            continue  # скан страницы текста: текст распознан, сама картинка — фон
        if background(inside_of(r), raster=True):
            ctx.stats["background_images"] += 1
            continue
        rects.append(r)
    # области «рисунок» модели разметки — довод за рисунок, даже если подписи набраны шрифтом и
    # кеглем текста (Брайант, рис. 1.13) или оси графика — основным шрифтом (Гринстед, рис. 7.7)
    # разметку распознанной страницы считали по старому слою (чужой OCR) — строкам своего
    # распознавания она не соответствует
    pics = [] if page.ocr else [pymupdf.Rect(x[:4]) for x in page.layout if x[4] == "picture"]
    sure: list[pymupdf.Rect] = []  # рисунки с доводом разметки: проверка фона им не нужна
    for r in (pymupdf.Rect(f) for f in page.figures):
        pic = next((p for p in pics if _share(r, p) > 0.5), None)
        if pic is not None and not _prose(inside_of(r | pic), headings):
            rects.append(r | pic)
            sure.append(r | pic)
            continue
        inside = inside_of(r)
        if background(inside):
            continue
        if inside:
            avg = statistics.mean(len(ln.text.strip()) for ln in inside)
            foreign = sum(len(ln.text) for ln in inside if _family(ln.spans[0].font) != fam)
            total = sum(len(ln.text) for ln in inside) or 1
            if avg > 30 or foreign / total < 0.5 or any(_is_code(ln) for ln in inside):
                continue  # врезка, таблица или код в рамке — остаётся текстом
        rects.append(r)
    # рисунок без скопления путей (мало линий, таблица-рисунок): только разметка и короткие
    # строки внутри, мельче основного текста, — подписи, а не текст (титул крупным кеглем
    # разметка тоже зовёт рисунком)
    for p in pics:
        if any(p.intersects(r) for r in rects):
            continue
        inside = inside_of(p)
        if (
            len(inside) >= 2
            and not _prose(inside, headings)
            and statistics.median(ln.size for ln in inside) < ctx.body_size - 0.3
        ):
            rects.append(p)
            sure.append(p)
            ctx.stats["layout_figures"] += 1
    # слить пересекающиеся
    merged: list[pymupdf.Rect] = []
    for r in sorted(rects, key=lambda x: x.y0):
        for m in merged:
            if m.intersects(r):
                m |= r
                break
        else:
            merged.append(pymupdf.Rect(r))
    pad = 0.8 * ctx.body_size
    for r in merged:
        if any(r.contains(x) for x in sure):
            if _prose(inside_of(r), headings):
                continue  # слияние накрыло текст — не рисунок
        elif background(inside_of(r)) and not (page.ocr and pno == 0):
            continue  # слияние накрыло текст — не рисунок
        # подписи осей и точек («y», «O», «x₀») торчат за рамку путей — забрать их
        for ln in lines:
            b = pymupdf.Rect(ln.bbox)
            if ln.id in taken or len(ln.text.strip()) > 8:
                continue
            if b.intersects(r + (-pad, -pad, pad, pad)):
                r.include_rect(b)
        inside = [ln.id for ln in inside_of(r) if ln.id not in taken]
        taken.update(inside)
        bid = _render(pno, r, ctx)
        ctx.stats["figures"] += 1
        img = Image(bid, sources=inside or [f"img:p{pno}:{round(r.y0)}"])
        out.append((r.y0, Item("image", inside, image=img, x_span=(r.x0, r.x1))))
    return out, taken


# --- таблицы ----------------------------------------------------------------------------


def _bands(lines: list[Line]) -> list[list[Line]]:
    """Строки ячейки по высоте: одна полоса — одна строка текста (соседи по y сливаются)."""
    out: list[list[Line]] = []
    for ln in sorted(lines, key=lambda x: (x.bbox[1], x.bbox[0])):
        if out and ln.bbox[1] < out[-1][-1].bbox[3] - 0.4 * (ln.bbox[3] - ln.bbox[1]):
            out[-1].append(ln)
        else:
            out.append([ln])
    return out


def _band_text(b: list[Line]) -> str:
    return " ".join(ln.text.strip() for ln in sorted(b, key=lambda x: x.bbox[0])).strip()


def _continues_cell(prev: str, nxt: str) -> bool:
    """Следующая строка ячейки продолжает текст предыдущей: перенос слова или строчная буква."""
    return bool(prev and nxt) and (prev.endswith(("-", "­", NOT_SIGN)) or nxt[0].islower())


def _wrapped(bands: list[list[list[Line]]]) -> bool:
    """Строки внутри ячеек — переносы текста (ряд таблицы с линейками, где ячейка в несколько
    строк), а не несколько рядов booktabs: хотя бы половина переходов между строками ячеек —
    продолжение («Аппаратное / прерывание», «несколь- / ких»). У рядов booktabs строки ячейки —
    отдельные значения: числа, имена с заглавной."""
    moves = cont = 0
    for b in bands:
        texts = [_band_text(x) for x in b]
        for prev, nxt in zip(texts, texts[1:], strict=False):
            moves += 1
            cont += _continues_cell(prev, nxt)
    return moves > 0 and cont >= moves / 2


def _split_row(cr: list[list[Line]]) -> list[list[list[Line]]]:
    """Ряд без внутренних линеек: если у большинства ячеек одинаково K строк по высоте (K > 1),
    это K рядов — строки раскладываются по полосам опорной ячейки (по наибольшему перекрытию)."""
    bands = [_bands(c) for c in cr]
    counts = Counter(len(b) for b in bands if b)
    if not counts:
        return [cr]
    k, n = counts.most_common(1)[0]
    if k < 2 or n < 2 or n < 0.6 * sum(counts.values()):
        return [cr]
    if _wrapped(bands):
        return [cr]  # строки ячеек — перенос текста одной ячейки, а не ряды
    ref = next(b for b in bands if len(b) == k)
    ys = [(min(ln.bbox[1] for ln in b), max(ln.bbox[3] for ln in b)) for b in ref]
    out: list[list[list[Line]]] = [[[] for _ in cr] for _ in range(k)]
    for ci, c in enumerate(cr):
        for ln in c:
            ov = [min(y1, ln.bbox[3]) - max(y0, ln.bbox[1]) for y0, y1 in ys]
            out[max(range(k), key=lambda j: ov[j])][ci].append(ln)
    return out


def _cell_inlines(lines: list[Line], pno: int, ctx: Ctx) -> list[Inline]:
    """Текст ячейки: строки по порядку, переносы слов — как в абзацах. Меток сносок не ищем."""
    it = Item("para")
    for ln in sorted(lines, key=lambda x: (round(x.bbox[1]), x.bbox[0])):
        _append_line(it, ln, pno, {}, ctx)
    return it.inlines


def _tables(
    pno: int, lines: list[Line], ctx: Ctx, headings: dict[str, Item]
) -> tuple[list[tuple[float, Item]], set[str]]:
    """Таблицы с линейками (найдены на этапе 3, PyMuPDF find_tables) — таблицей FB2. Ряд без
    внутренних линеек, где у ячеек по нескольку строк, делится на ряды (таблицы booktabs).
    Не сошлось (строка вне ячеек, длинный текст — врезка в рамке) — оставляем как было."""
    out: list[tuple[float, Item]] = []
    taken: set[str] = set()
    done: list = []  # рамки разобранных таблиц с линейками
    for t in ctx.doc.pages[pno].tables:
        box = pymupdf.Rect(t["bbox"])
        # рамка строки выше букв: у краёв таблицы она выходит за линейку на 2–3 pt (Брайант)
        loose = box + (0, -3, 0, 3)
        inside = [
            ln
            for ln in lines
            if ln.id not in taken
            and loose.contains(pymupdf.Rect(ln.bbox).tl + (1, 1))
            and loose.contains(pymupdf.Rect(ln.bbox).br - (1, 1))
        ]
        if not inside or any(ln.id in headings for ln in inside):
            continue
        cells: list[list[list[Line]]] = []
        placed: set[str] = set()
        for row in t["rows"]:
            cr: list[list[Line]] = []
            for cb in row:
                if cb is None:
                    cr.append([])
                    continue
                r = pymupdf.Rect(cb)
                got = [
                    ln
                    for ln in inside
                    if ln.id not in placed
                    and r.contains((pymupdf.Rect(ln.bbox).tl + pymupdf.Rect(ln.bbox).br) / 2)
                ]
                placed.update(ln.id for ln in got)
                cr.append(got)
            cells.append(cr)
        if len(placed) != len(inside):
            ctx.stats["tables_skipped"] += 1
            continue
        filled = [c for row in cells for c in row if c]
        if not filled or statistics.mean(sum(len(ln.text) for ln in c) for c in filled) > 60:
            ctx.stats["tables_skipped"] += 1
            continue  # врезка в рамке, а не таблица
        rows: list[list[Cell]] = []
        for i, cr in enumerate(cells):
            for split in _split_row(cr):
                rows.append(
                    [
                        Cell(_cell_inlines(c, pno, ctx), header=i == 0, sources=[ln.id for ln in c])
                        for c in split
                    ]
                )
        src = [ln.id for ln in sorted(inside, key=lambda x: (x.bbox[1], x.bbox[0]))]
        taken.update(src)
        ctx.stats["tables"] += 1
        out.append((box.y0, Item("table", src, table=Table(rows, src), x_span=(box.x0, box.x1))))
        done.append(t["bbox"])
    page = ctx.doc.pages[pno]
    found = [pymupdf.Rect(t["bbox"]) for t in page.tables if t["bbox"] in done]
    for reg in page.layout:
        if reg[4] != "table" or page.scanned or page.ocr:
            continue
        box = pymupdf.Rect(reg[:4])
        if any(_share(box, f) > 0.5 for f in found):
            continue  # таблица с линейками на этом месте уже разобрана выше
        inside = [ln for ln in _region_lines(reg, lines) if ln.id not in taken]
        dump = [ln for ln in inside if _dump_line(ln)]
        if len(dump) >= 3 and len(dump) >= 0.7 * len(inside):
            inside = dump  # столбцы моноширинного дампа: подпись над ним остаётся текстом
            grid = None
        elif len(inside) < 3 or _prose(inside, headings):
            continue
        else:
            grid = _grid(inside)
        src = [ln.id for ln in sorted(inside, key=lambda x: (x.bbox[1], x.bbox[0]))]
        if grid is not None:
            rows = [
                [Cell(_cell_inlines(c, pno, ctx), sources=[ln.id for ln in c]) for c in row]
                for row in grid
            ]
            ctx.stats["tables_layout"] += 1
            out.append(
                (box.y0, Item("table", src, table=Table(rows, src), x_span=(box.x0, box.x1)))
            )
        else:  # сетка не сошлась: лучше картинка области, чем каша строк
            r = pymupdf.Rect(box)
            for ln in inside:
                r.include_rect(pymupdf.Rect(ln.bbox))
            bid = _render(pno, r + (-2, -2, 2, 2), ctx)
            ctx.stats["tables_as_image"] += 1
            img = Image(bid, sources=src)
            out.append((box.y0, Item("image", src, image=img, x_span=(r.x0, r.x1))))
        taken.update(src)
    return out, taken


def _dump_line(ln: Line) -> bool:
    """Строка моноширинного дампа, где смысл — в столбцах: много коротких значений через
    несколько пробелов (Брайант, листинг 1.2: символы файла над их кодами ASCII). Абзацем
    столбцы теряются, поэтому такой блок идёт картинкой."""
    toks = ln.text.split()
    return (
        ln.spans[0].mono
        and len(toks) >= 10
        and statistics.mean(len(t) for t in toks) <= 3
        and "   " in ln.text
    )


def _columns(lines: list[Line], gap: float) -> list[tuple[float, float]]:
    """Столбцы: горизонтальные промежутки, которые не пересекает ни одна строка."""
    cols: list[list[float]] = []
    for a, b in sorted((ln.bbox[0], ln.bbox[2]) for ln in lines):
        if cols and a < cols[-1][1] + gap:
            cols[-1][1] = max(cols[-1][1], b)
        else:
            cols.append([a, b])
    return [(a, b) for a, b in cols]


def _grid(lines: list[Line]) -> list[list[list[Line]]] | None:
    """Таблица без линеек из геометрии строк (область «таблица» модели разметки): ряды — полосы
    по высоте, столбцы — просветы, которые не пересекает ни одна строка (шапку, накрывшую
    просвет, не считаем). Строка ячейки, продолжающая текст строки над ней (строчная буква,
    перенос), — тот же ряд. Не сошлось — None (тогда область идёт картинкой)."""
    em = statistics.median(ln.size for ln in lines)
    bands = _bands(lines)
    cols = _columns(lines, 0.5 * em)
    if len(cols) < 2 and len(bands) > 2:
        cols = _columns([ln for b in bands[1:] for ln in b], 0.5 * em)  # шапка через столбцы
    if not 2 <= len(cols) <= 12:
        return None
    rows: list[list[list[Line]]] = []
    for b in bands:
        row: list[list[Line]] = [[] for _ in cols]
        for ln in b:
            cx = (ln.bbox[0] + ln.bbox[2]) / 2
            ci = min(
                range(len(cols)),
                key=lambda i: (
                    0
                    if cols[i][0] <= cx <= cols[i][1]
                    else min(abs(cx - cols[i][0]), abs(cx - cols[i][1]))
                ),
            )
            row[ci].append(ln)
        filled = [(i, c) for i, c in enumerate(row) if c]
        if rows and all(_continues_cell(_band_text(rows[-1][i]), _band_text(c)) for i, c in filled):
            for i, c in filled:
                rows[-1][i] += c
            continue
        rows.append(row)
    cells = [c for row in rows for c in row]
    full = [c for c in cells if c]
    if len(rows) < 2 or sum(sum(1 for c in row if c) >= 2 for row in rows) < 2:
        return None
    if len(full) < 0.5 * len(cells):
        return None
    if statistics.mean(sum(len(ln.text.strip()) for ln in c) for c in full) > 40:
        return None
    return rows


# --- формулы ----------------------------------------------------------------------------

_TEXT_WORD = re.compile(r"[^\W\d_]{3,}")


def _is_math(s: Span) -> bool:
    return s.math


def _math_share(ln: Line) -> float:
    total = math = 0
    for s in ln.spans:
        n = sum(1 for ch in s.text if not ch.isspace())
        total += n
        if _is_math(s):
            math += n
    return math / total if total else 0.0


def _has_ex(ln: Line) -> bool:
    return any(re.search(r"EX\d+$", s.font) and _is_math(s) and s.text.strip() for s in ln.spans)


def _text_words(ln: Line) -> int:
    """Сколько в строке слов обычного текста (не шрифтом формул) из 3+ букв."""
    return sum(len(_TEXT_WORD.findall(s.text)) for s in ln.spans if not _is_math(s))


def _formulas(
    pno: int, lines: list[Line], ctx: Ctx, headings: dict[str, Item]
) -> tuple[list[tuple[float, Item]], set[str]]:
    """Выключные формулы — картинкой из PDF: FB2 формул не знает, а текстом из PDF они
    рассыпаются (дроби и индексы — отдельными строками). Формула — строка в основном
    шрифтами формул без слов обычного текста; к ней прирастают соседние строки без слов
    (числитель, знаменатель, индексы, номер формулы). Строки становятся источниками картинки."""
    if ctx.doc.pages[pno].scanned:
        return [], set()

    def plain(ln: Line) -> bool:
        return ln.id not in headings and not _is_code(ln)

    def mathish(ln: Line) -> bool:  # прирастает к формуле: без слов
        return plain(ln) and _text_words(ln) == 0

    def seed(ln: Line) -> bool:  # сама формула; «that is», «или» сбоку — допустимы
        if not plain(ln):
            return False
        share, tw = _math_share(ln), _text_words(ln)
        return (tw == 0 and (share >= 0.15 or _has_ex(ln))) or (tw <= 2 and share >= 0.4)

    # области «formula» модели разметки — тоже формулы, даже набранные обычным курсивом
    regions = [pymupdf.Rect(r[:4]) for r in ctx.doc.pages[pno].layout if r[4] == "formula"]

    def in_region(ln: Line) -> bool:
        b = pymupdf.Rect(ln.bbox)
        c = (b.tl + b.br) / 2
        return any(r.contains(c) for r in regions) and plain(ln) and _text_words(ln) <= 3

    seeds = [ln for ln in lines if seed(ln) or in_region(ln)]
    if not seeds:
        return [], set()
    em = ctx.body_size
    clusters: list[tuple[pymupdf.Rect, list[Line]]] = []
    for ln in seeds:
        r = pymupdf.Rect(ln.bbox)
        for c in clusters:
            if c[0].y1 + 0.6 * em >= r.y0 and r.y1 + 0.6 * em >= c[0].y0:
                c[0].include_rect(r)
                c[1].append(ln)
                break
        else:
            clusters.append((r, [ln]))
    for r, members in clusters:
        # прирастить соседей без слов: сверху/снизу вплотную или на той же высоте
        grown = True
        while grown:
            grown = False
            for ln in lines:
                if ln in members or not mathish(ln):
                    continue
                b = pymupdf.Rect(ln.bbox)
                same_row = min(r.y1, b.y1) - max(r.y0, b.y0) > 0.3 * b.height
                near = b.y0 <= r.y1 + 0.35 * em and b.y1 >= r.y0 - 0.35 * em
                if same_row or (near and b.x0 < r.x1 and b.x1 > r.x0):
                    r.include_rect(b)
                    members.append(ln)
                    grown = True
    # разросшиеся скопления могли сойтись — слить
    merged: list[tuple[pymupdf.Rect, list[Line]]] = []
    for r, members in sorted(clusters, key=lambda c: c[0].y0):
        for m in merged:
            if m[0].intersects(r) or {x.id for x in m[1]} & {x.id for x in members}:
                m[0].include_rect(r)
                m[1].extend(x for x in members if x not in m[1])
                break
        else:
            merged.append((r, list(members)))
    out: list[tuple[float, Item]] = []
    taken: set[str] = set()
    for r, members in merged:
        # короткие подписи на той же высоте («whence», «that is», «, exactly as we supposed»)
        for ln in lines:
            b = pymupdf.Rect(ln.bbox)
            if ln in members or ln.id in taken:
                continue
            if plain(ln) and _text_words(ln) <= 3 and b.intersects(r):
                if min(r.y1, b.y1) - max(r.y0, b.y0) > 0.5 * b.height:
                    r.include_rect(b)
                    members.append(ln)
        ids = {ln.id for ln in members}
        # в прямоугольник попала строка текста — это не выключная формула, оставляем текстом
        if any(
            ln.id not in ids and pymupdf.Rect(ln.bbox).intersects(r) and _text_words(ln) > 0
            for ln in lines
        ):
            ctx.stats["formulas_kept_text"] += 1
            continue
        if ids & taken:  # слившееся с уже взятой формулой — её строки не повторяем
            members = [ln for ln in members if ln.id not in taken]
            ids = {ln.id for ln in members}
        inside = [
            ln
            for ln in lines
            if ln.id not in ids and ln.id not in taken and pymupdf.Rect(ln.bbox) in r
        ]
        members += inside
        order = sorted(members, key=lambda ln: (ln.bbox[1], ln.bbox[0]))
        src = [ln.id for ln in order]
        taken.update(src)
        clip = r + (-2, -2, 2, 2)
        bid = _render(pno, clip, ctx, dpi=200)
        ctx.stats["formulas"] += 1
        out.append((r.y0, Item("image", src, image=Image(bid, sources=src, formula=True))))
    return out, taken


def _family(font: str) -> str:
    f = re.sub(r"^[A-Z]{6}\+", "", font)
    f = re.split(r"[-,]", f)[0]
    return re.sub(r"(PS|MT|PSMT|Bold|Italic|Regular)+$", "", f).lower()


# --- заголовки --------------------------------------------------------------------------


def _norm(s: str) -> str:
    return " ".join(words(s))


def _headings(
    doc: Doc, by_page: dict[int, list[Line]], ctx: Ctx, revise: Callable | None = None
) -> dict[str, Item]:
    """Заголовки (`headings.find`): id строки -> Item заголовка (у всех строк одного
    заголовка — один Item); заголовки без строк — в `ctx.synthetic` по страницам."""
    found = find_headings(doc, by_page, ctx.body_size)
    if revise is not None:
        revise(doc, by_page, found, ctx.body_size)
    ctx.heading_source = found.source
    ctx.structure = {
        "source": found.source,
        "why": found.why,
        "expected": [(e.level, e.title) for e in found.expected if e.title.strip()],
        "revised": found.revised,
    }
    ctx.stats.update(found.stats)
    ctx.dropped.update(found.dropped)
    out: dict[str, Item] = {}
    for h in {id(h): h for h in found.by_line.values()}.values():
        lines = h.lines
        # «3» / «Глава 1» отдельной строкой над названием — отдельный абзац заголовка
        parts = [lines[:1], lines[1:]] if len(lines) > 1 and is_label(lines[0].text) else [lines]
        title = [Para(_sanitize_inlines(_join_title(p)), [ln.id for ln in p]) for p in parts]
        item = Item("heading", [ln.id for ln in lines], level=h.level, title=title)
        for ln in lines:
            out[ln.id] = item
    for page, hs in found.synthetic.items():
        for h in hs:
            if h.lines:  # найденный заголовок, которому место не по порядку потока PDF
                item = out[h.lines[0].id]
            else:
                item = Item("heading", [], level=h.level, title=[Para([Text(h.title)])])
            ctx.synthetic.setdefault(page, []).append((h.y, item))
    return out


def _title_text(it: Item) -> str:
    return " ".join(_plain(p.inlines) for p in it.title).strip()


def _join_title(lines: list[Line]) -> list[Inline]:
    """Текст заголовка; надстрочные метки («Субстрат⁵⁷») — `sup`, чтобы сноски и концевые
    примечания нашли в заголовке свою ссылку, а не потеряли её."""
    out: list[Inline] = []
    for ln in lines:
        if out:
            out.append(Text(" "))
        spans = [sp for sp in ln.spans if sp.text]
        for k, sp in enumerate(spans):
            t = sp.text.replace("\u00ad", "")
            if k == 0:
                t = t.lstrip()
            if k == len(spans) - 1:
                t = t.rstrip()
            sup = _span_style(sp, ln.size, _base(ln)) == "sup" and _NOTE_LABEL.match(t)
            out.append(Styled("sup", [Text(t.strip())]) if sup else Text(t))
    return _merge(out)


def _heading_refs(h: Item, labels: dict[str, str], ctx: Ctx) -> None:
    """Метки сносок этой страницы в заголовке -> NoteRef (как в абзаце)."""
    if not labels:
        return
    for p in h.title:
        res: list[Inline] = []
        for x in p.inlines:
            if isinstance(x, Styled) and x.style == "sup":
                t = _plain(x.children).strip()
                if t in labels:
                    res.append(NoteRef(labels.pop(t), t))
                    ctx.stats["note_refs"] += 1
                    continue
            res.append(x)
        p.inlines = res


# --- виды блоков (этап 17) --------------------------------------------------------------


EPIGRAPH_VERSES = 16  # стихи под заголовком длиннее — уже не эпиграф


def _blockify(items: list[Item], ctx: Ctx, classify: Callable | None) -> tuple[list[Item], object]:
    """Группы блоков по оформлению → роли (модель через `classify`) → элементы книги."""
    from pdf2fb2.stages import blocks as B

    res = B.Result()
    lines = ctx._lines or {ln.id: ln for ln in ctx.doc.lines}
    ctx._lines = lines
    body_fam = _family(ctx.doc.stats.get("body_font", ""))
    paras: list[B.ParaInfo] = []
    for i, it in enumerate(items):
        if it.kind != "para" or not it.sources:
            continue
        lns = [lines[s] for s in it.sources if s in lines]
        # код (моноширинный не основным шрифтом) — не блок; у скана с текстовым слоем
        # (GlyphLessFont) моноширинный весь текст
        if not lns or all(_is_code(ln) and B.dominant_family([ln]) != body_fam for ln in lns):
            continue
        page = ctx.doc.pages[lns[0].page]
        paras.append(
            B.ParaInfo(
                i,
                lns,
                _plain(it.inlines),
                subtitle=it.subtitle,
                bullet=it.bullet_x is not None,
                # скан с текстовым слоем (GlyphLessFont): шрифта нет, кегль по рамкам слов
                scanned=bool(page.scanned or page.ocr) or B.dominant_family(lns) == "glyphlessfont",
            )
        )
    frames = B.frames(ctx.flow, body_fam, ctx.body_size)
    art_cache: dict[int, B.PageArt] = {}

    def art(p: int):
        if p not in art_cache:
            art_cache[p] = B.page_art(ctx.pdf, p, frames.get(p))
        return art_cache[p]

    after = {i + 1 for i, it in enumerate(items) if it.kind == "heading"}
    groups = B.find_groups(paras, body_fam, ctx.body_size, frames, art, after)
    res.groups = len(groups)
    if classify is not None and groups:
        res = classify(groups, ctx.pdf) or res
        res.groups = len(groups)
    # группа на полях без роли (без модели) или с ролью «обычный текст» тоже разбирается:
    # помета на полях посреди абзаца выносится из него (Berkeley: «G.», «M. N.»)
    blocks = {b.start: (b, g) for g in groups if g.role or _on_margin(g) for b in g.blocks}
    out: list[Item] = []
    skip: set[int] = set()
    n_margin = 0
    made: set[int] = set()  # id() элементов, созданных здесь (их и проверяем)
    last_cite = ""  # роль врезки, которой кончается `out` (продолжение — в ту же цитату)
    not_verse: list[int] = []  # страницы блоков «стихов», не похожих на стихи

    def _plain_after(j: int) -> bool:
        """После блока — основной текст: не блок или группа основного шрифта с ролью «обычный
        текст» (Golden Bough: абзац с отступом); мелкий «обычный текст» — хвост той же пометы."""
        if j not in blocks:
            return True
        g2 = blocks[j][1]
        return g2.role == "обычный текст" and g2.plain and not _on_margin(g2)

    for i, it in enumerate(items):
        if out and out[-1].kind != "block":
            last_cite = ""
        if i in skip:
            continue
        if i not in blocks:
            out.append(it)
            continue
        b, g = blocks[i]
        role = g.role
        prev = out[-1] if out and out[-1].kind == "para" else None
        nxt = items[b.end] if b.end < len(items) and items[b.end].kind == "para" else None
        if _on_margin(g) and role in ("обычный текст", "заголовок", ""):
            # помета на полях, вклинившаяся в абзац: абзац склеить, помету — после него
            skip.update(range(b.start, b.end))
            if (
                prev is not None
                and nxt is not None
                and b.inside  # до и после — основной текст, а не соседняя помета
                and b.end not in blocks
                and (B.broken(prev.inlines) or B.continues(nxt.inlines))
            ):
                _join_items(prev, nxt, ctx)
                skip.add(b.end)
                res.joined += 1
                res.applied["помета на полях вынесена из абзаца"] += 1
            out.extend(items[b.start : b.end])
            continue
        if not role:
            out.extend(items[b.start : b.end])
            skip.update(range(b.start, b.end))
            continue
        # одна строка после абзаца, оборванного посреди предложения, — вставка в строку
        # (капитель, другой шрифт), а не блок: её склеит вычитка; на полях вставок в строку нет
        # (рубрика Golden Bough в одну строку разрезала абзац)
        inline = (
            len(b.lines) == 1 and prev is not None and B.broken(prev.inlines) and not _on_margin(g)
        )
        if role in ("обычный текст", "заголовок") or B.is_caption(b.header) or inline:
            out.extend(items[b.start : b.end])
            skip.update(range(b.start, b.end))
            continue
        skip.update(range(b.start, b.end))
        src = items[b.start : b.end]
        paras_ = [Para(_sanitize_inlines(x.inlines), list(x.sources)) for x in src]
        mid = (
            prev is not None
            and nxt is not None
            and _plain_after(b.end)
            and B.broken(prev.inlines)
            and B.continues(nxt.inlines)
        )
        res.applied[role] += 1
        if role == "заметка на полях" and prev is not None:
            n_margin += 1
            nid = f"margin{n_margin}"
            ctx.notes.append(Note(nid, str(n_margin), paras_))
            prev.inlines = _merge([*prev.inlines, NoteRef(nid, str(n_margin))])
            item = None
        elif role == "рубрика на полях":
            inl: list[Inline] = []
            for p in paras_:
                inl += ([Text(" ")] if inl else []) + p.inlines
            item = Item("para", [s for p in paras_ for s in p.sources], _merge(inl))
            item.subtitle = True
        elif role == "эпиграф" and out and out[-1].kind in ("heading", "epigraph"):
            short = len(paras_) >= 2 and len(_plain(paras_[-1].inlines)) <= 60
            author = [paras_.pop()] if short else []
            item = Item("epigraph", block=Epigraph(paras_, author))
        elif role == "стихи" and not B.verse_like(b.lines):
            # обрывок фразы, запись указателя, строка оглавления — не стихи
            res.applied[role] -= 1
            not_verse.append(b.page + 1)
            out.extend(src)
            item = None
            continue
        elif role == "стихи":
            verses = [
                Para(_sanitize_inlines(_merge(inl)), [sid])
                for x in src
                for inl, sid in zip(x.lines_inl, x.sources, strict=False)
            ]
            if sum(len(x.lines_inl) for x in src) != sum(len(x.sources) for x in src):
                verses = paras_
            under = out and out[-1].kind in ("heading", "epigraph")
            prose_next = nxt is not None and b.end not in blocks
            if under and prose_next and len(verses) <= EPIGRAPH_VERSES:
                # короткие стихи между заголовком и прозой — эпиграф (подпись — последняя
                # короткая строка после пустой: «Солдатская песня.», «Пушкин»)
                item = Item("epigraph", block=Epigraph([], poem=Poem([verses])))
                res.applied["стихи"] -= 1
                res.applied["эпиграф из стихов"] += 1
            else:
                item = Item("block", block=Poem([verses]))
        else:
            if role == "эпиграф":
                res.rejected.append(
                    f"эпиграф не в начале раздела (стр. {b.page + 1}) — оформлен как цитата"
                )
            if role == last_cite and not b.header and not mid and isinstance(out[-1].block, Cite):
                # продолжение той же врезки другим оформлением (пункты «1.», «(b)», таблица)
                out[-1].block.paras += paras_
                continue
            if role == "врезка" and paras_ and (b.header or len(_plain(paras_[0].inlines)) <= 120):
                paras_[0] = B.strong_header(paras_[0])
            item = Item("block", block=Cite(paras_))
            if role in ("врезка", "письмо"):
                last_cite = role
        if item is not None:
            made.add(id(item))
        if mid and prev is not None and nxt is not None:
            # абзац, разрезанный блоком: склеить, блок — после абзаца
            _join_items(prev, nxt, ctx)
            skip.add(b.end)
            res.joined += 1
            if item is not None and role == "рубрика на полях":
                out.insert(len(out) - 1, item)
            elif item is not None:
                out.append(item)
            continue
        if item is not None:
            out.append(item)
    if not_verse:
        pages = ", ".join(map(str, not_verse[:8])) + (" …" if len(not_verse) > 8 else "")
        res.rejected.append(
            f"«стихи» не похожи на стихи (одна строка, ровный правый край, записи указателя)"
            f" — {len(not_verse)} блоков оставлены текстом, стр. {pages}"
        )
    res.applied = +res.applied  # без нулей (стихи, ставшие эпиграфом)
    _block_checks(out, made, groups, ctx, res)
    return out, res


def _on_margin(g) -> bool:
    """Группа на полях текстовой книги; у скана порядок строк и их место ненадёжны (рубрики
    Киселёва распознаются вперемешку с текстом) — там пометы не трогаем."""
    return bool(g.sig) and g.sig[-1] == "на полях" and g.sig[0] != "скан"


def _join_items(a: Item, b: Item, ctx: Ctx) -> None:
    """Склеить абзац `a` с продолжением `b` (перенос — по словарю, как при сборке)."""
    tail = _last_text(a.inlines)
    head = _first_text(b.inlines)
    joiner = " "
    if tail is not None and head is not None:
        t, h = tail.text.rstrip(), head.text.lstrip()
        joiner, t = _dehyphenate(t, h, ctx)
        tail.text, head.text = t, h
    a.inlines = _merge(a.inlines + ([Text(joiner)] if joiner else []) + b.inlines)
    a.sources += b.sources
    a.lines_inl += b.lines_inl


def _block_checks(out: list[Item], made: set[int], groups: list, ctx: Ctx, res) -> None:
    """Блок не посреди абзаца; граница блока — там, где меняется оформление."""
    from pdf2fb2.stages import blocks as B

    lines = ctx._lines
    for k, it in enumerate(out):
        if id(it) not in made:
            continue
        prev = out[k - 1] if k > 0 and out[k - 1].kind == "para" else None
        nxt = out[k + 1] if k + 1 < len(out) and out[k + 1].kind == "para" else None
        if prev is not None and nxt is not None and not prev.subtitle:
            if B.broken(prev.inlines) and B.continues(nxt.inlines):
                page = lines[nxt.sources[0]].page + 1 if nxt.sources else 0
                res.mid_para.append(f"блок между частями абзаца (стр. {page})")
    for g in groups:
        if not g.role or g.role in ("обычный текст", "заголовок") or g.sig[0] == "скан":
            continue
        fam, size = g.sig[0], g.sig[1]
        for b in g.blocks:
            if B.is_caption(b.header):
                continue
            ends = [b.lines[0], b.lines[-1]]
            odd = [
                ln
                for ln in ends
                if _line_family(ln) not in (None, fam) and abs(ln.size - size) >= 0.3
            ]
            if odd:
                res.borders.append(
                    f"стр. {b.page + 1}: «{odd[0].text.strip()[:50]}» — строка другого"
                    f" оформления внутри блока «{g.key}»"
                )


# --- секции -----------------------------------------------------------------------------


def _nest(items: list[Item]) -> list[Section]:
    root = Section()
    stack: list[tuple[int, Section]] = [(0, root)]
    for it in items:
        if it.kind == "heading":
            while stack[-1][0] >= it.level:
                stack.pop()
            sec = Section(title=it.title)
            stack[-1][1].content.append(sec)
            stack.append((it.level, sec))
        elif it.kind == "image" and it.image is not None:
            stack[-1][1].content.append(it.image)
        elif it.kind == "table" and it.table is not None:
            stack[-1][1].content.append(it.table)
        elif it.kind == "para":
            inl = _sanitize_inlines(it.inlines)
            stack[-1][1].content.append(Para(inl, it.sources, subtitle=it.subtitle))
        elif it.kind == "epigraph" and isinstance(it.block, Epigraph):
            sec = stack[-1][1]
            if sec.content or sec is root:
                ep = it.block
                if ep.poem is not None:
                    sec.content.append(ep.poem)
                    sec.content.extend(ep.author)
                else:
                    sec.content.append(Cite(ep.paras, ep.author))
            else:
                sec.epigraphs.append(it.block)
        elif it.kind == "block" and it.block is not None:
            stack[-1][1].content.append(it.block)
    if not root.content:
        return [Section()]
    # корень без заголовка: его вложенные секции поднимаем наверх
    out: list[Section] = []
    loose: list = []
    for b in root.content:
        if isinstance(b, Section):
            if loose:
                out.append(Section(content=loose))
                loose = []
            out.append(b)
        else:
            loose.append(b)
    if loose:
        out.append(Section(content=loose))
    return out


# --- метаданные -------------------------------------------------------------------------


def doc_title(doc: Doc) -> str:
    """Название книги из метаданных PDF; служебное («untitled», имя файла) — имя файла."""
    t = (doc.meta.get("title") or "").strip()
    if t and not re.search(r"\.(pdf|docx?|indd|tex)$|^untitled|^microsoft", t, re.I):
        return t
    return Path(doc.source).stem


def doc_authors(doc: Doc) -> list[Author]:
    """Авторы из метаданных PDF; нет их — «Неизвестный автор»."""
    a = (doc.meta.get("author") or "").strip()
    if not a:
        return [Author(nickname="Неизвестный автор")]
    out = []
    for name in re.split(r"\s*(?:;|,| and | и )\s*", a):
        parts = name.split()
        if len(parts) >= 2:
            out.append(Author(first_name=parts[0], last_name=parts[-1]))
        elif parts:
            out.append(Author(nickname=parts[0]))
    return out or [Author(nickname="Неизвестный автор")]
