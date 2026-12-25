"""Сборка FB2 из модели книги и проверка по официальной схеме FictionBook 2.0."""

from __future__ import annotations

import base64
import json
import re
import uuid
from contextvars import ContextVar
from datetime import date
from functools import cache
from importlib import resources
from pathlib import Path

from lxml import etree

from pdf2fb2 import __version__
from pdf2fb2.model.book import (
    Author,
    Block,
    Book,
    Cell,
    Cite,
    EmptyLine,
    Epigraph,
    Image,
    Inline,
    InlineImage,
    Link,
    NoteRef,
    Para,
    Poem,
    Section,
    Styled,
    Table,
    Text,
)

FB = "http://www.gribuser.ru/xml/fictionbook/2.0"
XLINK = "http://www.w3.org/1999/xlink"
NSMAP = {None: FB, "l": XLINK}
HREF = f"{{{XLINK}}}href"

# Символы, запрещённые в XML 1.0 (управляющие, кроме табуляции и переводов строки).
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _e(parent: etree._Element | None, tag: str, text: str | None = None, **attrs: str):
    el = (
        etree.Element(f"{{{FB}}}{tag}")
        if parent is None
        else etree.SubElement(parent, f"{{{FB}}}{tag}")
    )
    for k, v in attrs.items():
        el.set(k, v)
    if text:
        el.text = _clean(text)
    return el


def _clean(s: str) -> str:
    return _BAD_XML.sub("", s)


# Якоря страниц PDF: первый элемент, начатый на странице N, получает id="page-N" (с единицы,
# как в отчёте). По ним просмотр в браузере ведёт из отчёта на место в книге. Страница без
# своего якоря — продолжение абзаца с прошлой страницы: ссылка идёт на ближайший якорь до неё.
_pages: ContextVar[set[int] | None] = ContextVar("_pages", default=None)
_PAGE_SRC = re.compile(r"p(\d+)")


def page_anchor(page: int) -> str:
    """id якоря страницы `page` (с нуля, как в IR)."""
    return f"page-{page + 1}"


# Происхождение элементов для просмотра «книга рядом с PDF» (`pdfview.source_map`): если
# сборка его записывает, сюда попадает каждый элемент с непустыми источниками.
_record: ContextVar[list | None] = ContextVar("_record", default=None)


def _mark(el: etree._Element, sources: list[str]) -> None:
    rec = _record.get()
    if rec is not None and sources:
        rec.append((el, sources))
    seen = _pages.get()
    if seen is None or not sources or el.get("id"):
        return
    m = _PAGE_SRC.search(sources[0])
    if m and (page := int(m[1])) not in seen:
        seen.add(page)
        el.set("id", page_anchor(page))


# --- строчные ----------------------------------------------------------------


def _append_text(el: etree._Element, s: str) -> None:
    s = _clean(s)
    if not s:
        return
    if len(el):
        last = el[-1]
        last.tail = (last.tail or "") + s
    else:
        el.text = (el.text or "") + s


def _inlines(el: etree._Element, inlines: list[Inline]) -> None:
    for x in inlines:
        match x:
            case Text(text=t):
                _append_text(el, t)
            case Styled(style=s, children=c):
                _inlines(_e(el, s), c)
            case NoteRef(note_id=nid, label=label):
                a = _e(el, "a", label, type="note")
                a.set(HREF, f"#{nid}")
            case Link(href=h, children=c):
                a = _e(el, "a")
                a.set(HREF, h)
                _inlines(a, c)
            case InlineImage(image_id=iid, alt=alt):
                img = _e(el, "image")
                img.set(HREF, f"#{iid}")
                if alt:
                    img.set("alt", alt)


def _p(parent: etree._Element, p: Para, tag: str | None = None) -> None:
    el = _e(parent, tag or ("subtitle" if p.subtitle else "p"))
    _mark(el, p.sources)
    _inlines(el, p.inlines)


# --- блоки -------------------------------------------------------------------


def _title(parent: etree._Element, paras: list[Para]) -> None:
    if paras:
        t = _e(parent, "title")
        for p in paras:
            _p(t, p, "p")


def _cell(tr: etree._Element, c: Cell) -> None:
    td = _e(tr, "th" if c.header else "td")
    if c.colspan > 1:
        td.set("colspan", str(c.colspan))
    if c.rowspan > 1:
        td.set("rowspan", str(c.rowspan))
    _inlines(td, c.inlines)


def _poem(parent: etree._Element, poem: Poem) -> None:
    el = _e(parent, "poem")
    _mark(el, poem.sources)
    _title(el, poem.title)
    for stanza in poem.stanzas:
        st = _e(el, "stanza")
        for line in stanza:
            _p(st, line, "v")


def _block(parent: etree._Element, b: Block) -> None:
    match b:
        case Para():
            _p(parent, b)
        case EmptyLine():
            _e(parent, "empty-line")
        case Image(image_id=iid, title=t):
            img = _e(parent, "image")
            img.set(HREF, f"#{iid}")
            if t:
                img.set("title", t)
            _mark(img, b.sources)
        case Table(rows=rows):
            tbl = _e(parent, "table")
            _mark(tbl, b.sources)
            for row in rows:
                tr = _e(tbl, "tr")
                for c in row:
                    _cell(tr, c)
        case Cite(paras=paras, author=author):
            el = _e(parent, "cite")
            _mark(el, b.sources)
            for p in paras:
                _p(el, p)
            if not paras:
                _e(el, "empty-line")
            for p in author:
                _p(el, p, "text-author")
        case Poem():
            _poem(parent, b)
        case _:
            raise TypeError(f"неизвестный блок: {type(b).__name__}")


def _epigraph(parent: etree._Element, ep: Epigraph) -> None:
    el = _e(parent, "epigraph")
    for p in ep.paras:
        _p(el, p, "p")
    if ep.poem is not None:
        _poem(el, ep.poem)
    for p in ep.author:
        _p(el, p, "text-author")


def normalize_section(s: Section) -> Section:
    """FB2 не позволяет смешивать в секции абзацы и подсекции: отрезки абзацев между
    подсекциями заворачиваются в секции без заголовка. Порядок и содержимое не меняются."""
    if not any(isinstance(c, Section) for c in s.content):
        return _lead_images(s)
    if all(isinstance(c, Section) for c in s.content):
        return Section(
            s.title,
            s.epigraphs,
            [normalize_section(c) for c in s.content],
            s.id,  # type: ignore[arg-type]
        )
    out: list[Block | Section] = []
    run: list[Block | Section] = []
    for c in s.content:
        if isinstance(c, Section):
            if run:
                out.append(_lead_images(Section(content=run)))
                run = []
            out.append(normalize_section(c))
        else:
            run.append(c)
    if run:
        out.append(_lead_images(Section(content=run)))
    return Section(s.title, s.epigraphs, out, s.id)


def _lead_images(s: Section) -> Section:
    """После заголовка FB2 допускает одну картинку, а содержимое должно начинаться не с
    картинки: перед второй картинкой подряд в начале секции ставим пустую строку."""
    c = s.content
    if len(c) >= 2 and isinstance(c[0], Image) and isinstance(c[1], Image):
        return Section(s.title, s.epigraphs, [c[0], EmptyLine(), *c[1:]], s.id)
    return s


def _section(parent: etree._Element, s: Section) -> None:
    s = normalize_section(s)
    el = _e(parent, "section")
    if s.id:
        el.set("id", s.id)
    _title(el, s.title)
    for ep in s.epigraphs:
        _epigraph(el, ep)
    content = list(s.content)
    # Картинка не может открывать содержимое секции, но есть отдельное место под неё.
    if content and isinstance(content[0], Image):
        _block(el, content.pop(0))
    if not content:
        if len(el) or s.id:  # секция с заголовком/картинкой обязана иметь содержимое
            _e(el, "empty-line")
        return
    for c in content:
        if isinstance(c, Section):
            _section(el, c)
        else:
            _block(el, c)


# --- документ ----------------------------------------------------------------


def _author(parent: etree._Element, a) -> None:
    el = _e(parent, "author")
    if a.first_name and a.last_name:
        _e(el, "first-name", a.first_name)
        if a.middle_name:
            _e(el, "middle-name", a.middle_name)
        _e(el, "last-name", a.last_name)
        if a.nickname:
            _e(el, "nickname", a.nickname)
    else:
        name = a.nickname or " ".join(x for x in (a.first_name, a.last_name) if x)
        _e(el, "nickname", name or "Неизвестный автор")


def build(book: Book, record: list | None = None) -> etree._ElementTree:
    """`record` (если дан) получает пары (элемент, источники) всех размеченных элементов."""
    token = _pages.set(set())
    rtoken = _record.set(record)
    try:
        return _build(book)
    finally:
        _record.reset(rtoken)
        _pages.reset(token)


def _build(book: Book) -> etree._ElementTree:
    root = etree.Element(f"{{{FB}}}FictionBook", nsmap=NSMAP)
    desc = _e(root, "description")

    ti = _e(desc, "title-info")
    for g in book.genres or ["nonfiction"]:
        _e(ti, "genre", g)
    for a in book.authors:
        _author(ti, a)
    _e(ti, "book-title", book.title)
    if book.annotation:
        ann = _e(ti, "annotation")
        for p in book.annotation:
            _p(ann, p, "p")
    if book.date:
        _e(ti, "date", book.date)
    if book.cover_id:
        img = _e(_e(ti, "coverpage"), "image")
        img.set(HREF, f"#{book.cover_id}")
    _e(ti, "lang", book.lang)

    di = _e(desc, "document-info")
    _author(di, Author(nickname="pdf2fb2"))
    _e(di, "program-used", f"pdf2fb2 {__version__}")
    today = date.today().isoformat()
    _e(di, "date", today, value=today)
    if book.src_url:
        _e(di, "src-url", book.src_url)
    _e(di, "id", str(uuid.uuid4()))
    _e(di, "version", "1.0")

    body = _e(root, "body")
    sections = book.sections or [Section(content=[EmptyLine()])]
    for s in sections:
        _section(body, s)

    if book.notes:
        nb = _e(root, "body", name="notes")
        _title(nb, [Para([Text(book.notes_title)])])
        for n in book.notes:
            ns = _e(nb, "section", id=n.id)
            _title(ns, [Para([Text(n.label)])])
            if not n.content:
                _e(ns, "empty-line")
            for b in n.content:
                _block(ns, b)

    for b in book.binaries:
        bin_el = _e(root, "binary", id=b.id)
        bin_el.set("content-type", b.content_type)
        bin_el.text = base64.b64encode(b.data).decode("ascii")

    return etree.ElementTree(root)


def write(book: Book, path: Path, pages: tuple | None = None) -> etree._ElementTree:
    """FB2 в `path`. `pages=(doc, путь)` — рядом карта «элемент → строки PDF» для просмотра
    книги рядом с PDF (`pdfview.source_map`)."""
    record: list | None = [] if pages else None
    tree = build(book, record)
    path.write_bytes(
        etree.tostring(tree, xml_declaration=True, encoding="UTF-8", pretty_print=True)
    )
    if pages:
        from pdf2fb2.output.pdfview import source_map

        doc, out = pages
        out.write_text(json.dumps(source_map(tree, record or [], doc)), "utf-8")
    return tree


# --- чтение ----------------------------------------------------------------


def read_meta(path: Path) -> tuple[str, str]:
    """Название и авторы (через запятую) из готового FB2 — для списка книг сервиса и OPDS;
    файла нет или он не читается — пустые строки."""
    ns = f"{{{FB}}}"
    try:
        tree = etree.parse(str(path))
    except (OSError, etree.XMLSyntaxError):
        return "", ""
    ti = tree.find(f".//{ns}title-info")
    if ti is None:
        return "", ""
    title = ti.findtext(f"{ns}book-title") or ""
    names = []
    for a in ti.findall(f"{ns}author"):
        parts = [a.findtext(f"{ns}{k}") or "" for k in ("first-name", "last-name")]
        name = " ".join(p for p in parts if p) or a.findtext(f"{ns}nickname") or ""
        if name:
            names.append(name)
    return title, ", ".join(names)


# --- проверка ----------------------------------------------------------------


@cache
def _schema() -> etree.XMLSchema:
    xsd = resources.files("pdf2fb2.output") / "schema" / "FictionBook.xsd"
    with resources.as_file(xsd) as p:
        return etree.XMLSchema(etree.parse(str(p)))


def validate(doc: etree._ElementTree | Path) -> list[str]:
    """Ошибки по XSD FictionBook 2.0 и по ссылкам; пустой список — файл корректен."""
    tree = etree.parse(str(doc)) if isinstance(doc, Path) else doc
    schema = _schema()
    errors = (
        [f"{e.line}: {e.message}" for e in schema.error_log] if not schema.validate(tree) else []
    )
    ids = set(tree.xpath("//@id"))
    for href in tree.xpath("//@l:href", namespaces={"l": XLINK}):
        if href.startswith("#") and href[1:] not in ids:
            errors.append(f"ссылка на несуществующий id: {href}")
    return errors
