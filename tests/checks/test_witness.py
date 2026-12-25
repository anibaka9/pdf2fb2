"""Свидетели (этап 20, шаг 4): проверки с правдой не от извлечения."""

from __future__ import annotations

import pymupdf
import pytest
from conftest import body_lines

from pdf2fb2.checks import report as checks
from pdf2fb2.checks import witness
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.book import Book, Section, para
from pdf2fb2.model.ir import BODY, DROPPED, HEADER


def block_book(doc):
    groups: dict = {}
    for ln in doc.lines:
        if ln.role not in DROPPED:
            groups.setdefault((ln.page, ln.block), []).append(ln)
    paras = [para(" ".join(x.text for x in g), *[x.id for x in g]) for g in groups.values()]
    return Book("t", "en", sections=[Section(title=[para("Book")], content=paras)])


def test_symbols_private_use_and_fffd():
    clean = Book("t", "ru", sections=[Section(content=[para("обычный текст " * 50, "p0000l000")])])
    assert witness.check_symbols(clean).status == checks.OK
    digits = "".join(chr(0xF630 + int(d)) for d in "1903")
    bad = [para(f"год {digits}, стр. \ufffd{i}", f"p{i:04d}l000") for i in range(10)]
    c = witness.check_symbols(Book("t", "ru", sections=[Section(content=bad)]))
    assert c.status == checks.WARN
    assert c.numbers["pua"] == 40 and c.numbers["fffd"] == 10
    assert "стр. 1, 2, 3" in c.details[0]


def test_symbols_diacritic_apart():
    text = "Festschrift f¨ur Ив´анов " * 40
    c = witness.check_symbols(Book("t", "ru", sections=[Section(content=[para(text, "p0000l0")])]))
    assert c.numbers["diacritics"] == 80 and c.status == checks.WARN


def test_running_lines_without_roles(book_pdf):
    """Колонтитул находится заново, даже если извлечение не сочло его колонтитулом."""
    doc = extract(book_pdf)
    assert "running head" in witness.running_lines(doc)
    assert witness.check_running(doc, block_book(doc)).status == checks.OK
    for ln in doc.lines:  # извлечение колонтитул «не узнало»
        if ln.role == HEADER:
            ln.role = BODY
    c = witness.check_running(doc, block_book(doc))
    assert c.status == checks.WARN and c.numbers["leaked"] == 9, c
    assert "Running Head" in c.details[0]


def test_fragments_count_short_and_line_paragraphs():
    long = "Это обычный абзац текста, который кончается точкой, как положено."
    ok = [para(long, f"p0000l{i:03d}") for i in range(100)]
    assert witness.check_fragments(Book("t", "ru", sections=[Section(content=ok)])).status == "ok"
    bits = [para("строка текста без точки", f"p0000l{i:03d}") for i in range(100)]
    c = witness.check_fragments(Book("t", "ru", sections=[Section(content=bits)]))
    assert c.status == checks.WARN and c.numbers["line_paras"] == 99


@pytest.fixture
def invisible_pdf(tmp_path):
    """Картинка страниц — один текст, а невидимый слой (как у чужого OCR) — другой."""
    doc = pymupdf.open()
    for i in range(4):
        pg = doc.new_page(width=420, height=600)
        y = 80
        for t in body_lines(i, 20):
            pg.insert_text((40, y), t, fontsize=11, fontname="tiro")
            y += 16
    doc.save(tmp_path / "clean.pdf")
    bad = pymupdf.open()
    for i in range(4):
        pg = bad.new_page(width=420, height=600)
        y = 80
        for k, t in enumerate(body_lines(i, 20)):
            pg.insert_text((40, y), t, fontsize=11, fontname="tiro")
            # слой: в каждой второй строке слова испорчены, на картинке их нет
            wrong = " ".join(w[::-1] if k % 2 else w for w in t.split())
            pg.insert_text((40, y), wrong, fontsize=11, fontname="tiro", render_mode=3)
            y += 16
    bad.save(tmp_path / "bad.pdf")
    return tmp_path / "clean.pdf", tmp_path / "bad.pdf"


@pytest.mark.tesseract
def test_image_witness_sees_bad_layer(invisible_pdf, tmp_path):
    clean, bad = invisible_pdf
    doc = extract(clean)
    c = witness.check_image(doc, block_book(doc), clean, tmp_path / "c1")
    assert c.status == checks.OK and c.numbers["pages"] == 4, c
    assert c.numbers["recall"] > 0.9
    # невидимый слой испорчен: книга собрана из него, извлечение и покрытие довольны
    doc = extract(bad)
    doc.lines = [ln for ln in doc.lines if ln.spans[0].text and not _visible_dup(doc, ln)]
    book = block_book(doc)
    assert checks.check_provenance(doc, book, {}).status == checks.OK
    c = witness.check_image(doc, book, bad, tmp_path / "c2")
    assert c.status == checks.WARN and c.numbers["bad_pages"] >= 2, c
    assert (tmp_path / "c2").exists()  # распознавание в кэше


def _visible_dup(doc, ln) -> bool:
    """Из двух слоёв (видимый и невидимый) оставить невидимый — как у скана с чужим OCR."""
    twins = [x for x in doc.lines if x.page == ln.page and abs(x.bbox[1] - ln.bbox[1]) < 1]
    return len(twins) > 1 and ln is twins[0]
