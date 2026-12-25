from conftest import sample_book
from lxml import etree

from pdf2fb2.model.book import (
    Book,
    Section,
)
from pdf2fb2.output.fb2 import FB, build, normalize_section, validate, write


def test_sample_book_is_valid(tmp_path):
    out = tmp_path / "b.fb2"
    write(sample_book(), out)
    assert validate(out) == []
    text = out.read_text("utf-8")
    assert "\x0c" not in text
    assert 'type="note"' in text and 'name="notes"' in text


def test_mixed_section_is_wrapped_preserving_order():
    s = sample_book().sections[0]
    n = normalize_section(s)
    assert all(isinstance(c, Section) for c in n.content)
    assert [c.title[0].inlines[0].text if c.title else None for c in n.content] == [
        None,
        "1.1",
        None,
    ]
    assert n.content[2].content[0].inlines[0].text == "абзац после подсекции"


def test_broken_note_link_is_reported():
    b = sample_book()
    b.notes = []
    errors = validate(build(b))
    assert any("#n1" in e for e in errors)


def test_schema_rejects_garbage():
    root = etree.Element(f"{{{FB}}}FictionBook")
    assert validate(etree.ElementTree(root))


def test_empty_book_is_valid():
    assert validate(build(Book(title="Пусто", lang="en"))) == []
