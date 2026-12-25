"""Синтетические PDF для тестов: строятся PyMuPDF прямо в тесте, в репозиторий не кладутся."""

from __future__ import annotations

import copy
import hashlib
import shutil
from pathlib import Path

import pymupdf
import pytest

from pdf2fb2 import extract as _extract

# --- модель разметки и внешние программы в тестах (этап 24b) ----------------------------
# Маркеры — в pyproject.toml. Модель разметки PyMuPDF (ONNX, все ядра) — самое дорогое
# в тестах, а нужна она немногим: остальные проверяют то, что от областей страницы не зависит.
# Поэтому:
# - тест с маркером `layout` или `slow` получает настоящую модель, но с кэшем на сессию:
#   синтетические страницы одинаковы от теста к тесту (фикстуры детерминированы), и ответ
#   модели на страницу запоминается по её хэшу — те же области, модель идёт один раз;
# - остальным разметка подменена пустой (`_layout` и `_table_grids` → []), как у страницы, где
#   модель ничего не нашла. Если тест без маркера начал зависеть от областей — он упадёт,
#   и ему нужен маркер `layout` (тогда он идёт только в `./check --full`).
_LAYOUT_CACHE: dict[tuple[str, str], object] = {}


def _page_key(pg: pymupdf.Page) -> str:
    """Хэш страницы: размер, поток содержимого, картинки (с хэшем пикселей), шрифты."""
    h = hashlib.sha256(repr(tuple(pg.rect)).encode())
    h.update(pg.read_contents())
    for im in pg.get_image_info(hashes=True):
        h.update(repr(im.get("bbox")).encode() + bytes(im.get("digest") or b""))
    for f in pg.get_fonts():
        h.update(repr(f[1:]).encode())
    return h.hexdigest()


def _cached(name: str, real):
    def wrapper(pg: pymupdf.Page):
        key = (name, _page_key(pg))
        if key not in _LAYOUT_CACHE:
            _LAYOUT_CACHE[key] = real(pg)
        return copy.deepcopy(_LAYOUT_CACHE[key])  # сборка не должна портить кэш

    return wrapper


def real_layout(mp: pytest.MonkeyPatch) -> None:
    """Настоящая модель разметки с кэшем на сессию (и для фикстур шире теста)."""
    mp.setattr(_extract, "_layout", _cached("layout", _extract._layout))
    mp.setattr(_extract, "_table_grids", _cached("tables", _extract._table_grids))


@pytest.fixture(autouse=True)
def _layout_model(request, monkeypatch):
    if request.node.get_closest_marker("layout") or request.node.get_closest_marker("slow"):
        real_layout(monkeypatch)
    else:
        monkeypatch.setattr(_extract, "_layout", lambda pg: [])
        monkeypatch.setattr(_extract, "_table_grids", lambda pg: [])


def pytest_runtest_setup(item):
    if item.get_closest_marker("tesseract") and not shutil.which("tesseract"):
        pytest.skip("нет tesseract")


# встроенные шрифты PDF без кириллицы — синтетика на латинице
LOREM = "every line of this paragraph is written to test parsing of the text layer".split()


def body_lines(seed: int, n: int = 12) -> list[str]:
    out = []
    for i in range(n):
        words = [LOREM[(seed * 7 + i * 3 + k) % len(LOREM)] for k in range(8)]
        out.append(" ".join(words) + f" {seed}.{i}")
    return out


@pytest.fixture
def book_pdf(tmp_path: Path) -> Path:
    """10 страниц: колонтитул сверху, номер внизу, на стр. 4 и 8 — подзаголовок у верха текста,
    на стр. 6 — заголовок главы крупно на месте колонтитула."""
    return make_book_pdf(tmp_path / "book.pdf")


def make_book_pdf(path: Path) -> Path:
    """Книга фикстуры `book_pdf` по пути `path` (для фикстур шире теста)."""
    doc = pymupdf.open()
    for i in range(10):
        pg = doc.new_page(width=420, height=600)
        if i == 5:
            pg.insert_text((40, 40), "Chapter 2", fontsize=18, fontname="tibo")
        else:
            pg.insert_text((40, 40), "Running Head", fontsize=8, fontname="tiro")
        y = 80
        if i in (3, 7):
            pg.insert_text((40, y), f"Section {i}", fontsize=12, fontname="tibo")
            y += 20
        for t in body_lines(i):
            pg.insert_text((40, y), t, fontsize=10, fontname="tiro")
            y += 14
        pg.insert_text((200, 570), str(i + 1), fontsize=9, fontname="tiro")
    doc.save(path)
    return path


@pytest.fixture
def scan_pdf(tmp_path: Path) -> Path:
    doc = pymupdf.open()
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 100, 140), False)
    pix.set_rect(pix.irect, (230,))
    for _ in range(3):
        pg = doc.new_page(width=420, height=600)
        pg.insert_image(pymupdf.Rect(10, 10, 410, 590), pixmap=pix)
    path = tmp_path / "scan.pdf"
    doc.save(path)
    return path


W = 340  # ширина набора: строки выключены по ширине, как в книгах


FILL = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do".split()


def line(pg, y, segs, x=40, justify=True, size=10, width=None):
    """Строка из кусков (текст, кегль, подъём). «Полная» строка добирается словами-
    заполнителями в начале до ширины набора W — как строки внутри абзаца в книге."""
    segs = list(segs)
    if justify:
        k = 0
        while sum(pymupdf.get_text_length(t, "tiro", sz) for t, sz, _ in segs) < W - (x - 40) - 8:
            segs[0] = (FILL[k % len(FILL)] + " " + segs[0][0], segs[0][1], segs[0][2])
            k += 1
    cx = x
    for t, sz, rise in segs:
        pg.insert_text((cx, y - rise), t, fontsize=sz, fontname="tiro")
        cx += pymupdf.get_text_length(t, "tiro", sz)
    return y + size * 1.4


@pytest.fixture
def notes_pdf(tmp_path: Path) -> Path:
    """Глава по закладке, абзац через страницу с переносом, сноска внизу стр. 1 с надстрочным
    маркером, степень x^2, концевые примечания с заголовком NOTES на стр. 3."""
    doc = pymupdf.open()
    p1 = doc.new_page(width=420, height=600)
    p1.insert_text((40, 60), "Chapter One", fontsize=16, fontname="tibo")
    y = line(p1, 100, [("The first paragraph starts here and it goes on", 10, 0)], x=52)
    y = line(p1, y, [("for quite a while until it finally ends with a mark", 10, 0), ("1", 6, 4)])
    y = line(p1, y, [("ending the paragraph.", 10, 0)], justify=False)
    y = line(p1, y, [("A second paragraph mentions the square x", 10, 0), ("2", 6, 4)], x=52)
    y = line(p1, y, [("and keeps going to the very end of the line con-", 10, 0)])
    line(p1, 540, [("1", 6, 4), (" This is the footnote text.", 8, 0)], justify=False, size=8)
    p2 = doc.new_page(width=420, height=600)
    y = line(p2, 60, [("tinues on the next page and then stops.", 10, 0)], justify=False)
    y = line(p2, y, [("Another paragraph begins here", 10, 0)], x=52)
    y = line(p2, y, [("and runs over a full line of text", 10, 0)])
    y = line(p2, y, [("with a reference", 10, 0), ("1", 6, 4)], justify=False)
    p2.insert_text((40, 160), "Chapter Two", fontsize=16, fontname="tibo")
    line(p2, 200, [("Text of the second chapter.", 10, 0)], x=52, justify=False)
    p3 = doc.new_page(width=420, height=600)
    p3.insert_text((40, 60), "NOTES", fontsize=10, fontname="tiro")
    line(p3, 90, [("1", 6, 4), (" An endnote for the reference.", 10, 0)], x=52, justify=False)
    doc.set_toc([[1, "Chapter One", 1], [1, "Chapter Two", 2]])
    path = tmp_path / "notes.pdf"
    doc.save(path)
    return path


@pytest.fixture
def twocol_pdf(tmp_path: Path) -> Path:
    """Две колонки по 2 абзаца; второй абзац левой колонки переходит в правую."""
    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    for col, x in enumerate((30, 220)):
        y = 60
        for k in range(2):
            first = x + 10 if not (col == 1 and k == 0) else x  # продолжение — без отступа
            y = line(pg, y, [(f"Para{col}{k} starts", 10, 0)], x=first, width=170 - (first - x))
            for _ in range(4):
                y = line(pg, y, [("middle words", 10, 0)], x=x, width=170)
            last = "ends here." if not (col == 0 and k == 1) else "goes on"
            if col == 0 and k == 1:
                y = line(pg, y, [(last, 10, 0)], x=x, width=170)
            else:
                y = line(pg, y, [(last, 10, 0)], x=x, justify=False)
    path = tmp_path / "twocol.pdf"
    doc.save(path)
    return path


@pytest.fixture
def scan_text_pdf(tmp_path: Path) -> Path:
    """Страница-скан с напечатанным текстом: текст отрисован в картинку, текстового слоя нет."""
    src = pymupdf.open()
    pg = src.new_page(width=420, height=600)
    y = 80
    for t in [
        "This page was scanned from a printed book and",
        "has no text layer at all, only the picture of",
        "the paragraph that must be recognized by OCR.",
    ]:
        pg.insert_text((40, y), t, fontsize=14, fontname="tiro")
        y += 22
    pix = pg.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY)
    doc = pymupdf.open()
    out = doc.new_page(width=420, height=600)
    out.insert_image(out.rect, pixmap=pix)
    path = tmp_path / "scan_text.pdf"
    doc.save(path)
    return path

