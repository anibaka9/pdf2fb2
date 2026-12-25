"""Структура книги (`headings`): откуда главы — закладки, печатное оглавление, оформление."""

from __future__ import annotations

from pathlib import Path

import pymupdf
from conftest import body_lines

from pdf2fb2.build.headings import fix_levels
from pdf2fb2.build.rules import Item, build
from pdf2fb2.checks import report as checks
from pdf2fb2.checks.outline import compare, from_book
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.book import Para, Text


def _titles(book) -> list[tuple[int, str]]:
    return [(e.level, e.title) for e in from_book(book)]


def _page(doc, heading: str | None, seed: int, number: int | None, size: float = 14):
    pg = doc.new_page(width=420, height=600)
    y = 60
    if heading:
        pg.insert_text((40, y), heading, fontsize=size, fontname="tibo")
        y += 30
    for t in body_lines(seed, 20):
        pg.insert_text((40, y), t, fontsize=10, fontname="tiro")
        y += 14
    if number is not None:
        pg.insert_text((200, 570), str(number), fontsize=9, fontname="tiro")
    return pg


CHAPTERS = ["Introduction", "First Steps", "Further Steps", "Appendix"]


def _contents_pdf(tmp_path: Path, bookmarks: list | None, shift: int | None = None) -> Path:
    """Стр. 1 — печатное оглавление с точками; главы на стр. 2, 3, 5, 6 (печатные номера
    совпадают с номерами страниц PDF); стр. 4 — продолжение без заголовка. `shift` — номера
    в оглавлении сдвинуты (отдельный оттиск из сборника), а на страницах номеров нет."""
    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Contents", fontsize=16, fontname="tibo")
    y = 100
    for title, page in zip(CHAPTERS, (2, 3, 5, 6), strict=True):
        pg.insert_text((40, y), title + " " + "." * 40, fontsize=10, fontname="tiro")
        pg.insert_text((360, y), str(page + (shift or 0)), fontsize=10, fontname="tiro")
        y += 18
    if shift is None:
        pg.insert_text((200, 570), "1", fontsize=9, fontname="tiro")
    for k, head in enumerate([CHAPTERS[0], CHAPTERS[1], None, CHAPTERS[2], CHAPTERS[3]]):
        _page(doc, head, k + 1, k + 2 if shift is None else None)
    if bookmarks is not None:
        doc.set_toc(bookmarks)
    path = tmp_path / "contents.pdf"
    doc.save(path)
    return path


def _convert(pdf: Path):
    doc = extract(pdf, layout=False)
    built = build(doc, pdf)
    report = checks.run(doc, built.book, extra_dropped=built.dropped, structure=built.structure)
    return built, report


def test_printed_contents_beats_junk_bookmarks(tmp_path):
    # закладки — мусор издателя (обложка, реклама): с печатным оглавлением не сходятся
    pdf = _contents_pdf(tmp_path, [[1, "Cover", 1], [1, "Advert", 4]])
    built, report = _convert(pdf)
    assert built.structure["source"] == "печатное оглавление"
    assert [t for _, t in _titles(built.book)] == CHAPTERS
    # строки оглавления ушли из текста с причиной; полнота их учитывает
    assert "печатное оглавление (заменено навигацией FB2)" in built.dropped.values()
    struct = next(c for c in report.checks if c.name == "структура")
    assert struct.status == checks.OK, report.markdown()
    assert "4/4" in struct.summary
    cov = next(c for c in report.checks if c.name == "покрытие слов")
    assert cov.status == checks.OK, report.markdown()


def test_contents_without_page_numbers(tmp_path):
    """Номеров страниц в PDF нет, номера в оглавлении сдвинуты на 40: сдвиг находится по
    пунктам, найденным в тексте."""
    built, report = _convert(_contents_pdf(tmp_path, None, shift=40))
    assert built.structure["source"] == "печатное оглавление"
    got = from_book(built.book)
    assert [e.title for e in got] == CHAPTERS
    assert [e.page for e in got] == [2, 3, 5, 6]


def test_bookmarks_used_when_they_agree_with_contents(tmp_path):
    marks = [[1, t, p] for t, p in zip(CHAPTERS, (2, 3, 5, 6), strict=True)]
    built, _ = _convert(_contents_pdf(tmp_path, marks))
    assert built.structure["source"] == "закладки"
    assert "сходятся на 100%" in built.structure["why"]
    assert [t for _, t in _titles(built.book)] == CHAPTERS


def test_typographic_headings_by_numbering(tmp_path):
    """Ни закладок, ни оглавления: заголовки по жирному/кеглю, уровни — по номеру."""
    doc = pymupdf.open()
    heads = ["1 Introduction", "2 Method", "2.1 Data", "2.2 Model", "3 Results"]
    for i, h in enumerate(heads):
        _page(doc, h, i, i + 1, size=12)
    pdf = tmp_path / "paper.pdf"
    doc.save(pdf)
    built, _ = _convert(pdf)
    assert built.structure["source"] == "оформление"
    got = _titles(built.book)
    assert [t for _, t in got] == heads, got
    assert [lvl for lvl, _ in got] == [1, 1, 2, 2, 1], got


def test_table_page_is_not_contents(tmp_path):
    """Таблица «модель … число» похожа на оглавление, но её строки — не оглавление: они
    остаются в тексте (раньше таблицы результатов выбрасывались вместе с данными)."""
    doc = pymupdf.open()
    _page(doc, "1 Introduction", 0, 1, size=12)
    pg = _page(doc, "2 Results", 1, 2, size=12)
    y = 400
    for k, (name, val) in enumerate([("Baseline", "71.3"), ("Ours", "75.0"), ("Ours big", "77.2")]):
        pg.insert_text((40, y + 14 * k), name, fontsize=9, fontname="tiro")
        pg.insert_text((300, y + 14 * k), val, fontsize=9, fontname="tiro")
    pdf = tmp_path / "table.pdf"
    doc.save(pdf)
    built, report = _convert(pdf)
    assert "печатное оглавление (заменено навигацией FB2)" not in built.dropped.values()
    assert report.metrics["coverage"] == 1.0, report.markdown()


def _h(title: str | list[str], level: int) -> Item:
    parts = [title] if isinstance(title, str) else title
    return Item("heading", [], level=level, title=[Para([Text(t)]) for t in parts])


def _text(it: Item) -> str:
    return " ".join(t.text for p in it.title for t in p.inlines)


def test_label_heading_merges_with_title():
    items = [_h("Глава 1", 1), _h("Экскурс в историю", 1), Item("para")]
    out = fix_levels(items, _text)
    assert [(_text(i), i.level) for i in out if i.kind == "heading"] == [
        ("Глава 1 Экскурс в историю", 1)
    ]
    assert len(out[0].title) == 2  # два абзаца заголовка: метка и название


def test_parts_nest_flat_chapters():
    """Закладки плоские: «Часть I» и «Глава 1» одного уровня — главы уходят внутрь части
    до следующей части; приложения — снова наверх."""
    names = ["Предисловие", "Часть I. Основы", "Глава 1. A", "Глава 2. B", "Часть II. Дальше"]
    names += ["Глава 3. C", "Приложение A"]
    items = []
    for n in names:
        items += [_h(n, 1), Item("para")]
    out = fix_levels(items, _text)
    got = [(_text(i), i.level) for i in out if i.kind == "heading"]
    assert [lvl for _, lvl in got] == [1, 1, 2, 2, 1, 2, 1], got


def test_typographic_broken_line_merges():
    items = [_h("2. (КЪ ГЛАВѢ", 1), _h("I). ПИСЬМО", 1), Item("para"), _h("ЕГО ВРЕМЯ.", 1)]
    items += [_h("ПРИЛОЖЕНІЯ", 1), Item("para")]
    out = fix_levels(items, _text, typographic=True)
    got = [_text(i) for i in out if i.kind == "heading"]
    assert got == ["2. (КЪ ГЛАВѢ I). ПИСЬМО", "ЕГО ВРЕМЯ.", "ПРИЛОЖЕНІЯ"]


def test_outline_compare():
    from pdf2fb2.checks.outline import Entry

    got = [
        Entry(1, "CHAPTER I. TO DELIVER YOU", 1, 10, 0),
        Entry(1, "junk", 2, 1, 0),
        Entry(2, "1.1 Basics", 3, 10, 0),
    ]
    sc = compare(got, [(1, "Chapter I"), (2, "Basics"), (2, "Missing")])
    assert (sc.matched, sc.expected, sc.found) == (2, 3, 3)
    assert sc.missing == ["Missing"] and sc.extra == ["junk"]
    assert sc.levels == 1.0


def test_word_label_merges_with_title():
    """«Experiment II.» и сразу за ним название — один заголовок (по оформлению)."""
    items = [_h("Experiment II.", 1), _h("Electrification of a Conductor.", 1), Item("para")]
    items += [_h("Theorem I.", 1), Item("para")]
    out = fix_levels(items, _text, typographic=True)
    got = [_text(i) for i in out if i.kind == "heading"]
    assert got == ["Experiment II. Electrification of a Conductor.", "Theorem I."]


def test_bookmark_word_label_finds_bare_number():
    """Закладка «Section I.», а на странице только «I.» — вариант без слова."""
    from pdf2fb2.build.headings import title_variants

    assert "i" in title_variants("Section I.")
    assert "3" in title_variants("Глава 3")
    assert title_variants("Chapter I. Foo") == ("chapter i foo", "foo")


def _typo_pdf(tmp_path: Path) -> Path:
    """Без закладок и оглавления: глава с названием в две строки (вторая со строчной),
    формула капсом, запись каталога — начало крупнее, дальше текст кеглем основного."""
    doc = pymupdf.open()
    for k, (a, b) in enumerate([("On the relations of", "land and people"), ("Second", None)]):
        pg = doc.new_page(width=420, height=600)
        pg.insert_text((60, 60), a, fontsize=14, fontname="tibo")
        y = 80
        if b:
            pg.insert_text((60, y), b, fontsize=14, fontname="tibo")
            y += 20
        y += 10
        for t in body_lines(k, 12):
            pg.insert_text((40, y), t, fontsize=10, fontname="tiro")
            y += 14
        pg.insert_text((150, y + 10), "AB < CD.", fontsize=10, fontname="Symbol")
        y += 40
        big = "Greswell’s Fasti Temporis Catholici."
        pg.insert_text((40, y), big, fontsize=12, fontname="tiro")
        x = 40 + pymupdf.get_text_length(big + " ", "tiro", 12)
        rest = "4 vols. 8vo. £2 net. Tables and Introduction."
        pg.insert_text((x, y), rest, fontsize=10, fontname="tiro")
        y += 20
        for t in body_lines(k + 5, 4):
            pg.insert_text((40, y), t, fontsize=10, fontname="tiro")
            y += 14
    pdf = tmp_path / "typo.pdf"
    doc.save(pdf)
    return pdf


def test_typographic_two_line_title_and_false_headings(tmp_path):
    built, _ = _convert(_typo_pdf(tmp_path))
    assert built.structure["source"] == "оформление"
    got = [t for _, t in _titles(built.book)]
    assert got == ["On the relations of land and people", "Second"], got
