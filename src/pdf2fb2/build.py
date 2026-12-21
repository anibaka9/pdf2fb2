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
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import pymupdf

from pdf2fb2.book import (
    Author,
    Binary,
    Book,
    Cell,
    Image,
    Inline,
    Note,
    NoteRef,
    Para,
    Section,
    Styled,
    Table,
    Text,
)
from pdf2fb2.checks import words
from pdf2fb2.extract import BODY, Doc, Line, Span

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
    # состояние открытого абзаца
    last: Line | None = None
    bullet_x: float | None = None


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
    synthetic: dict[int, list[Item]] = field(default_factory=dict)  # страница -> заголовки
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

    def line_size(self, lid: str) -> float | None:
        if not self._lines:
            self._lines = {ln.id: ln for ln in self.doc.lines}
        ln = self._lines.get(lid)
        return ln.size if ln else None


@dataclass
class Built:
    book: Book
    stats: dict
    dropped: dict[str, str]  # строки, выброшенные сборкой, с причиной (для проверок)
    hyphen_guesses: Counter[tuple[str, str]] = field(default_factory=Counter)


_BULLET = re.compile(r"^\s*([•▪◦●■–—\-*]|\d{1,2}[.)]|[a-zа-я]\))[\s\t]", re.I)
_NOTE_LABEL = re.compile(r"^\s*(\d{1,3}|[*∗]{1,3}|[†‡§])\s*$")
_NOTE_START = re.compile(r"^\s*(\d{1,3}|[*∗]{1,3}|[†‡§])[\s.)]")
_END_PUNCT = tuple('.!?…:;»"”)')


# --- вход -------------------------------------------------------------------------------


def build(doc: Doc, pdf_path: Path) -> Built:
    """Собрать книгу; плюс счётчики правил и выброшенные строки (для отчёта)."""
    pdf = pymupdf.open(pdf_path)
    by_page = doc.page_lines()
    ctx = Ctx(doc, pdf, doc.stats.get("body_size") or 10.0, *_vocab(doc), by_page=by_page)
    headings = _match_toc(doc, by_page, ctx) if doc.toc else _size_headings(doc, ctx)

    items: list[Item] = []
    emitted: set[int] = set()  # заголовки, уже вставленные в поток
    open_para: Item | None = None
    for pno in range(len(doc.pages)):
        lines = [ln for ln in by_page.get(pno, []) if ln.role == BODY]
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
        if not flow and not figs and doc.pages[pno].images and not doc.pages[pno].scanned:
            figs = [_page_image(pno, ctx)]  # страница-картинка (обложка, вклейка)
        margin = _page_margins(pno, flow, ctx)
        for h in ctx.synthetic.get(pno, []):
            items.append(h)
            open_para = None
        pending = sorted(figs, key=lambda f: f[0])
        for ln in flow:
            while pending and pending[0][0] <= ln.bbox[1]:
                items.append(pending.pop(0)[1])
                open_para = None
            h = headings.get(ln.id)
            if h is not None:
                if h.kind == "heading":
                    if id(h) in emitted:
                        continue
                    emitted.add(id(h))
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

    items = _endnotes(items, ctx)
    book = Book(
        title=_title(doc),
        lang=doc.stats.get("lang", "ru"),
        authors=_authors(doc),
        sections=_nest(items),
        notes=ctx.notes,
        notes_title="Примечания" if doc.stats.get("lang") == "ru" else "Notes",
        binaries=ctx.binaries,
    )
    if ctx.binaries and doc.pages and (not by_page.get(0) or ctx.stats["ocr_cover"]):
        book.cover_id = ctx.binaries[0].id
    return Built(book, dict(ctx.stats), ctx.dropped, ctx.hyphen_guesses)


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


def _span_style(s: Span, line_size: float) -> str | None:
    raised = s.size < 0.8 * line_size
    if s.flags & 1 or raised:
        return "sup"
    return None


def _line_inlines(ln: Line, pno: int, labels: dict[str, str], ctx: Ctx) -> list[Inline]:
    """Строка -> inlines: курсив/полужирный, надстрочные; маркеры сносок -> NoteRef."""
    size = ln.size
    out: list[Inline] = []
    for s in ln.spans:
        text = s.text  # мягкие переносы решаются при склейке строк
        if not text:
            continue
        sup = _span_style(s, size) == "sup"
        m = _NOTE_LABEL.match(text) if sup else None
        if m and m.group(1) in labels:
            # каждая сноска — один маркер; повторная «2» на странице — это степень
            out.append(NoteRef(labels.pop(m.group(1)), m.group(1)))
            ctx.stats["note_refs"] += 1
            continue
        star = re.search(r"([*∗]{1,3})(\s*)$", text) if not sup else None
        if star and star.group(1) in labels and text[: star.start()].strip():
            # «Заголовок*»: звёздочка обычным кеглем — маркер сноски
            out.append(Text(text[: star.start()]))
            out.append(NoteRef(labels.pop(star.group(1)), star.group(1)))
            out.append(Text(star.group(2)))
            ctx.stats["note_refs"] += 1
            continue
        node: Inline = Text(text)
        if sup and text.strip():
            node = Styled("sup", [node])
        if s.italic and text.strip():
            node = Styled("emphasis", [node])
        if s.bold and text.strip() and not _all_bold(ln):
            node = Styled("strong", [node])
        out.append(node)
    return _merge(out)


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
    item.sources.append(ln.id)
    item.last = ln


def _dehyphenate(tail: str, head: str, ctx: Ctx) -> tuple[str, str]:
    """Стык строк: вернуть (соединитель, хвост без переноса)."""
    if tail.endswith("\u00ad"):
        ctx.stats["hyphen_soft"] += 1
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


def _sanitize_inlines(xs: list[Inline]) -> list[Inline]:
    """Мягкие переносы внутри строк в книге не нужны."""
    for x in xs:
        if isinstance(x, Text):
            x.text = x.text.replace("\u00ad", "").replace("\t", " ")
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
    if item.bullet_x is not None:
        # внутри пункта сдвиг вправо от прошлой строки (кроме второй строки пункта с висячим
        # отступом) — красная строка следующего абзаца
        if len(item.sources) > 1 and ln.bbox[0] > prev.bbox[0] + 0.6 * em:
            return "indent"
        # продолжение пункта списка: висячий отступ (правее маркера) или от левого поля
        if ln.bbox[0] > item.bullet_x + 0.3 * em or abs(ln.bbox[0] - m.left) < 0.6 * em:
            return None
        return None if not same_page else "bullet_shape"
    if _indented(ln, m, em) and ln.bbox[0] > prev.bbox[0] + 0.6 * em:
        return "indent"  # красная строка (сдвиг и от поля, и от прошлой строки)
    return None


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
    if not _starts_note(zone[0]):
        return []
    return zone


def _starts_note(ln: Line) -> str | None:
    first = next((s for s in ln.spans if s.text.strip()), None)
    if first is None:
        return None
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
        first.text = re.sub(rf"^\s*{re.escape(label)}[\s.)]*", "", first.text, count=1)


_BLOCK_END = re.compile(
    r"^(литература|библиография|список литературы|references|bibliography|works cited)\.?$",
    re.I,
)
_NOTES_TITLE = re.compile(r"^(примечания|комментарии|сноски|notes|endnotes|end notes)\.?$", re.I)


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
    m = _NOTE_START.match(_plain(inl))
    return m.group(1) if m else None


def _endnotes(items: list[Item], ctx: Ctx) -> list[Item]:
    """Концевые примечания: блок «Примечания» в конце главы/статьи. Абзацы с метками после
    заголовка блока — сноски; надстрочные метки в тексте от прошлого блока — ссылки на них."""
    out: list[Item] = []
    scope_start = 0  # с какого элемента out искать маркеры
    i = 0
    n_block = 0
    while i < len(items):
        it = items[i]
        title = _plain(it.inlines).strip() if it.kind == "para" else ""
        if it.kind == "heading":
            title = " ".join(_plain(p.inlines) for p in it.title).strip()
        if not _NOTES_TITLE.match(title):
            out.append(it)
            i += 1
            continue
        # абзацы блока: метки идут по порядку (1, 2, 3… — «*» в начале), абзац без метки
        # (или с меткой не по порядку — нумерованный список внутри сноски) продолжает сноску,
        # если набран тем же кеглем; заголовок «ЛИТЕРАТУРА» или смена кегля — конец блока
        j = i + 1
        notes: list[tuple[str, list[Item]]] = []
        expect = 1
        note_size: float | None = None
        while j < len(items) and items[j].kind == "para" and not items[j].subtitle:
            para_ = items[j]
            text = _plain(para_.inlines).strip()
            if _BLOCK_END.match(text) or (text.isupper() and len(text) < 60):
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
                notes[-1][1].append(para_)
            else:
                break
            j += 1
        if not notes:
            out.append(it)
            i += 1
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
        linked = _link_refs(out[scope_start:], ids, ctx)
        ctx.stats["endnote_refs"] += linked
        if it.kind == "para":
            for sid in it.sources:
                ctx.dropped[sid] = "заголовок блока примечаний"
        else:
            out.append(it)
        scope_start = len(out)
        i = j
    return out


def _link_refs(items: list[Item], ids: dict[str, str], ctx: Ctx) -> int:
    """Надстрочные метки в абзацах -> NoteRef; каждая метка — один раз, по порядку."""
    left = dict(ids)
    n = 0

    def walk(xs: list[Inline]) -> list[Inline]:
        nonlocal n
        res: list[Inline] = []
        for x in xs:
            if isinstance(x, Styled) and x.style == "sup":
                t = _plain(x.children).strip()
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

    def background(inside: list[Line]) -> bool:
        """Поверх картинки — заголовок или основной текст: это фон/рамка, а не рисунок."""
        return any(ln.id in headings for ln in inside) or any(
            _family(ln.spans[0].font) == fam
            and abs(ln.size - ctx.body_size) < 0.6
            and len(ln.text.strip()) > 25
            for ln in inside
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
        if background(inside_of(r)):
            ctx.stats["background_images"] += 1
            continue
        rects.append(r)
    for r in (pymupdf.Rect(f) for f in page.figures):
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
        if background(inside_of(r)) and not (page.ocr and pno == 0):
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
        out.append((r.y0, Item("image", inside, image=img)))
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
    ref = next(b for b in bands if len(b) == k)
    ys = [(min(ln.bbox[1] for ln in b), max(ln.bbox[3] for ln in b)) for b in ref]
    out: list[list[list[Line]]] = [[[] for _ in cr] for _ in range(k)]
    for ci, c in enumerate(cr):
        for ln in c:
            ov = [min(y1, ln.bbox[3]) - max(y0, ln.bbox[1]) for y0, y1 in ys]
            out[max(range(k), key=lambda j: ov[j])][ci].append(ln)
    return out


def _cell_inlines(lines: list[Line], pno: int, ctx: Ctx) -> list[Inline]:
    out: list[Inline] = []
    for ln in sorted(lines, key=lambda x: (round(x.bbox[1]), x.bbox[0])):
        if out:
            out.append(Text(" "))
        out += _line_inlines(ln, pno, {}, ctx)  # меток сносок в ячейках не ищем
    return _merge(out)


def _tables(
    pno: int, lines: list[Line], ctx: Ctx, headings: dict[str, Item]
) -> tuple[list[tuple[float, Item]], set[str]]:
    """Таблицы с линейками (найдены на этапе 3, PyMuPDF find_tables) — таблицей FB2. Ряд без
    внутренних линеек, где у ячеек по нескольку строк, делится на ряды (таблицы booktabs).
    Не сошлось (строка вне ячеек, длинный текст — врезка в рамке) — оставляем как было."""
    out: list[tuple[float, Item]] = []
    taken: set[str] = set()
    for t in ctx.doc.pages[pno].tables:
        box = pymupdf.Rect(t["bbox"])
        inside = [
            ln
            for ln in lines
            if ln.id not in taken
            and box.contains(pymupdf.Rect(ln.bbox).tl + (1, 1))
            and box.contains(pymupdf.Rect(ln.bbox).br - (1, 1))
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
                rows.append([Cell(_cell_inlines(c, pno, ctx), header=i == 0) for c in split])
        src = [ln.id for ln in sorted(inside, key=lambda x: (x.bbox[1], x.bbox[0]))]
        taken.update(src)
        ctx.stats["tables"] += 1
        out.append((box.y0, Item("table", src, table=Table(rows, src))))
    return out, taken


# --- формулы ----------------------------------------------------------------------------

# шрифты формул TeX (math italic, symbols, extensions: CMMI10, SCBSY10, LMMathItalic…),
# AMS, Word (Cambria Math), STIX; у Symbol считаем не-маркеры
_MATH_FONT = re.compile(
    r"^(?:[A-Z]{6}\+)?(?:\w*?(?:MI|SY|EX)\d+$|MSAM|MSBM|EUFM|EUSM|EUEX|LMMath|STIXMath|"
    r"STIXGeneral-Italic|CambriaMath|Cambria-Math|Cambria Math|XITSMath|Asana|rsfs|esint|wasy)",
    re.I,
)
_TEXT_WORD = re.compile(r"[^\W\d_]{3,}")


def _is_math(s: Span) -> bool:
    if s.mono or re.search(r"TT|Mono|Courier|Consol", s.font):
        return False  # CMTTSY10 и подобные — моноширинный код, не формула
    return bool(_MATH_FONT.match(s.font)) or (s.font.startswith("Symbol") and s.text.strip() != "•")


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


def _match_toc(doc: Doc, by_page: dict[int, list[Line]], ctx: Ctx) -> dict[str, Item]:
    """Найти строки заголовков по закладкам. Возвращает id строки -> Item заголовка
    (у второй и следующих строк того же заголовка — тот же Item)."""
    out: dict[str, Item] = {}
    last_page = 0
    used: set[str] = set()
    prev_item: Item | None = None
    prev_last_line: Line | None = None
    for t in doc.toc:
        want = _norm(t.title)
        if not want:
            continue
        pages = (
            [t.page, t.page + 1, t.page - 1]
            if t.page >= 0
            else list(range(last_page, min(len(doc.pages), last_page + 40)))
        )
        found: list[Line] | None = None
        # сначала страница закладки и соседние; не нашли — дальше по книге от последнего
        # найденного заголовка (закладки сборников часто указывают на страницу «Содержания»)
        start = max(last_page, t.page)
        tail = [p for p in range(start, min(len(doc.pages), start + 15)) if p not in pages]
        for p in pages + tail:
            if p < 0 or p >= len(doc.pages):
                continue
            lines = [ln for ln in by_page.get(p, []) if ln.role == BODY and ln.id not in used]
            found = _find_lines(lines, want, ctx)
            if found:
                if p not in pages:
                    ctx.stats["toc_moved"] += 1
                break
        if not found:
            # закладка без напечатанного заголовка («Front Matter»): заголовок из её текста
            # в начало её страницы — навигация как в PDF; источника у него нет
            ctx.stats["toc_synthetic"] += 1
            if 0 <= t.page < len(doc.pages):
                item = Item("heading", [], level=t.level, title=[Para([Text(t.title.strip())])])
                ctx.synthetic.setdefault(t.page, []).append(item)
            prev_item = None
            continue
        ctx.stats["toc_matched"] += 1
        last_page = found[0].page
        title = Para(_sanitize_inlines(_join_title(found)), [ln.id for ln in found])
        # «Глава 1» + «Экскурс…»: соседние закладки одного уровня подряд — один заголовок
        if (
            prev_item is not None
            and prev_last_line is not None
            and prev_item.level == t.level
            and _adjacent(prev_last_line, found[0], by_page)
        ):
            prev_item.title.append(title)
            prev_item.sources += title.sources
            item = prev_item
        else:
            item = Item("heading", list(title.sources), level=t.level, title=[title])
        for ln in found:
            out[ln.id] = item
            used.add(ln.id)
        prev_item, prev_last_line = item, found[-1]
    return out


def _adjacent(a: Line, b: Line, by_page: dict[int, list[Line]]) -> bool:
    """Между строками a и b нет других строк текста."""
    if a.page != b.page:
        return False
    lines = [ln for ln in by_page[a.page] if ln.role == BODY]
    ia, ib = lines.index(a), lines.index(b)
    return ib == ia + 1


def _find_lines(lines: list[Line], want: str, ctx: Ctx) -> list[Line] | None:
    best: tuple[float, list[Line]] | None = None
    for i in range(len(lines)):
        acc = ""
        for j in range(i, min(i + 5, len(lines))):
            acc = (acc + " " + _norm(lines[j].text)).strip()
            if not acc:
                break
            if acc == want:
                cand = lines[i : j + 1]
                if _heading_like(cand, ctx):
                    return cand
            if not want.startswith(acc):
                r = SequenceMatcher(None, acc, want).ratio()
                if r > 0.9 and _heading_like(lines[i : j + 1], ctx):
                    if best is None or r > best[0]:
                        best = (r, lines[i : j + 1])
                break
    return best[1] if best else None


def _heading_like(lines: list[Line], ctx: Ctx) -> bool:
    """Заголовок выделен: крупнее, полужирный или капсом. Строка печатного оглавления — нет."""
    ln = lines[0]
    t = ln.text.strip()
    if re.search(r"(\.{3,}|…)\s*\d+$|\s\d{1,4}$", t):
        return False  # «Введение ....... 7»
    return (
        ln.size >= ctx.body_size + 0.4
        or _all_bold(ln)
        or (t.isupper() and len(t) > 3)
        or len(lines) == 1
        and len(t) < 80
    )


def _join_title(lines: list[Line]) -> list[Inline]:
    out: list[Inline] = []
    for ln in lines:
        t = ln.text.strip().replace("\u00ad", "")
        if out:
            out.append(Text(" "))
        out.append(Text(t))
    return _merge(out)


def _size_headings(doc: Doc, ctx: Ctx) -> dict[str, Item]:
    """Без закладок: заголовки — одиночные строки крупнее основного кегля, уровни по кеглю."""
    cand: dict[float, int] = Counter()
    for ln in doc.lines:
        if ln.role == BODY and ln.size >= ctx.body_size * 1.15 and len(ln.text.strip()) < 120:
            cand[round(ln.size)] += 1
    sizes = sorted((s for s, c in cand.items() if c <= max(3, len(doc.pages))), reverse=True)
    level = {s: i + 1 for i, s in enumerate(sizes[:3])}
    out: dict[str, Item] = {}
    prev: tuple[Item, Line] | None = None
    for ln in doc.lines:
        lv = level.get(round(ln.size)) if ln.role == BODY else None
        if lv is None or len(ln.text.strip()) >= 120 or not ln.text.strip():
            if ln.role == BODY:
                prev = None
            continue
        title = Para(_sanitize_inlines(_join_title([ln])), [ln.id])
        if prev is not None and prev[0].level == lv and prev[1].page == ln.page:
            # заголовок в две строки
            prev[0].title[-1].inlines += [Text(" ")] + title.inlines
            prev[0].title[-1].sources.append(ln.id)
            prev[0].sources.append(ln.id)
            out[ln.id] = prev[0]
        else:
            item = Item("heading", [ln.id], level=lv, title=[title])
            out[ln.id] = item
            prev = (item, ln)
            ctx.stats["size_headings"] += 1
    return out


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


def _title(doc: Doc) -> str:
    t = (doc.meta.get("title") or "").strip()
    if t and not re.search(r"\.(pdf|docx?|indd|tex)$|^untitled|^microsoft", t, re.I):
        return t
    return Path(doc.source).stem


def _authors(doc: Doc) -> list[Author]:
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
