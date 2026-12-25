"""Формулы картинкой и таблицы с линейками: строки уходят в картинку/таблицу с происхождением."""

import pymupdf
import pytest
from conftest import line

from pdf2fb2.build.rules import build
from pdf2fb2.checks import report as checks
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.book import Image, Section, Table, inline_text
from pdf2fb2.output.fb2 import validate, write


@pytest.fixture
def markup_pdf(tmp_path):
    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    y = line(pg, 60, [("The formula below is the main result of this text", 10, 0)], x=52)
    y = line(pg, y, [("and we write it as", 10, 0)], justify=False)
    # выключная формула шрифтом Symbol (греческие буквы) с номером справа
    pg.insert_text((150, y + 10), "a + b = g", fontsize=11, fontname="symb")
    pg.insert_text((340, y + 10), "(1)", fontsize=10, fontname="tiro")
    y = line(pg, y + 34, [("where the letters are the angles of a triangle.", 10, 0)], x=52)
    # таблица 3x3 с линейками
    top, rows, xs = y + 20, ["Name|Value|Unit", "alpha|12|cm", "beta|7|kg"], [60, 160, 260, 360]
    for i, row in enumerate(rows):
        for j, cell in enumerate(row.split("|")):
            pg.insert_text((xs[j] + 5, top + 20 * i + 14), cell, fontsize=10, fontname="tiro")
    for i in range(len(rows) + 1):
        pg.draw_line((xs[0], top + 20 * i), (xs[-1], top + 20 * i))
    for x in xs:
        pg.draw_line((x, top), (x, top + 20 * len(rows)))
    line(pg, top + 90, [("Text after the table ends the page.", 10, 0)], x=52, justify=False)
    path = tmp_path / "markup.pdf"
    doc.save(path)
    return path


def blocks(book, kind):
    out = []

    def walk(s: Section):
        for b in s.content:
            if isinstance(b, Section):
                walk(b)
            elif isinstance(b, kind):
                out.append(b)

    for s in book.sections:
        walk(s)
    return out


@pytest.mark.layout
def test_formula_and_table(markup_pdf, tmp_path):
    doc = extract(markup_pdf)
    built = build(doc, markup_pdf)
    book = built.book
    by_id = {ln.id: ln for ln in doc.lines}
    formulas = [b for b in blocks(book, Image) if b.formula]
    assert len(formulas) == 1
    texts = {by_id[s].text.strip() for s in formulas[0].sources}
    assert "(1)" in texts and any("=" in t for t in texts)
    tables = blocks(book, Table)
    assert len(tables) == 1
    cells = [[inline_text(c.inlines).strip() for c in r] for r in tables[0].rows]
    assert cells == [["Name", "Value", "Unit"], ["alpha", "12", "cm"], ["beta", "7", "kg"]]
    assert all(c.header for c in tables[0].rows[0])
    out = tmp_path / "m.fb2"
    write(book, out)
    assert validate(out) == []
    report = checks.run(doc, book, fb2_path=out, extra_dropped=built.dropped)
    assert report.status == checks.OK, report.markdown()


def test_space_after_note_mark_from_gap():
    """Метка сноски между словами, пробел после неё — только промежутком (23f: старинные цифры
    стали цифрами и метками): слова не слипаются, когда метка становится ссылкой."""
    from collections import Counter

    from pdf2fb2.build.rules import Ctx, _line_inlines
    from pdf2fb2.model.book import NoteRef
    from pdf2fb2.model.ir import Line, Span

    spans = [Span("так", "F", 10, 0, 50, 66, 100), Span("2", "F", 6, 0, 66, 69, 96)]
    ln = Line(
        "p0000l000", 0, 0, (50, 90, 130, 100), [*spans, Span("создается", "F", 10, 0, 72, 120, 100)]
    )
    ctx = Ctx(None, None, 10, Counter(), Counter())
    out = _line_inlines(ln, 0, {"2": "n1"}, ctx)
    assert isinstance(out[1], NoteRef) and inline_text(out) == "так создается"
    # вплотную (знак препинания после метки) — без пробела
    ln.spans[2] = Span(".", "F", 10, 0, 69.5, 72, 100)
    assert inline_text(_line_inlines(ln, 0, {"2": "n1"}, ctx)) == "так."
