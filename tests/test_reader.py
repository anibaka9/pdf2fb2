"""Просмотр в браузере: якоря страниц в FB2, FB2 → HTML, отчёт со ссылками."""

from lxml import html
from test_fb2 import PNG, sample_book

from pdf2fb2.book import Binary, Book, Image, Note, NoteRef, Para, Section, Text, para
from pdf2fb2.fb2 import validate, write
from pdf2fb2.reader import page_target, render, report_html


def paged_book() -> Book:
    return Book(
        title="Книга <с> «кавычками»",
        lang="ru",
        binaries=[Binary("img1.png", "image/png", PNG)],
        sections=[
            Section(
                title=[para("Глава 1", "p0000l001")],
                content=[
                    para("Первый абзац.", "p0000l002", "p0000l003"),
                    # абзац переходит на стр. 2; своих абзацев на стр. 2 нет
                    Para([Text("Длинный абзац"), NoteRef("n1_1", "1")], ["p0000l004", "p0001l001"]),
                    Image("img1.png", "рисунок", sources=["img:p2:100"]),
                    para("Ещё на стр. 3.", "p0002l005"),
                    Section(title=[para("1.1", "p0004l001")], content=[para("вложенный")]),
                ],
            ),
        ],
        notes=[Note("n1_1", "1", [para("Текст сноски.", "p0000l040")])],
    )


def test_page_anchors_in_fb2(tmp_path):
    out = tmp_path / "b.fb2"
    tree = write(paged_book(), out)
    assert validate(out) == []
    ids = tree.xpath("//@id")
    # первый элемент каждой страницы — с якорем; стр. 2 своего элемента не начинает
    assert [i for i in ids if i.startswith("page-")] == ["page-1", "page-3", "page-5"]
    # заголовок главы — первый элемент стр. 1
    t = tree.xpath("//*[@id='page-1']")[0]
    assert t.text == "Глава 1"
    # образец без страниц тоже валиден (якоря не мешают схеме)
    write(sample_book(), tmp_path / "s.fb2")
    assert validate(tmp_path / "s.fb2") == []


def test_render_html(tmp_path):
    fb2 = tmp_path / "b.fb2"
    write(paged_book(), fb2)
    out = tmp_path / "read"
    render(fb2, out)
    page = (out / "index.html").read_text("utf-8")
    doc = html.fromstring(page)
    assert doc.findtext(".//title") == "Книга <с> «кавычками»"
    assert "<с>" not in page  # экранировано
    # оглавление со вложенностью
    toc = [(a.text, a.get("href")) for a in doc.xpath("//nav[@class='toc']//a")]
    assert toc == [("Глава 1", "#s-1"), ("1.1", "#s-3")]
    assert doc.xpath("//nav[@class='toc']/ul/li/ul/li/a")[0].text == "1.1"
    # якоря страниц переходят в HTML
    assert doc.xpath("//*[@id='page-3']")[0].tag == "figure"
    assert doc.xpath("//*[@id='page-1']")  # внутри заголовка
    # сноска: ссылка туда и обратно
    ref = doc.xpath("//a[@class='note']")[0]
    assert ref.get("href") == "#n1_1" and ref.get("id") == "ref-n1_1"
    note = doc.xpath("//div[@class='notes']//section[@id='n1_1']")[0]
    assert note.xpath(".//a/@href") == ["#ref-n1_1"]
    assert "Текст сноски." in note.text_content()
    # картинка — отдельным файлом
    assert doc.xpath("//img/@src") == ["img/img1.png"]
    assert doc.xpath("//img/@width") == ["1"] and doc.xpath("//img/@height") == ["1"]
    assert (out / "img" / "img1.png").read_bytes() == PNG
    # без карты мест — только вычитка, без «PDF рядом»
    assert page.count("<script") == 1 and 'id="notebtn"' in page and "pdfbtn" not in page


def test_render_sample(tmp_path):
    """Все виды блоков образца FB2 доходят до HTML."""
    fb2 = tmp_path / "s.fb2"
    write(sample_book(), fb2)
    render(fb2, tmp_path / "r")
    doc = html.fromstring((tmp_path / "r" / "index.html").read_text("utf-8"))
    text = doc.text_content()
    for s in ("Эпиграф", "цитата", "подпись", "строка 2", "вложенный", "абзац после подсекции"):
        assert s in text, s
    assert doc.xpath("//table//th")[0].text == "a"
    assert doc.xpath("//sup[text()='2']")
    assert doc.xpath("//div[@class='cover']//img")


def test_page_target():
    ids = {"page-1", "page-3", "page-5", "n1"}
    assert page_target(1, ids) == "page-1"
    assert page_target(2, ids) == "page-1"  # абзац со стр. 1 продолжается на стр. 2
    assert page_target(4, ids) == "page-3"
    assert page_target(9, ids) == "page-5"
    assert page_target(1, {"page-2"}) == "page-2"
    assert page_target(1, {"n1"}) is None


def test_report_links():
    md = (
        "# Отчёт проверок: ⚠️ warn\n\n"
        "- ⚠️ **покрытие** — 99% букв\n"
        "  - стр. 4: 95.0%\n"
        "- ❌ **происхождение** — пропущено 1\n"
        "  - нет в книге: p0001l007 «x < y»\n"
        "- ⚠️ **сноски** — сносок 1\n"
        "  - сноска без ссылки: n1_1\n"
        "  - стр. 7 без книги\n"
    )
    page = report_html(md, {"page-1", "page-3", "n1_1"}, "Книга")
    doc = html.fromstring(page)
    links = {a.text: a.get("href") for a in doc.xpath("//li//a")}
    assert links == {"стр. 4": "read#page-3", "p0001l007": "read#page-1", "n1_1": "read#n1_1",
                     "стр. 7": "read#page-3"}  # fmt: skip
    assert doc.xpath("//h1")[0].text.startswith("Отчёт")
    assert doc.xpath("//li/strong")[0].text == "покрытие"
    assert len(doc.xpath("//li/ul/li")) == 4
    assert "x &lt; y" in page


def test_report_html_with_explanations(book_pdf):
    """Настоящий отчёт: пояснения под проверками не рвут список, «## …» — заголовок."""
    from pdf2fb2 import checks
    from pdf2fb2.book import Book, Section
    from pdf2fb2.extract import extract

    doc = extract(book_pdf)
    book = Book("t", "en", sections=[Section(content=[para("x", doc.lines[0].id)])])
    md = checks.run(doc, book).markdown()
    page = html.fromstring(report_html(md, {"page-1"}, "Книга"))
    top = page.xpath("/html/body/ul[1]/li")
    assert len(top) == len(checks.run(doc, book).checks)
    assert all(li.xpath(".//em") for li in top)
    assert page.xpath("//h2")[0].text == "Чего отчёт не проверяет"
    assert len(page.xpath("/html/body/ul[2]/li")) == len(checks.NOT_CHECKED)


def test_unsafe_links_are_text(tmp_path):
    from pdf2fb2.book import Link

    book = Book("t", "en", sections=[Section(content=[Para([
        Link("javascript:alert(1)", [Text("злая")]), Text(" "),
        Link("https://example.org", [Text("добрая")]),
    ])])])  # fmt: skip
    write(book, tmp_path / "b.fb2")
    render(tmp_path / "b.fb2", tmp_path / "out")
    page = (tmp_path / "out" / "index.html").read_text("utf-8")
    assert "javascript:" not in page and "злая" in page
    assert 'href="https://example.org"' in page
