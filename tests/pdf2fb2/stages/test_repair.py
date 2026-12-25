"""Этап 19, переделка таблиц: детектор, проверка кандидата и откат — на синтетике с
поддельной моделью."""

import json
import re

import pytest

from pdf2fb2.checks import report as checks
from pdf2fb2.llm.client import LLMError, Reply
from pdf2fb2.model.book import Book, Cell, Section, Table, Text, para
from pdf2fb2.model.ir import Doc, Line, Page, Span
from pdf2fb2.pipeline import _worse
from pdf2fb2.stages import repair
from pdf2fb2.stages.review import Note

# таблица 2×2 с ячейками в две строки, как её режет сборка: каждая строка вёрстки — ряд
#        x 10..90                  x 110..190
# ряд 1: «Малое раннее госу-»      «Аналог малого»          y 10, 22
#        «дарство»                 «раннего государства»
# ряд 2: «Среднее раннее»          «Аналог среднего»        y 40, 52
#        «государство»             «раннего государства»
CELLS = {
    "p0000l000": ((10, 10, 90, 20), "Малое раннее госу-"),
    "p0000l001": ((110, 10, 190, 20), "Аналог малого"),
    "p0000l002": ((10, 22, 50, 32), "дарство"),
    "p0000l003": ((110, 22, 190, 32), "раннего государства"),
    "p0000l004": ((10, 40, 90, 50), "Среднее раннее"),
    "p0000l005": ((110, 40, 190, 50), "Аналог среднего"),
    "p0000l006": ((10, 52, 60, 62), "государство"),
    "p0000l007": ((110, 52, 190, 62), "раннего государства"),
}
IDS = list(CELLS)


def _doc(grid=True) -> Doc:
    lines = [
        Line(i, 0, 0, bbox, [Span(text, "Times", 9.0, 0, bbox[0], bbox[2], bbox[3])])
        for i, (bbox, text) in CELLS.items()
    ]
    pg = Page(0, 300, 300)
    if grid:  # сетка PDF: два ряда по две ячейки
        pg.tables = [
            {
                "bbox": (5, 5, 195, 65),
                "rows": [
                    [(5, 5, 100, 35), (100, 5, 195, 35)],
                    [(5, 35, 100, 65), (100, 35, 195, 65)],
                ],
            }
        ]
    return Doc("t.pdf", [pg], lines, [], {}, {"lang": "ru"})


def _cell(*ids: str) -> Cell:
    return Cell([Text(" ".join(CELLS[i][1] for i in ids))], sources=list(ids))


def _split_table() -> Table:
    """Как сейчас собирает сборка: строка вёрстки — ряд."""
    rows = [[_cell(IDS[k]), _cell(IDS[k + 1])] for k in range(0, 8, 2)]
    return Table(rows, list(IDS))


def _book(t: Table) -> Book:
    return Book("t", "ru", sections=[Section(title=[para("Глава")], content=[t])])


def _make_cell(ids):  # как build: строки по порядку, перенос — слитно
    text = ""
    for i in sorted(ids, key=lambda i: (CELLS[i][0][1], CELLS[i][0][0])):
        t = CELLS[i][1]
        text = text[:-1] + t if text.endswith("-") else (text + " " + t if text else t)
    return [Text(text)]


GOOD = {
    "table": True,
    "header_rows": 0,
    "rows": [[["L1", "L3"], ["L2", "L4"]], [["L5", "L7"], ["L6", "L8"]]],
}


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.calls: list[dict] = []

    def stage(self, name):
        return {"max_calls": 5, "max_usd": 0.05}

    def chat(self, stage, prompt, system=None, images=None, **kw):
        self.calls.append({"stage": stage, "prompt": prompt, "images": images or []})
        data = self.answer(prompt)
        if isinstance(data, Exception):
            raise data
        return Reply(text=json.dumps(data, ensure_ascii=False), cost=0.001, cached=False)


@pytest.fixture(autouse=True)
def no_render(monkeypatch):
    monkeypatch.setattr(repair, "render_region", lambda pdf, p, box: b"\x89PNG")


def test_measure_counts_breaks_not_lowercase_columns():
    m = repair.measure([["Малое госу-", "Аналог"], ["дарство", "раннего"], ["Среднее", "Аналог"]])
    assert m.breaks == 2  # перенос и продолжение «Аналог» → «раннего»
    assert 0 in m.broken and 1 not in m.broken
    # столбец «да / нет» — не продолжение
    m = repair.measure([["Строка", "Ответ"], ["ptr", "да"], ["cnt", "нет"]])
    assert m.breaks == 0


def test_detector_marks_broken_table_and_review_note():
    t = _split_table()
    got = repair.find_targets(_book(t))
    assert [(x.page, x.kind) for x in got] == [(1, "table")]
    assert "код:" in got[0].reasons[0]
    # целая таблица без разрывов — не цель, даже с замечанием рецензента
    whole = Table([[_cell(IDS[4]), _cell(IDS[5])], [_cell(IDS[1]), _cell(IDS[1])]], IDS)
    assert repair.find_targets(_book(whole), [Note(1, "таблица разорвана", "x")]) == []


def test_repair_accepts_good_candidate():
    doc, t = _doc(), _split_table()
    book = _book(t)
    client = FakeClient(lambda p: GOOD)
    res = repair.repair(doc, book, "t.pdf", client, _make_cell)
    assert [o.status for o in res.outcomes] == ["переделано"]
    rows = [[repair.cell_text(c) for c in r] for r in t.rows]
    assert rows == [
        ["Малое раннее государство", "Аналог малого раннего государства"],
        ["Среднее раннее государство", "Аналог среднего раннего государства"],
    ]
    # строки — в порядке ячеек, все и по разу: происхождение и переносы для «покрытия»
    assert t.sources == [IDS[i] for i in (0, 2, 1, 3, 4, 6, 5, 7)]
    # в подсказке — строки с id и координатами, картинка области
    call = client.calls[0]
    assert call["stage"] == "repair" and call["images"]
    assert re.search(r"L1 \[\d+,\d+,\d+,\d+\] Малое раннее госу-", call["prompt"])
    c = res.check()
    assert c.status == checks.OK and c.numbers["changed"] == 1


@pytest.mark.parametrize(
    "answer, why",
    [
        ({"table": True, "rows": [[["L1", "L3"], ["L2", "L4"]], [["L5"], ["L6", "L8"]]]}, "не все"),
        ({"table": True, "rows": [[["L1", "L3", "L5"], ["L2"]], [["L5"], ["L6"]]]}, "дважды"),
        ({"table": True, "rows": [[["L1", "L9"]]]}, "не из этой области"),
        ({"table": False, "rows": []}, "не таблица"),
        # всё в один ряд
        (
            {"table": True, "rows": [[["L1", "L3", "L5", "L7"], ["L2", "L4", "L6", "L8"]]]},
            "меньше двух рядов",
        ),
        # ячейки налезают: левая забрала строку правого столбца
        (
            {"table": True, "rows": [[["L1", "L4"], ["L2", "L3"]], [["L5", "L7"], ["L6", "L8"]]]},
            "не слева направо",
        ),
        (LLMError("HTTP 500"), "модель"),
    ],
)
def test_repair_rolls_back_bad_candidates(answer, why):
    doc, t = _doc(), _split_table()
    before = [[repair.cell_text(c) for c in r] for r in t.rows]
    res = repair.repair(doc, _book(t), "t.pdf", FakeClient(lambda p: answer), _make_cell)
    assert [o.status for o in res.outcomes] == ["откат"]
    assert why in res.outcomes[0].reason
    assert [[repair.cell_text(c) for c in r] for r in t.rows] == before
    assert t.sources == IDS


def test_merge_across_grid_rows_needs_break():
    """Без сетки PDF ряды 2 и 3 прежней таблицы («раннего государства» → «Среднее…»)
    склеивать нельзя: между ними нет разрыва."""
    doc, t = _doc(grid=False), _split_table()
    bad = {"table": True, "rows": [[["L1", "L3", "L5"], ["L2", "L4", "L6"]], [["L7"], ["L8"]]]}
    res = repair.repair(doc, _book(t), "t.pdf", FakeClient(lambda p: bad), _make_cell)
    assert res.outcomes[0].status == "откат"


def test_not_better_is_rolled_back():
    doc, t = _doc(), _split_table()
    same = {"table": True, "rows": [[[f"L{k}"], [f"L{k + 1}"]] for k in range(1, 9, 2)]}
    res = repair.repair(doc, _book(t), "t.pdf", FakeClient(lambda p: same), _make_cell)
    assert res.outcomes[0].status == "откат" and res.outcomes[0].reason == "не лучше"


def test_limits_and_undo():
    doc = _doc()
    t1, t2 = _split_table(), _split_table()
    book = Book("t", "ru", sections=[Section(content=[t1]), Section(content=[t2])])
    client = FakeClient(lambda p: GOOD)
    client.stage = lambda name: {"max_calls": 1, "max_usd": 1}
    res = repair.repair(doc, book, "t.pdf", client, _make_cell)
    assert res.targets == 2 and res.calls == 1 and res.changed == 1
    assert "не дошли руки 1" in res.check().summary
    res.undo("проверки хуже")
    assert t1.sources == IDS and len(t1.rows) == 4
    assert res.outcomes[0].status == "откат"


def test_worse_compares_completeness_checks():
    def rep(cov, low):
        c = checks.Check(
            "покрытие слов", checks.OK, "", numbers={"coverage": cov, "low_pages": low}
        )
        return checks.Report(checks.OK, [checks.Check("происхождение", checks.OK, ""), c])

    assert _worse(rep(0.999, 1), rep(0.999, 1)) == ""
    assert "coverage" in _worse(rep(0.999, 1), rep(0.998, 1))
    assert "low_pages" in _worse(rep(0.999, 1), rep(0.999, 2))


def test_skipped_without_models():
    c = repair.Result(skipped="без моделей").check()
    assert c.status == checks.OK and "пропущена" in c.summary
