"""Книга рядом с PDF: карта «элемент FB2 → места на страницах» и картинки страниц.

Просмотр книги в браузере (`reader`) показывает справа страницы PDF и прокручивает их вслед
за текстом. Страницы рисует сервер (PyMuPDF) картинками нужной ширины: JS-библиотека для PDF
не нужна, а сканы показываются так же, как PDF с текстом (решение и замеры —
docs/decisions/0039-pdf-side-by-side-images.md, docs/reports/2026-12-24-pdf-side.md).

Карта пишется при сборке FB2 (`fb2.write(..., pages=(doc, путь))`): для каждого элемента с
источниками — его путь в дереве FB2 (`getpath`) и прямоугольники строк PDF, из которых он
собран, слитые по столбцам. Просмотр сопоставляет путь с элементом того же файла FB2.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

from lxml import etree

from pdf2fb2.model.ir import Doc

VERSION = 1
WIDTHS = (400, 800, 1200, 1600)  # ширины картинок страниц: кэш на диске не разрастается
_PAGE = re.compile(r"p(\d+)")
_GRAY16 = bytes((v * 15 // 255) * 17 for v in range(256))
_lock = threading.Lock()  # PyMuPDF не рассчитан на потоки


def _rects(sources: list[str], lines: dict, pages: int) -> list[list[float]]:
    """Прямоугольники `[страница, x0, y0, x1, y1]` (страница с нуля); источник без строки
    (картинка «img:p12») — `[страница]`. Соседние строки одного столбца сливаются."""
    out: list[list[float]] = []
    for s in sources:
        ln = lines.get(s)
        if ln is None:
            m = _PAGE.search(s)
            if m and int(m[1]) < pages and not any(r[0] == int(m[1]) for r in out):
                out.append([int(m[1])])
            continue
        x0, y0, x1, y1 = ln.bbox
        last = out[-1] if out else None
        if (
            last
            and len(last) == 5
            and last[0] == ln.page
            and min(x1, last[3]) > max(x0, last[1])  # столбцы перекрываются
            and -2 * (y1 - y0) < y0 - last[4] < 2 * (y1 - y0)  # следующая строка рядом
        ):
            last[1:] = [min(x0, last[1]), min(y0, last[2]), max(x1, last[3]), max(y1, last[4])]
        else:
            out.append([ln.page, x0, y0, x1, y1])
    return [[r[0], *(round(v, 1) for v in r[1:])] for r in out]


def source_map(tree: etree._ElementTree, record: list, doc: Doc) -> dict:
    """{"v", "pages": [[ширина, высота]], "els": [[путь в FB2, [прямоугольники]]]}."""
    lines = {ln.id: ln for ln in doc.lines}
    els = []
    for el, sources in record:
        rects = _rects(sources, lines, len(doc.pages))
        if rects:
            els.append([tree.getpath(el), rects])
    return {
        "v": VERSION,
        "pages": [[round(p.width, 1), round(p.height, 1)] for p in doc.pages],
        "els": els,
    }


def page_sizes(pdf: Path) -> list[list[float]]:
    import pymupdf

    with _lock, pymupdf.open(pdf) as d:
        return [[round(p.rect.width, 1), round(p.rect.height, 1)] for p in d]


def width_bucket(w: int) -> int:
    return next((b for b in WIDTHS if b >= w), WIDTHS[-1])


def render_page(pdf: Path, page: int, width: int, cache: Path) -> Path | None:
    """Картинка страницы `page` (с нуля) шириной `width` (из WIDTHS), с кэшем в `cache`.
    Страница без цвета — PNG в 16 оттенках серого (текст в нём вдвое меньше JPEG), цветная —
    JPEG. None — нет такой страницы."""
    import pymupdf

    for ext in (".png", ".jpg"):
        p = cache / f"{page}-{width}{ext}"
        if p.exists():
            return p
    with _lock, pymupdf.open(pdf) as d:
        if not 0 <= page < len(d):
            return None
        pg = d[page]
        z = width / pg.rect.width
        z0 = 64 / pg.rect.width
        probe = pg.get_pixmap(matrix=pymupdf.Matrix(z0, z0), alpha=False)
        if _colored(probe):
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
            data, ext = pix.tobytes("jpg", jpg_quality=70), ".jpg"
        else:
            g = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, colorspace=pymupdf.csGRAY)
            g16 = pymupdf.Pixmap(pymupdf.csGRAY, g.width, g.height, g.samples.translate(_GRAY16), 0)
            data, ext = g16.tobytes("png"), ".png"
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{page}-{width}{ext}"
    tmp = out.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(out)
    return out


def _colored(pix) -> bool:
    """Есть ли на странице заметный цвет (по уменьшенной копии): хотя бы 0,5 % точек."""
    s = pix.samples
    n = pix.n
    colored = sum(
        1
        for i in range(0, len(s) - n + 1, n)
        if max(s[i], s[i + 1], s[i + 2]) - min(s[i], s[i + 1], s[i + 2]) > 48
    )
    return colored > 0.005 * (len(s) // n)
