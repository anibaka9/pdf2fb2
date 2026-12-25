"""Книга рядом с PDF: карта мест элементов, data-s в HTML, картинки страниц."""

import json

import pymupdf
from conftest import paged_book
from lxml import html

from pdf2fb2.model.ir import Doc, Line, Page
from pdf2fb2.output.fb2 import write
from pdf2fb2.output.pdfview import _rects, render_page, width_bucket
from pdf2fb2.service.reader import render


def _line(lid: str, page: int, box) -> Line:
    return Line(lid, page, 0, box, [])


def _doc() -> Doc:
    lines = [
        _line("p0000l001", 0, (50, 40, 300, 60)),
        _line("p0000l002", 0, (50, 100, 500, 112)),
        _line("p0000l003", 0, (50, 113, 480, 125)),
        _line("p0000l004", 0, (50, 700, 500, 712)),
        _line("p0001l001", 1, (50, 50, 500, 62)),
        _line("p0002l005", 2, (50, 80, 500, 92)),
        _line("p0000l040", 0, (50, 760, 400, 770)),
    ]
    pages = [Page(i, 595, 842) for i in range(5)]
    return Doc("x.pdf", pages, lines, [], {})


def test_rects_merge_columns():
    d = _doc()
    lines = {ln.id: ln for ln in d.lines}
    # две строки подряд в одном столбце — один прямоугольник
    assert _rects(["p0000l002", "p0000l003"], lines, 5) == [[0, 50, 100, 500, 125]]
    # абзац через страницу — по прямоугольнику на страницу; картинка без строк — страница
    assert _rects(["p0000l004", "p0001l001"], lines, 5) == [
        [0, 50, 700, 500, 712],
        [1, 50, 50, 500, 62],
    ]
    assert _rects(["img:p2:100"], lines, 5) == [[2]]
    assert _rects(["img:p9"], lines, 5) == []  # нет такой страницы
    # второй столбец той же страницы не сливается с первым
    lines["a"] = _line("a", 0, (50, 700, 290, 712))
    lines["b"] = _line("b", 0, (310, 60, 550, 72))
    assert len(_rects(["a", "b"], lines, 5)) == 2


def test_map_matches_reader(tmp_path):
    """Элемент с data-s="i" в HTML получает места своих строк PDF."""
    fb2, pj = tmp_path / "b.fb2", tmp_path / "b.pages.json"
    write(paged_book(), fb2, (_doc(), pj))
    m = json.loads(pj.read_text())
    assert m["pages"][0] == [595, 842] and len(m["pages"]) == 5
    out = tmp_path / "read"
    render(fb2, out, m)
    page = (out / "index.html").read_text("utf-8")
    doc = html.fromstring(page)
    els = json.loads((out / "pages.json").read_text())["els"]
    by_text = {
        " ".join(e.text_content().split()): els[int(e.get("data-s"))]
        for e in doc.xpath("//*[@data-s]")
    }
    assert by_text["Первый абзац."] == [[0, 50, 100, 500, 125]]
    assert by_text["Длинный абзац1"] == [[0, 50, 700, 500, 712], [1, 50, 50, 500, 62]]
    assert by_text["Текст сноски."] == [[0, 50, 760, 400, 770]]
    assert by_text["Глава 1"] == [[0, 50, 40, 300, 60]]  # заголовок
    assert doc.xpath("//figure/@data-s")  # картинка — по странице
    assert 'id="pdfbtn"' in page and "<script>" in page
    # без карты — прежняя страница, без кнопки и скрипта
    render(fb2, tmp_path / "plain")
    assert "pdfbtn" not in (tmp_path / "plain" / "index.html").read_text("utf-8")


def test_render_page(tmp_path, book_pdf):
    cache = tmp_path / "pdf"
    p = render_page(book_pdf, 0, 400, cache)
    assert p.suffix == ".png"  # чёрно-белая страница — PNG
    assert pymupdf.Pixmap(str(p)).width == 400
    assert render_page(book_pdf, 0, 400, cache) == p  # из кэша
    assert render_page(book_pdf, 999, 400, cache) is None
    # цветная страница — JPEG
    color = tmp_path / "c.pdf"
    d = pymupdf.open()
    d.new_page().draw_rect(pymupdf.Rect(50, 50, 400, 400), color=(1, 0, 0), fill=(1, 0, 0))
    d.save(color)
    assert render_page(color, 0, 400, cache / "c").suffix == ".jpg"
    assert [width_bucket(w) for w in (100, 401, 1300, 5000)] == [400, 800, 1600, 1600]
