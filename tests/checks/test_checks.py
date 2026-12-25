from pdf2fb2.checks import report as checks
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.book import Book, Note, NoteRef, Para, Section, Text, para
from pdf2fb2.model.ir import BODY, DROPPED, Doc, Line, Page, Span


def naive_book(doc, by_line: bool = False):
    """Книга «блок PDF = абзац» (или «строка = абзац») — эталонно полная."""
    groups: dict = {}
    for ln in doc.lines:
        if ln.role not in DROPPED:
            groups.setdefault(ln.id if by_line else (ln.page, ln.block), []).append(ln)
    paras = [para(" ".join(x.text for x in g), *[x.id for x in g]) for g in groups.values()]
    return Book("t", "en", sections=[Section(title=[para("Book")], content=paras)])


def status(report, name):
    return next(c for c in report.checks if c.name == name).status


def test_complete_book_is_green(book_pdf):
    doc = extract(book_pdf)
    r = checks.run(doc, naive_book(doc))
    assert r.status == checks.OK, r.markdown()
    assert r.metrics["coverage"] == 1.0


def test_lines_as_paragraphs_are_fragments(book_pdf):
    """Каждая строка — абзац: полнота в порядке, но «обрывки» видят строки абзацами."""
    doc = extract(book_pdf)
    r = checks.run(doc, naive_book(doc, by_line=True))
    assert status(r, "происхождение") == checks.OK
    assert status(r, "обрывки") == checks.WARN, r.markdown()


def test_missing_line_fails(book_pdf):
    doc = extract(book_pdf)
    book = naive_book(doc, by_line=True)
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
    r = checks.run(doc, book, extra_dropped={s: "печатное оглавление" for s in gone.sources})
    assert r.status == checks.OK, r.markdown()
    assert f"печатное оглавление: {len(gone.sources)}" in r.markdown()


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
    src = (Path(checks.__file__).parents[1] / "pipeline.py").read_text(encoding="utf-8")
    for name in re.findall(r'checks\.Check\(\s*"([^"]+)"', src):
        assert name in checks.EXPLAIN, name


def _shape_book(texts, cites=()):
    from pdf2fb2.model.book import Cite

    content = [para(t, f"p0000l{i:03d}") for i, t in enumerate(texts)]
    if cites:
        content.append(Cite([para(t, f"p0001l{i:03d}") for i, t in enumerate(cites)]))
    return Book("t", "en", sections=[Section(title=[para("Book")], content=content)])


FULL = "This is a complete sentence that is long enough to be counted here."


def test_shape_counts_page_marks_and_sup_marks():
    """Абзац, кончающийся меткой страницы оригинала «[241]» или надстрочной цифрой после
    слова, оборван: раньше «]» и цифра считались концом предложения (holdout4, Dent)."""
    from pdf2fb2.model.book import Styled

    texts = [FULL] * 14
    for _ in range(3):
        texts += ["…two prepossessing young ladies of [241]", "appearance and manners. " + FULL]
    # подпись со ссылкой, следующий абзац с прописной, — не обрыв
    texts += ["Figure 3. Problems of research level by year. Data: Epoch AI [14]", FULL]
    book = _shape_book(texts)
    sup = Para(
        [Text("he worked a lot on the second edition of the book"), Styled("sup", [Text("2")])]
    )
    sup.sources = ["p0002l000"]
    book.sections[0].content += [sup] * 3
    c = checks.check_shape(book)
    assert c.numbers["broken_marks"] == 3 and c.numbers["broken_sup"] == 3, c
    assert c.status == checks.WARN  # 6 из 25


def test_shape_reports_cite_paragraphs_separately():
    cites = ["the struggles of the urban poor and the growing anger among the"] * 16 + [FULL] * 8
    c = checks.check_shape(_shape_book([FULL] * 25, cites))
    assert c.numbers["broken"] == 0
    # первый абзац врезки — шапка, он не считается
    assert c.numbers["inner"] == 23 and c.numbers["broken_inner"] > 0.6
    assert c.status == checks.WARN and "во врезках" in c.summary


def test_notes_warns_on_unlinked_sup_marks():
    """0 сносок при надстрочных цифрах после слов — сноски не распознаны (Успенский)."""
    from pdf2fb2.model.book import Styled

    ps = []
    for i in range(6):
        p = Para(
            [Text("secretary of «Kommunist»"), Styled("sup", [Text(str(i + 1))]), Text(" then")]
        )
        p.sources = [f"p0000l{i:03d}"]
        ps.append(p)
    # степень после одной буквы — не метка
    x2 = Para([Text("the square x"), Styled("sup", [Text("2")])], ["p0001l000"])
    book = Book("t", "en", sections=[Section(title=[para("Book")], content=ps + [x2])])
    c = checks.check_notes(book)
    assert c.numbers["sup_marks"] == 6
    assert c.status == checks.WARN and "не распознаны" in c.summary


def test_headers_repeated_leak_warns():
    """Один и тот же колонтитул 5 раз в тексте — ⚠️, даже если это меньше 5% страниц."""
    from pdf2fb2.model.ir import HEADER

    doc = _doc("Access for free at openstax.org", "body text")
    doc.lines[0].role = HEADER
    doc.pages = [Page(i, 100, 100) for i in range(400)]
    # строка на месте колонтитула (та же высота), не выброшенная как колонтитул
    leak = [para("Access for free at openstax.org", "p0000l000") for _ in range(5)]
    book = Book("t", "en", sections=[Section(title=[para("Book")], content=leak)])
    c = checks.check_headers(doc, book)
    assert c.status == checks.WARN and "5 раз" in c.details[0], c
    c = checks.check_headers(doc, Book("t", "en", sections=[Section(content=leak[:4])]))
    assert c.status == checks.OK
    # заголовок раздела с тем же текстом посреди страницы — не колонтитул
    elsewhere = [para("Access for free at openstax.org", "p0000l001") for _ in range(5)]
    c = checks.check_headers(doc, Book("t", "en", sections=[Section(content=elsewhere)]))
    assert c.status == checks.OK, c
