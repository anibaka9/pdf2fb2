from lxml import etree

from pdf2fb2.book import (
    Binary,
    Book,
    Cell,
    Cite,
    Epigraph,
    Image,
    Note,
    NoteRef,
    Para,
    Poem,
    Section,
    Styled,
    Table,
    Text,
    para,
)
from pdf2fb2.fb2 import FB, build, normalize_section, validate, write

# минимальный валидный PNG 1×1
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def sample_book() -> Book:
    return Book(
        title="Тестовая книга",
        lang="ru",
        cover_id="cover.png",
        binaries=[Binary("cover.png", "image/png", PNG)],
        sections=[
            Section(
                title=[para("Глава 1")],
                epigraphs=[Epigraph([para("Эпиграф")], [para("Автор")])],
                content=[
                    Image("cover.png", "рисунок"),
                    Para(
                        [
                            Text("Текст со "),
                            Styled("emphasis", [Text("сноской")]),
                            NoteRef("n1", "1"),
                            Text(" и x"),
                            Styled("sup", [Text("2")]),
                            Text("\x0c."),  # управляющий символ из PDF должен уйти
                        ],
                        ["p1:b1"],
                    ),
                    Table([[Cell([Text("a")], header=True), Cell([Text("b")])]]),
                    Cite([para("цитата")], [para("подпись")]),
                    Poem([[para("строка 1"), para("строка 2")]]),
                    Section(title=[para("1.1")], content=[para("вложенный")]),
                    para("абзац после подсекции"),
                ],
            ),
            Section(title=[para("Пустая глава")]),
        ],
        notes=[Note("n1", "1", [para("Текст сноски")])],
    )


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
