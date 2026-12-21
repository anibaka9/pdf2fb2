"""Синтетические PDF для тестов: строятся PyMuPDF прямо в тесте, в репозиторий не кладутся."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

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
    path = tmp_path / "book.pdf"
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
