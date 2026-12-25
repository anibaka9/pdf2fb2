"""Просмотр книги в браузере: FB2 → одна HTML-страница с оглавлением и сносками.

Без JS и библиотек: обход дерева lxml. Картинки не встраиваются в страницу, а выкладываются
файлами рядом (`img/<id>`) и грузятся отдельными запросами. Ссылки на страницах относительные.

Якоря страниц PDF (`id="page-N"`, их ставит `fb2.build`) переходят в HTML как есть, поэтому
отчёт проверок ссылается на место в книге: «стр. 12» → `read#page-12`.
"""

from __future__ import annotations

import base64
import html
import json
import re
import struct
from importlib import resources
from pathlib import Path

from lxml import etree

FB = "{http://www.gribuser.ru/xml/fictionbook/2.0}"
HREF = "{http://www.w3.org/1999/xlink}href"
_SAFE_ID = re.compile(r"^[\w.\-]+$")
_PAGE = re.compile(r"^page-(\d+)$")
_SAFE_HREF = re.compile(r"^(#|https?:|mailto:|ftp:)", re.I)
VERSION = "5"  # меняется вместе с разметкой — старые страницы перерисовываются

CSS = """
body { font: 18px/1.55 Georgia, 'PT Serif', serif; max-width: 42em; margin: 2em auto;
  padding: 0 1em; color: #222; background: #fdfcf8; }
nav.top { font: 14px system-ui, sans-serif; color: #777; }
nav.toc { font-size: .95em; border-bottom: 1px solid #ddd; margin-bottom: 2em; }
nav.toc ul { list-style: none; padding-left: 1.2em; } nav.toc > ul { padding-left: 0; }
h1, h2, h3, h4, h5, h6 { line-height: 1.25; } h1.book { text-align: center; }
p { margin: 0; text-indent: 1.5em; } p.subtitle { text-align: center; font-weight: bold;
  margin: 1em 0; text-indent: 0; }
.title p { text-indent: 0; }
.epigraph { margin: 1em 0 1em 40%; font-style: italic; }
blockquote { margin: 1em 2em; }
.author { text-align: right; font-style: italic; text-indent: 0; }
.poem { margin: 1em 2em; } .stanza { margin-bottom: .8em; } .v { text-indent: 0; }
figure { text-align: center; margin: 1em 0; } img { max-width: 100%; height: auto; }
table { border-collapse: collapse; margin: 1em auto; font-size: .9em; }
/* широкая таблица прокручивается в своей рамке: иначе телефон уменьшает всю страницу */
table { display: block; width: fit-content; max-width: 100%; overflow-x: auto; }
body { overflow-wrap: break-word; }
td, th { border: 1px solid #bbb; padding: .2em .5em; vertical-align: top; }
a.note { text-decoration: none; } a.note sup { font-size: .75em; }
.notes { margin-top: 3em; border-top: 1px solid #ccc; font-size: .9em; }
.notes section { margin: .6em 0; } .notes .label { font-weight: bold; }
:target { background: #fff3b0; }
.annotation { font-style: italic; margin: 1em 0 2em; }
.cover { text-align: center; }
.cover img { max-height: 70vh; }
"""

# Книга рядом с PDF (`reader_pdf.js`): текст слева, страницы справа; на узком экране — снизу.
PDF_CSS = """
#pdfbtn { font: inherit; color: #06c; background: none; border: 0; padding: 0;
  cursor: pointer; text-decoration: underline; }
#pdf { display: none; }
body.split { margin: 2em calc(50vw + 1em) 2em max(1em, calc(25vw - 21em)); }
body.split #pdf { display: block; position: fixed; top: 0; right: 0; width: 50vw;
  height: 100vh; overflow-y: auto; background: #e9e7e2; border-left: 1px solid #ccc; }
.pg { position: relative; background: #fff; margin: 8px; box-shadow: 0 1px 3px #0003;
  cursor: crosshair; }
.pg img { display: block; width: 100%; height: 100%; }
.pg .pn { position: absolute; top: 3px; right: 6px; font: 12px system-ui, sans-serif;
  color: #999; }
.hl { position: absolute; background: #ffd40040; outline: 1px solid #e0a000a0;
  pointer-events: none; }
.flash { animation: flash 1.5s; }
@keyframes flash { from { background: #fff3b0; } }
@media (max-width: 800px) {
  body.split { margin: 1em 1em 46vh; }
  body.split #pdf { top: auto; bottom: 0; width: 100vw; height: 45vh; border: 0;
    border-top: 1px solid #ccc; }
}
"""
# карта мест грузится вместе с книгой, а не после неё — если PDF рядом был включён
PDF_PRELOAD = """<script>if (localStorage.getItem('pdf2fb2.split') === '1') {
  const l = document.createElement('link'); l.rel = 'preload'; l.as = 'fetch';
  l.href = 'pages.json'; l.crossOrigin = 'anonymous'; document.head.appendChild(l); }</script>"""
PDF_BUTTON = ' · <button id="pdfbtn" type="button">PDF рядом</button>'
PDF_JS = (resources.files("pdf2fb2") / "reader_pdf.js").read_text("utf-8")

# Вычитка (`reader_notes.js`, `notes.py`): замечания человека к месту книги — в сервисе.
NOTES_CSS = """
#notebtn { font: inherit; color: #06c; background: none; border: 0; padding: 0;
  cursor: pointer; text-decoration: underline; }
#rv-bar { display: none; }
body.review { padding-top: 2.4em; }
body.review #rv-bar { display: flex; position: fixed; top: 0; left: 0; right: 0; z-index: 30;
  gap: .45em; align-items: center; padding: .3em .6em; background: #fff;
  border-bottom: 1px solid #ccc; font: 14px system-ui, sans-serif; white-space: nowrap; }
#rv-bar button, #rv-sheet button, #rv-list button { font: inherit; padding: .3em .7em;
  border: 1px solid #bbb; border-radius: 1em; background: #fafafa; color: #222;
  cursor: pointer; }
#rv-bar .rv-seen.on, .rv-pgseen.on { background: #bfe5c0; border-color: #3a3; }
#rv-bar .rv-x { margin-left: auto; }
.rv-in { color: #b80; }
@media (max-width: 500px) { body.review #rv-bar { font-size: 13px; gap: .3em; padding: .3em .4em; }
  #rv-bar button { padding: .3em .5em; } }
.rv-task { color: #777; }
@media (min-width: 801px) {
  body.review.split #pdf { top: 2.4em; height: calc(100vh - 2.4em); } }
mark.rv { background: #ffb6b670; color: inherit; border-bottom: 2px solid #e06060;
  cursor: pointer; }
mark.rv-minor { background: #ffe48a70; border-bottom-color: #d4a800; }
mark.rv-blocker { background: #ff8a8a90; }
.rv-el { box-shadow: -6px 0 0 #e06060; }
#rv-fab { display: none; position: fixed; z-index: 40; font: 15px system-ui, sans-serif;
  padding: .55em 1em; background: #36c; color: #fff; border: 0; border-radius: 1.5em;
  box-shadow: 0 2px 6px #0005; }
#rv-sheet { position: fixed; top: 0; left: 0; right: 0; z-index: 50; max-width: 40em;
  margin: 0 auto; background: #fff; border-bottom: 3px solid #36c; padding: .6em .8em;
  font: 15px system-ui, sans-serif; box-shadow: 0 4px 14px #0004; }
#rv-sheet textarea { width: 100%; box-sizing: border-box; min-height: 4.5em; margin-top: .4em;
  font: 16px system-ui, sans-serif; }
.rv-q { font-size: .9em; max-height: 5.5em; overflow: auto; }
.rv-row { display: flex; gap: .5em; flex-wrap: wrap; margin-top: .45em; align-items: center; }
#rv-sheet button.on { background: #ffe27a; border-color: #d4a800; }
#rv-sheet .rv-save { background: #36c; color: #fff; border-color: #36c; }
.rv-err { color: #c00; font-size: .9em; }
#rv-list { position: fixed; top: 2.4em; right: 0; z-index: 45; width: min(26em, 100vw);
  box-sizing: border-box; max-height: 70vh; overflow: auto; background: #fff;
  border: 1px solid #ccc; box-shadow: 0 4px 14px #0003; padding: .5em .7em;
  font: 14px system-ui, sans-serif; }
#rv-list .rv-close { margin-left: auto; }
.rv-item { padding: .4em 0; border-bottom: 1px solid #eee; cursor: pointer; }
.muted { color: #777; }
.pg .rv-pgseen { display: none; position: absolute; bottom: 4px; right: 6px; z-index: 2;
  font: 12px system-ui, sans-serif; padding: .25em .7em; border: 1px solid #bbb;
  border-radius: 1em; background: #fffe; cursor: pointer; }
body.review .pg .rv-pgseen { display: block; }
body.review .pg.rv-viewed { outline: 3px solid #6c6; }
body.review .pg.rv-task .pn { color: #b80; font-weight: bold; }
mark.rvj { background: #b6d4ff90; color: inherit; border-bottom: 2px dashed #3570d0;
  cursor: pointer; }
mark.rvj-yes { background: #bfe5c070; border-bottom: 2px solid #3a3; }
mark.rvj-no { background: none; border-bottom: 2px dotted #aaa; }
mark.rvj-unsure { background: #ffe0b070; border-bottom-color: #d80; }
.rvj-el { background: #b6d4ff38; box-shadow: inset 4px 0 0 #3570d0; }
.rvj-el.rvj-done { background: none; box-shadow: inset 4px 0 0 #aaa; }
.rv-el.rvj-el { box-shadow: -6px 0 0 #e06060, inset 4px 0 0 #3570d0; }
#rv-sheet.rvj-sheet { border-bottom-color: #3570d0; max-height: 80vh; overflow: auto; }
.rvj-card { border-top: 1px solid #ddd; margin-top: .45em; padding-top: .35em; }
.rvj-card textarea { min-height: 2.4em !important; }
#rv-sheet .rvj-v { padding: .45em 1em; }
#rv-sheet .rvj-v.yes.on { background: #bfe5c0; border-color: #3a3; }
#rv-sheet .rvj-v.no.on { background: #ddd; border-color: #777; }
#rv-sheet .rvj-v.unsure.on { background: #ffe0b0; border-color: #d80; }
#rv-bar .rv-judge { border-color: #3570d0; color: #3570d0; }
.rvj-mk { display: inline-block; width: 1em; color: #3570d0; }
.rvj-mk.yes { color: #3a3; } .rvj-mk.no { color: #999; } .rvj-mk.unsure { color: #d80; }
"""
NOTES_BUTTON = ' · <button id="notebtn" type="button">вычитка</button>'
NOTES_JS = (resources.files("pdf2fb2") / "reader_notes.js").read_text("utf-8")


def _tag(el) -> str:
    return el.tag[len(FB) :] if isinstance(el.tag, str) and el.tag.startswith(FB) else ""


def _id(el) -> str:
    i = el.get("id")
    return f' id="{html.escape(i)}"' if i else ""


class _Render:
    def __init__(self, images: dict[str, tuple[str, str]], src: dict | None = None) -> None:
        self.images = images  # id binary -> (имя файла, атрибуты размера)
        self.src = src or {}  # элемент FB2 -> номер в pages.json (места на страницах PDF)
        self.out: list[str] = []
        self.toc: list[tuple[int, str, str]] = []  # уровень, якорь, заголовок
        self.refs: dict[str, str] = {}  # id сноски -> якорь первой ссылки на неё
        self.n_sections = 0

    def w(self, s: str) -> None:
        self.out.append(s)

    def ds(self, el) -> str:
        """Атрибут `data-s`: по нему просмотр рядом с PDF находит места элемента в PDF."""
        i = self.src.get(el)
        return f' data-s="{i}"' if i is not None else ""

    # --- строчные ---

    def text(self, s: str | None) -> None:
        if s:
            self.w(html.escape(s))

    def inline(self, el) -> None:
        self.text(el.text)
        for c in el:
            self.inline_el(c)
            self.text(c.tail)

    def inline_el(self, el) -> None:
        t = _tag(el)
        simple = {"strong": "strong", "emphasis": "em", "sup": "sup", "sub": "sub",
                  "code": "code", "strikethrough": "s"}  # fmt: skip
        if t in simple:
            self.w(f"<{simple[t]}>")
            self.inline(el)
            self.w(f"</{simple[t]}>")
        elif t == "a":
            href = el.get(HREF) or ""
            if el.get("type") == "note" and href.startswith("#"):
                nid = href[1:]
                ref = f"ref-{nid}"
                attr = "" if nid in self.refs else f' id="{html.escape(ref)}"'
                self.refs.setdefault(nid, ref)
                self.w(f'<a class="note" href="#{html.escape(nid)}"{attr}><sup>')
                self.inline(el)
                self.w("</sup></a>")
            elif _SAFE_HREF.match(href):
                self.w(f'<a href="{html.escape(href)}">')
                self.inline(el)
                self.w("</a>")
            else:  # javascript: и прочие схемы из PDF — только текст
                self.inline(el)
        elif t == "image":
            self.img(el, inline=True)
        else:  # неизвестное — только текст
            self.inline(el)

    def img(self, el, inline: bool = False) -> None:
        bid = (el.get(HREF) or "").lstrip("#")
        if bid not in self.images:
            return
        src, size = self.images[bid]
        alt = html.escape(el.get("alt") or el.get("title") or "")
        # размер известен заранее: ленивые картинки не сдвигают текст после перехода к якорю
        tag = f'<img src="img/{html.escape(src)}"{size} alt="{alt}" loading="lazy">'
        if inline:
            self.w(tag)
        else:
            cap = el.get("title")
            cap = f"<figcaption>{html.escape(cap)}</figcaption>" if cap else ""
            self.w(f"<figure{_id(el)}{self.ds(el)}>{tag}{cap}</figure>\n")

    # --- блоки ---

    def p(self, el, cls: str = "") -> None:
        c = f' class="{cls}"' if cls else ""
        self.w(f"<p{_id(el)}{c}{self.ds(el)}>")
        self.inline(el)
        self.w("</p>\n")

    def block(self, el, depth: int) -> None:
        t = _tag(el)
        if t == "p":
            self.p(el)
        elif t == "subtitle":
            self.p(el, "subtitle")
        elif t == "text-author":
            self.p(el, "author")
        elif t == "empty-line":
            self.w("<br>\n")
        elif t == "image":
            self.img(el)
        elif t == "table":
            self.w(f"<table{_id(el)}{self.ds(el)}>\n")
            for tr in el:
                self.w("<tr>")
                for td in tr:
                    tag = "th" if _tag(td) == "th" else "td"
                    span = "".join(
                        f' {k}="{html.escape(td.get(k))}"'
                        for k in ("colspan", "rowspan")
                        if td.get(k)
                    )
                    self.w(f"<{tag}{span}>")
                    self.inline(td)
                    self.w(f"</{tag}>")
                self.w("</tr>\n")
            self.w("</table>\n")
        elif t == "cite":
            self.w(f"<blockquote{_id(el)}{self.ds(el)}>\n")
            for c in el:
                self.block(c, depth)
            self.w("</blockquote>\n")
        elif t == "epigraph":
            self.w(f'<div class="epigraph"{_id(el)}>\n')
            for c in el:
                self.block(c, depth)
            self.w("</div>\n")
        elif t == "poem":
            self.w(f'<div class="poem"{_id(el)}{self.ds(el)}>\n')
            for c in el:
                self.block(c, depth)
            self.w("</div>\n")
        elif t == "stanza":
            self.w('<div class="stanza">\n')
            for c in el:
                self.block(c, depth)
            self.w("</div>\n")
        elif t == "v":
            self.p(el, "v")
        elif t == "title":
            self.title(el, depth, None)
        elif t == "section":
            self.section(el, depth + 1)

    def title(self, el, depth: int, anchor: str | None) -> None:
        h = min(depth + 1, 6)
        a = f' id="{html.escape(anchor)}"' if anchor else ""
        a += next((self.ds(p) for p in el if p in self.src), "")
        self.w(f'<h{h} class="title"{a}>')
        parts = []
        for p in el:
            if _tag(p) == "p":
                start = len(self.out)
                if p.get("id"):  # якорь страницы внутри заголовка
                    self.w(f'<span id="{html.escape(p.get("id"))}"></span>')
                self.inline(p)
                parts.append("".join(self.out[start:]))
                del self.out[start:]
        self.w("<br>".join(parts))
        self.w(f"</h{h}>\n")
        if anchor:
            lines = (" ".join("".join(p.itertext()).split()) for p in el if _tag(p) == "p")
            self.toc.append((depth, anchor, " ".join(x for x in lines if x)))

    def section(self, el, depth: int) -> None:
        self.n_sections += 1
        anchor = el.get("id") or f"s-{self.n_sections}"
        self.w(f'<section id="{html.escape(anchor)}">\n')
        for c in el:
            if _tag(c) == "title":
                self.title(c, depth, anchor)
            else:
                self.block(c, depth)
        self.w("</section>\n")

    def notes(self, body) -> None:
        self.w('<div class="notes">\n')
        for c in body:
            t = _tag(c)
            if t == "title":
                self.w("<h2>")
                self.w(html.escape(" ".join("".join(c.itertext()).split())))
                self.w("</h2>\n")
            elif t == "section":
                nid = c.get("id") or ""
                self.w(f'<section id="{html.escape(nid)}">')
                label: str | None = ""
                for x in c:
                    if _tag(x) == "title":
                        label = " ".join("".join(x.itertext()).split())
                        continue
                    if label is not None:
                        back = self.refs.get(nid)
                        lab = html.escape(label)
                        lab = f'<a href="#{html.escape(back)}">{lab}</a>' if back else lab
                        self.w(f'<span class="label">{lab}</span> ')
                        label = None
                    self.block(x, 1)
                self.w("</section>\n")
        self.w("</div>\n")


def _ext(content_type: str) -> str:
    return {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif"}.get(content_type, "")


def _size(data: bytes) -> str:
    """Атрибуты width/height картинки (PNG — по заголовку, прочее — через PyMuPDF)."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
        else:
            import pymupdf

            pix = pymupdf.Pixmap(data)
            w, h = pix.width, pix.height
    except Exception:  # noqa: BLE001 — нет размера, картинка всё равно покажется
        return ""
    return f' width="{w}" height="{h}"'


def render(fb2: Path, out_dir: Path, pages: dict | None = None) -> None:
    """FB2 → `out_dir/index.html`, картинки — `out_dir/img/`, якоря — `out_dir/ids.json`.

    `pages` — карта «элемент → места в PDF» (`pdfview.source_map`) или хотя бы размеры
    страниц (`{"pages": [...]}`): тогда в `out_dir/pages.json` — данные для просмотра рядом с
    PDF, а элементы с местами в PDF получают `data-s` — номер в `pages.json`."""
    tree = etree.parse(str(fb2), etree.XMLParser(huge_tree=True))
    root = tree.getroot()
    src: dict = {}
    rects: list = []
    if pages:
        want = dict(pages.get("els") or [])
        for el in root.iter(f"{FB}*"):
            r = want.get(tree.getpath(el)) if want else None
            if r is not None:
                src[el] = len(rects)
                rects.append(r)
    img_dir = out_dir / "img"
    img_dir.mkdir(parents=True, exist_ok=True)
    images: dict[str, str] = {}
    for b in root.findall(f"{FB}binary"):
        bid = b.get("id") or ""
        if not _SAFE_ID.match(bid):
            continue
        name = bid if Path(bid).suffix else bid + _ext(b.get("content-type") or "")
        data = base64.b64decode(b.text or "")
        (img_dir / name).write_bytes(data)
        images[bid] = (name, _size(data))

    r = _Render(images, src)
    ti = root.find(f"{FB}description/{FB}title-info")
    book_title = ""
    authors: list[str] = []
    if ti is not None:
        book_title = ti.findtext(f"{FB}book-title") or ""
        for a in ti.findall(f"{FB}author"):
            parts = [
                a.findtext(f"{FB}{k}") or "" for k in ("first-name", "middle-name", "last-name")
            ]
            name = " ".join(p for p in parts if p) or a.findtext(f"{FB}nickname") or ""
            if name:
                authors.append(name)
        cover = ti.find(f"{FB}coverpage/{FB}image")
        if cover is not None:
            r.w('<div class="cover">')
            r.img(cover)
            r.w("</div>\n")
        ann = ti.find(f"{FB}annotation")
        if ann is not None:
            r.w('<div class="annotation">\n')
            for c in ann:
                r.block(c, 1)
            r.w("</div>\n")

    bodies = root.findall(f"{FB}body")
    notes = [b for b in bodies if b.get("name") == "notes"]
    for body in bodies:
        if body in notes:
            continue
        for c in body:
            r.section(c, 1) if _tag(c) == "section" else r.block(c, 0)
    main = "".join(r.out)
    r.out = []
    for body in notes:
        r.notes(body)
    main += "".join(r.out)

    toc = ""
    if r.toc:
        items = [
            (d, f'<a href="#{html.escape(a)}">{html.escape(t) or "…"}</a>') for d, a, t in r.toc
        ]
        toc = f'<nav class="toc"><h2>Оглавление</h2>{_nested(items)}</nav>\n'

    e = html.escape
    head = f"""<!DOCTYPE html>
<html lang="{e(ti.findtext(f"{FB}lang") or "ru") if ti is not None else "ru"}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(book_title or "Книга")}</title><style>{CSS}{PDF_CSS if pages else ""}{NOTES_CSS}</style>
{PDF_PRELOAD if pages else ""}</head><body>
<nav class="top"><a href="../../">← все книги</a> · <a href="report">отчёт</a>
 · <a href="fb2">FB2</a>{PDF_BUTTON if pages else ""}{NOTES_BUTTON}</nav>
<h1 class="book">{e(book_title)}</h1>
<p class="author" style="text-align:center">{e(", ".join(authors))}</p>
"""
    # вычитка — раньше PDF рядом: `read?review=1` включает и его, до того как он прочтёт настройку
    tail = f"<script>{NOTES_JS}</script>" + (f"<script>{PDF_JS}</script>" if pages else "")
    (out_dir / "index.html").write_text(head + toc + main + tail + "</body></html>\n", "utf-8")
    if pages:
        (out_dir / "pages.json").write_text(
            json.dumps({"pages": pages.get("pages") or [], "els": rects}), "utf-8"
        )
    ids = sorted(set(tree.xpath("//@id")))
    (out_dir / "ids.json").write_text(json.dumps({"version": VERSION, "ids": ids}), "utf-8")


def page_target(page: int, ids: set[str]) -> str | None:
    """Якорь для «стр. N»: своя страница, иначе ближайшая до неё (абзац начался раньше),
    иначе ближайшая после."""
    pages = sorted(int(m[1]) for i in ids if (m := _PAGE.match(i)))
    if not pages:
        return None
    before = [p for p in pages if p <= page]
    return f"page-{before[-1] if before else pages[0]}"


_REF = re.compile(r"стр\. (\d+)|\bp(\d{4})l\d{3}\b|\b([\w\-.]+)\b")


def _linkify(s: str, ids: set[str]) -> str:
    """Экранированный HTML строки отчёта со ссылками на страницы, строки PDF и сноски."""
    out = []
    pos = 0
    for m in _REF.finditer(s):
        target = None
        if m[1]:
            target = page_target(int(m[1]), ids)
        elif m[2]:
            target = page_target(int(m[2]) + 1, ids)
        elif m[3] in ids and not _PAGE.match(m[3]):
            target = m[3]
        if target is None:
            continue
        out.append(html.escape(s[pos : m.start()]))
        out.append(f'<a href="read#{html.escape(target)}">{html.escape(m[0])}</a>')
        pos = m.end()
    out.append(html.escape(s[pos:]))
    return "".join(out)


def _nested(items: list[tuple[int, str]]) -> str:
    """Вложенный список `<ul>` из пар (уровень с 1, HTML пункта); вложенный — внутри `<li>`."""
    out: list[str] = []
    depth = 0
    for level, item in items:
        if level <= depth:
            out.append("</li>")
        while depth > level:
            out.append("</ul></li>")
            depth -= 1
        while depth < level:
            out.append("<ul>" if depth + 1 == level else "<ul><li>")
            depth += 1
        out.append(f"<li>{item}")
    out.append("</li></ul>" * depth)
    return "".join(out)


def _md_inline(s: str, ids: set[str]) -> str:
    parts = re.split(r"\*\*(.+?)\*\*", s)
    return "".join(
        f"<strong>{_linkify(p, ids)}</strong>" if i % 2 else _linkify(p, ids)
        for i, p in enumerate(parts)
    )


def report_html(md: str, ids: set[str], title: str = "") -> str:
    """Отчёт (`Report.markdown()`) → HTML со ссылками на место в книге."""
    body: list[str] = []
    items: list[tuple[int, str]] = []
    for line in md.splitlines() + [""]:
        line = line.rstrip()  # два пробела в конце — перенос строки Markdown
        m = re.match(r"^( *)- (.*)$", line)
        if m:
            items.append((len(m[1]) // 2 + 1, _md_inline(m[2], ids)))
            continue
        cont = re.match(r"^ {2,}(\S.*)$", line)
        if cont and items:  # продолжение пункта: пояснение к проверке
            text = cont[1]
            em = re.fullmatch(r"_(.+)_", text)
            text = f"<em>{_md_inline(em[1], ids)}</em>" if em else _md_inline(text, ids)
            level, item = items[-1]
            items[-1] = (level, f"{item}<br>{text}")
            continue
        if items:
            body.append(_nested(items))
            items = []
        if line.startswith("## "):
            body.append(f"<h2>{_md_inline(line[3:], ids)}</h2>")
        elif line.startswith("# "):
            body.append(f"<h1>{_md_inline(line[2:], ids)}</h1>")
        elif line.strip():
            body.append(f"<p>{_md_inline(line, ids)}</p>")
    e = html.escape
    return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Отчёт: {e(title)}</title>
<style>body {{ font: 16px/1.45 system-ui, sans-serif; max-width: 860px; margin: 2em auto;
padding: 0 1em; color: #222; }} li {{ margin: .2em 0; }} nav {{ color: #777; }}</style>
</head><body>
<nav><a href="../../">← все книги</a> · <a href="read">читать</a>
 · <a href="report.md">текстом</a></nav>
<p><strong>{e(title)}</strong></p>
{"".join(body)}
</body></html>
"""
