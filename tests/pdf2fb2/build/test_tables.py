"""Таблицы из геометрии строк и ряды таблиц с линейками (этап 23e)."""

from pdf2fb2.build.rules import _grid, _split_row
from pdf2fb2.model.ir import Line, Span

_n = 0


def line(x0: float, y0: float, text: str, w: float = 40, size: float = 8.0) -> Line:
    global _n
    _n += 1
    y1 = y0 + size + 2
    return Line(
        f"p0000l{_n:03d}", 0, 0, (x0, y0, x0 + w, y1), [Span(text, "F", size, 0, x0, x0 + w, y1)]
    )


def test_wrapped_cells_are_one_row():
    # ряд таблицы с линейками, ячейки в две строки — перенос текста, а не два ряда booktabs
    # (Брайант, табл. 8.1: «Аппаратное / прерывание», «Сигнал от устройства / ввода/вывода»)
    row = [
        [line(62, 230, "Аппаратное"), line(62, 240, "прерывание")],
        [line(124, 230, "Сигнал от устройства"), line(124, 240, "ввода/вывода")],
        [line(218, 235, "Асинхронное")],
        [line(287, 230, "Всегда возвращает управление"), line(287, 240, "следующей инструкции")],
    ]
    assert _split_row(row) == [row]


def test_booktabs_row_still_splits():
    # ряд без внутренних линеек, где в ячейках — значения рядов: делится, как раньше
    row = [
        [line(60, 100, "Inception"), line(60, 112, "BN-Baseline")],
        [line(160, 100, "31.0"), line(160, 112, "13.3")],
        [line(260, 100, "72.2%"), line(260, 112, "72.7%")],
    ]
    assert len(_split_row(row)) == 2


def test_grid_from_layout_region():
    # таблица без линеек (Гринстед, табл. 3.1): ряды по высоте, столбцы — по просветам
    lines = []
    for i, (n, p) in enumerate([("20", ".5885616"), ("21", ".5563117"), ("22", ".5243047")]):
        lines += [line(203, 145 + 12 * i, n, w=10), line(332, 145 + 12 * i, p, w=38)]
    rows = _grid(lines)
    assert rows is not None
    assert [[c[0].text for c in r] for r in rows] == [
        ["20", ".5885616"],
        ["21", ".5563117"],
        ["22", ".5243047"],
    ]


def test_grid_joins_wrapped_cell_and_rejects_prose():
    lines = [
        line(60, 100, "Аппаратное", w=50),
        line(160, 100, "Асинхронное", w=50),
        line(60, 110, "прерывание", w=50),
        line(60, 122, "Сбой", w=50),
        line(160, 122, "Синхронное", w=50),
    ]
    rows = _grid(lines)
    assert rows is not None and len(rows) == 2
    assert [ln.text for ln in rows[0][0]] == ["Аппаратное", "прерывание"]
    # одна колонка текста — не таблица
    assert _grid([line(60, 100 + 12 * i, "строка текста", w=200) for i in range(4)]) is None
