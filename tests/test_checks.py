from pdf2fb2 import checks
from pdf2fb2.book import Book, Note, NoteRef, Para, Section, Text, para
from pdf2fb2.extract import BODY, DROPPED, Doc, Line, Page, Span, extract


def naive_book(doc):
    """Книга «строка = абзац» — эталонно полная."""
    paras = [para(ln.text, ln.id) for ln in doc.lines if ln.role not in DROPPED]
    return Book("t", "en", sections=[Section(title=[para("Book")], content=paras)])


def status(report, name):
    return next(c for c in report.checks if c.name == name).status


def test_complete_book_is_green(book_pdf):
    doc = extract(book_pdf)
    r = checks.run(doc, naive_book(doc))
    assert r.status == checks.OK, r.markdown()
    assert r.metrics["coverage"] == 1.0


def test_missing_line_fails(book_pdf):
    doc = extract(book_pdf)
    book = naive_book(doc)
    del book.sections[0].content[40]
    r = checks.run(doc, book)
    assert status(r, "происхождение") == checks.FAIL
    assert status(r, "покрытие слов") in (checks.WARN, checks.FAIL)
    assert r.status == checks.FAIL


def test_duplicate_fails(book_pdf):
    doc = extract(book_pdf)
    book = naive_book(doc)
    book.sections[0].content.append(book.sections[0].content[5])
    r = checks.run(doc, book)
    assert status(r, "происхождение") == checks.FAIL
    assert r.metrics["extra"] > 0


def test_extra_dropped_is_reported(book_pdf):
    doc = extract(book_pdf)
    book = naive_book(doc)
    gone = book.sections[0].content.pop(0)
    r = checks.run(doc, book, extra_dropped={gone.sources[0]: "печатное оглавление"})
    assert r.status == checks.OK, r.markdown()
    assert "печатное оглавление: 1" in r.markdown()


def _doc(*texts):
    lines = [
        Line(f"p0000l{i:03d}", 0, 0, (0, i * 10, 100, i * 10 + 9), [Span(t, "f", 10, 0, 0, 100, 9)])
        for i, t in enumerate(texts)
    ]
    return Doc("x.pdf", [Page(0, 100, 100)], lines, [], {})


def test_hyphenation_both_ways():
    doc = _doc("это вооб-", "ще и по-", "видимому так")
    ids = [ln.id for ln in doc.lines]
    book = Book("t", "ru", sections=[Section(content=[para("это вообще и по-видимому так", *ids)])])
    r = checks.run(doc, book)
    assert r.metrics["coverage"] == 1.0, r.markdown()
    assert r.status == checks.OK


def test_structure_against_source():
    doc = _doc("a")
    structure = {
        "source": "закладки",
        "why": "закладки PDF",
        "expected": [(1, "Глава 1"), (2, "Итоги"), (1, "Глава 2")],
    }
    secs = [
        Section(title=[para("Глава 1. Начало")], content=[para("a", "p0000l000")]),
        Section(title=[para("Глава 2")], content=[]),
    ]
    r = checks.run(doc, Book("t", "ru", sections=secs), structure=structure)
    c = next(c for c in r.checks if c.name == "структура")
    assert c.status == checks.FAIL  # 1 из 3 пропал — больше 10%
    assert "источник — закладки PDF" in c.summary
    assert any("Итоги" in d for d in c.details)
    assert any("пустой раздел: «Глава 2»" in d for d in c.details)
    # скелет — в конце отчёта, со страницей и объёмом
    md = r.markdown()
    assert "## Скелет книги" in md
    assert "- Глава 1. Начало (стр. 1, 1 зн.)" in md


def test_notes_integrity():
    doc = _doc("текст", "сноска")
    body = Para([Text("текст"), NoteRef("n1", "1"), NoteRef("n9", "9")], ["p0000l000"])
    book = Book(
        "t",
        "ru",
        sections=[Section(content=[body])],
        notes=[Note("n1", "1", [para("сноска", "p0000l001")]), Note("n2", "2", [para("x")])],
    )
    c = checks.check_notes(book)
    assert c.status == checks.FAIL
    assert "ссылка без сноски: n9" in c.details and "сноска без ссылки: n2" in c.details
    # метка сноски — не слово источника, лишним текстом не считается
    r = checks.run(doc, book)
    assert r.metrics["coverage"] == 1.0


def test_body_role_constant():
    assert BODY not in DROPPED


def test_hyphenation_not_greedy():
    # «воз-|можно» не должен забрать слитное «возможно», принадлежащее «не-|возможно»
    doc = _doc("это не-", "возможно, но воз-", "можно")
    ids = [ln.id for ln in doc.lines]
    book = Book("t", "ru", sections=[Section(content=[para("это не-возможно, но возможно", *ids)])])
    assert checks.run(doc, book).metrics["coverage"] == 1.0


def test_report_explains_every_check(book_pdf):
    """Каждая проверка отчёта — с пояснением; в конце — чего отчёт не проверяет."""
    import re
    from pathlib import Path

    doc = extract(book_pdf)
    r = checks.run(doc, naive_book(doc), extra_dropped={doc.lines[0].id: "x"})
    md = r.markdown()
    for c in r.checks:
        assert c.name in checks.EXPLAIN, c.name
        assert checks.EXPLAIN[c.name] in md
    assert "## Чего отчёт не проверяет" in md and "Порядок чтения" in md
    # проверки, которые добавляют этапы конвейера, тоже объяснены
    src = (Path(checks.__file__).parent / "pipeline.py").read_text(encoding="utf-8")
    for name in re.findall(r'checks\.Check\(\s*"([^"]+)"', src):
        assert name in checks.EXPLAIN, name
