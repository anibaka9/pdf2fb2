"""Утверждения о страницах (`assertions.py`) на синтетическом FB2."""

from __future__ import annotations

import pytest

from pdf2fb2.lab import assertions as A
from pdf2fb2.lab import bench, defects
from pdf2fb2.model.book import Book, Cite, Epigraph, Note, NoteRef, Para, Section, Table, Text, para
from pdf2fb2.model.book import Cell as C
from pdf2fb2.output.fb2 import write


@pytest.fixture
def fb2(tmp_path):
    book = Book(
        title="Проба",
        lang="ru",
        sections=[
            Section(
                title=[para("Глава первая", "p0b0")],
                epigraphs=[Epigraph([para("Всё течёт", "p0b1")], [para("Гераклит", "p0b2")])],
                content=[
                    Para(
                        [Text("Ёжик шёл по лесу и нашёл гриб"), NoteRef("n1", "1"), Text(".")],
                        ["p0b3"],
                    ),
                    para("Колонтитул книги", "p0b4"),
                    Section(
                        title=[para("Раздел второй", "p1b0")],
                        content=[
                            para("Конец фразы на этой", "p1b1"),
                            para("странице продолжается тут.", "p1b2"),
                            Cite([para("Врезка про грибы", "p2b0")], sources=["p2b0"]),
                            Table([[C([Text("ячейка А")]), C([Text("ячейка Б")])]], ["p2b1"]),
                            para("Перенос через стра- ницу и \ue001 знак", "p2b2"),
                            para("x", "p2b3"),
                        ],
                    ),
                ],
            ),
            Section(
                title=[para("Колонтитул книги", "p3b0")],
                content=[para("Последняя глава.", "p3b1")],
            ),
        ],
        notes=[Note("n1", "1", [para("Сноска о грибах.", "p0b9")])],
    )
    path = tmp_path / "book.fb2"
    write(book, path)
    return path


def run(fb2, text: str) -> list[A.Result]:
    parsed = A.parse(text)
    assert not parsed.errors, parsed.errors
    return A.evaluate(fb2, parsed)


def oks(fb2, text: str) -> list[bool]:
    return [r.ok for r in run(fb2, text)]


def test_parse_line_and_errors():
    a = A.parse_line('43 para "а, точнее —" "вызубрить" raw P1  # комментарий # и ещё', 7)
    assert (a.page, a.kind, a.args, a.cls) == ("43", "para", ["а, точнее —", "вызубрить"], "P1")
    assert a.opts == {"raw": "1"} and a.comment == "комментарий # и ещё" and a.line == 7
    assert a.key == '43 para "а, точнее —" "вызубрить" raw P1'
    a = A.parse_line('12-14 heading "Часть \\"I\\"" level=2 under="Глава 1" S4')
    assert a.args == ['Часть "I"'] and a.opts == {"level": "2", "under": "Глава 1"}
    assert A.parse_line("   # только комментарий") is None
    parsed = A.parse(
        '1 present "x"\n2 frobnicate "x" P1\nx present "x" P1\n3 in div "x" P1\n'
        '4 short P2\n5 present "x" Z9\n6 present "y" P1\n7 noheading "❚❘❙" P1\n'
        '8 noheading "❚❘❙" raw P1\n',
        known={"P1"},
    )
    assert len(parsed.items) == 2 and len(parsed.errors) == 7


def test_text_kinds(fb2):
    text = """
    1 present "ежик шел по лесу"                  T1   # ё, регистр
    1 present "гриб."                             T1   # ссылка на сноску не мешает
    * absent "Колонтитул книги"                   T5
    * absent "Колонтитул книги" max=2             T5
    2 para "конец фразы" "продолжается тут"       P1
    1 para "ежик" "гриб"                          P1
    1 para "гриб" "ежик"                          P1
    * before "Глава первая" "Раздел второй"       S4
    * before "Последняя глава" "Ёжик"             S4
    3 present "стра- ницу" raw                    P4
    3 absent "стра- ницу" raw                     P4
    3 present "страницу"                          P4
    1 apart "Ёжик" "Колонтитул книги"              P3
    1 apart "ежик" "гриб"                          P3
    """
    assert oks(fb2, text) == [
        True,
        True,
        False,
        True,
        False,
        True,
        False,
        True,
        False,
        True,
        False,
        True,
        True,
        False,
    ]


def test_structure_kinds(fb2):
    text = """
    1 heading "Глава первая" level=1 page=1        S1
    2 heading "Раздел второй" level=2 under="Глава первая" page=2  S3
    2 heading "Раздел второй" level=1              S3
    2 heading "Раздел второй" page=4 tol=1         S4
    2 heading "Раздел второй" page=3 tol=1         S4
    1 heading "Ёжик шёл"                            S1
    * noheading "Колонтитул книги"                 S2
    * noheading "Ёжик"                              S2
    """
    assert oks(fb2, text) == [True, True, False, False, True, False, False, True]


def test_notes_and_elements(fb2):
    text = """
    1 footnote "Сноска о грибах" ref="гриб"        N1
    1 footnote "Сноска о грибах" ref="лесу"        N1
    1 footnote "Ёжик шёл"                           N1
    1 noteref "нашел гриб"                          N1
    1 noteref "лесу"                                N1
    1 in epigraph "Всё течёт"                       B2
    1 in text-author "Гераклит"                     B2
    3 in cite "Врезка про грибы"                    B2
    3 in table "ячейка Б"                           F2
    1 in notes "Сноска о грибах"                    N1
    1 in cite "Ёжик шёл"                            B2
    1 notin cite "Ёжик шёл"                         B1
    3 notin cite "Врезка про грибы"                 B1
    * notin cite "нет такого"                       B1
    """
    assert oks(fb2, text) == [
        True,
        False,
        False,
        True,
        False,
        True,
        True,
        True,
        True,
        True,
        False,
        True,
        False,
        False,
    ]


def test_counts_chars_short(fb2):
    text = """
    * nochars U+E000-U+F8FF                         T3
    * nochars U+E000-U+F8FF max=1                   T3
    1 nochars U+E000-U+F8FF                         T3
    * count notes min=1 max=1                       N1
    * count noterefs min=2                          N1
    * count headings min=3                          S1
    * count cites min=1                             B2
    * count tables max=0                            F4
    * count epigraphs min=1                         B2
    * short max=0.1                                 P2
    * short len=5 max=0.2                           P2
    1 short max=1                                   P2
    """
    res = run(fb2, text)
    assert [r.ok for r in res] == [
        False,
        True,
        True,
        True,
        False,
        True,
        True,
        False,
        True,
        False,
        True,
        True,
    ]
    assert "символов: 1" in res[0].detail


def test_score_and_changes(fb2, tmp_path):
    ref = tmp_path / "book.txt"
    ref.write_text(
        '* absent "Колонтитул книги" T5\n1 present "Ёжик" T1\n1 present "нету" T1\n'
        '1 present "x" Q77\n',
        encoding="utf-8",
    )
    sc = A.score(fb2, ref)
    assert sc["total"] == 3 and sc["passed"] == 1
    assert sc["by_class"] == {"T1": [1, 2], "T5": [0, 1]}
    assert sc["errors"] and "Q77" in sc["errors"][0]
    old = {"results": [dict(r) for r in sc["results"]]}
    old["results"][0]["ok"] = True  # был выполнен — сломался
    old["results"][1]["ok"] = False  # не был — стал
    fixed, broke = A.changes(old, sc)
    assert [r["cls"] for r in fixed] == ["T1"] and [r["cls"] for r in broke] == ["T5"]
    row_old = {"name": "b", "assertions": old, "assert_passed": 1, "assert_total": 3}
    row_new = {"name": "b", "assertions": sc, "assert_passed": 1, "assert_total": 3}
    d = bench.diff({"books": [row_old]}, {"books": [row_new]})
    assert "утверждений сломалось 1" in d and "утверждений стало выполняться 1" in d
    assert "Колонтитул" in d
    res = {"books": [{"name": "b", **row_new}]}
    assert bench.classes(res) == "Утверждения: 1/3 — T1 1/2, T5 0/1"
    assert "1/3" in bench.table(res)


def test_catalog_classes_known():
    """Классы каталога: в утверждениях можно ссылаться на все из приложения А
    docs/research/2026-12-24-evals.md."""
    cat = defects.load()
    for cls in ("T1", "T3", "T5", "P1", "P2", "S1", "S4", "N1", "N2", "B1", "F3", "D1"):
        assert cls in cat
