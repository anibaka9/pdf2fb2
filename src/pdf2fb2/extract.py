"""Этап 3: разведка и текстовый слой PDF (PyMuPDF, без LLM).

Результат — IR: страницы, строки со шрифтами и координатами, закладки, статистика.
Опорная единица происхождения — строка PDF (`p0028l012`): каждая строка в итоге либо попадает
в книгу ровно один раз, либо выбрасывается правилом с явной причиной (`role`).
"""

from __future__ import annotations

import json
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pymupdf

# прогресс этапа: (сделано, всего) — для строки прогресса в сервисе
Tick = Callable[[int, int], None]

# Роли строк: какие правила их выбросили. Всё, что не в DROPPED, обязано попасть в книгу.
BODY = "body"
HEADER = "header"  # колонтитул
PAGENUM = "pagenum"  # номер страницы
BLANK = "blank"  # строка из одних пробелов
NOTICE = "notice"  # служебная страница оцифровщика (уведомление Google Books)
DROPPED = frozenset({HEADER, PAGENUM, BLANK, NOTICE})

# флаги span в PyMuPDF
F_SUPER, F_ITALIC, F_SERIF, F_MONO, F_BOLD = 1, 2, 4, 8, 16


@dataclass
class Span:
    text: str
    font: str
    size: float
    flags: int
    x0: float
    x1: float
    y1: float  # низ span: верхний индекс сидит выше низа строки

    @property
    def bold(self) -> bool:
        return bool(self.flags & F_BOLD) or bool(
            re.search(r"bold|black|heavy|semibold", self.font, re.I)
        )

    @property
    def italic(self) -> bool:
        return bool(self.flags & F_ITALIC) or bool(re.search(r"italic|oblique", self.font, re.I))

    @property
    def mono(self) -> bool:
        return bool(self.flags & F_MONO) or bool(
            re.search(r"mono|courier|tt\d|consol", self.font, re.I)
        )


@dataclass
class Line:
    id: str
    page: int
    block: int
    bbox: tuple[float, float, float, float]
    spans: list[Span]
    role: str = BODY

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)

    @property
    def size(self) -> float:
        """Кегль строки — по числу символов, а не по первому span."""
        c: Counter[float] = Counter()
        for s in self.spans:
            c[round(s.size, 1)] += len(s.text.strip())
        return c.most_common(1)[0][0] if c and c.most_common(1)[0][1] else self.spans[0].size


@dataclass
class Page:
    index: int
    width: float
    height: float
    label: str = ""
    chars: int = 0
    image_cover: float = 0.0  # доля страницы под картинками
    images: list[tuple[float, float, float, float]] = field(default_factory=list)
    figures: list[tuple[float, float, float, float]] = field(default_factory=list)
    tables: list[dict] = field(default_factory=list)  # {"bbox", "rows": [[ячейка|None]]}
    layout: list[tuple[float, float, float, float, str]] = field(default_factory=list)
    ocr: str = ""  # текст страницы распознан: "vlm" или "tesseract" (этап 9)

    @property
    def scanned(self) -> bool:
        return not self.ocr and self.chars < 30 and self.image_cover > 0.5


@dataclass
class TocEntry:
    level: int
    title: str
    page: int  # с нуля; -1 — закладка без страницы


@dataclass
class Doc:
    source: str
    pages: list[Page]
    lines: list[Line]
    toc: list[TocEntry]
    meta: dict
    stats: dict = field(default_factory=dict)

    def page_lines(self) -> dict[int, list[Line]]:
        out: dict[int, list[Line]] = defaultdict(list)
        for ln in self.lines:
            out[ln.page].append(ln)
        return out

    # --- кэш этапа ----------------------------------------------------------

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Doc:
        d = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            source=d["source"],
            pages=[
                Page(
                    **{
                        **p,
                        "images": [tuple(b) for b in p["images"]],
                        "figures": [tuple(b) for b in p["figures"]],
                        "layout": [tuple(b) for b in p.get("layout", [])],
                    }
                )
                for p in d["pages"]
            ],
            lines=[
                Line(**{**ln, "bbox": tuple(ln["bbox"]), "spans": [Span(**s) for s in ln["spans"]]})
                for ln in d["lines"]
            ],
            toc=[TocEntry(**t) for t in d["toc"]],
            meta=d["meta"],
            stats=d["stats"],
        )


# --- извлечение ---------------------------------------------------------------


def extract(
    pdf: Path, progress: Tick | None = None, max_pages: int | None = None, layout: bool = True
) -> Doc:
    """Открыть PDF и собрать IR; роли и статистику проставляет `analyze`. Разметка страниц
    моделью PyMuPDF (ONNX) сама занимает все ядра — страницы идут по очереди.

    `max_pages` и `layout=False` — быстрый просмотр начала книги (этап 13: профиль сразу при
    загрузке): только текстовый слой первых страниц, без модели разметки и таблиц."""
    doc = pymupdf.open(pdf)
    pages: list[Page] = []
    lines: list[Line] = []
    total = min(len(doc), max_pages) if max_pages else len(doc)
    for pno in range(total):
        info, lns = _page(doc[pno], pno, layout)
        pages.append(info)
        lines += lns
        if progress:
            progress(pno + 1, total)
    toc = [
        TocEntry(lvl, title.strip(), page - 1) for lvl, title, page, *_ in doc.get_toc(simple=False)
    ]
    meta = {k: _fix_meta(v) if isinstance(v, str) else v for k, v in (doc.metadata or {}).items()}
    out = Doc(str(pdf), pages, lines, toc, meta)
    analyze(out)
    return out


def _readable(s: str) -> float:
    """Доля знаков из ожидаемых письменностей: латиница, кириллица, цифры, пунктуация."""
    ok = sum(c.isascii() or "\u00a0" <= c <= "\u04ff" or "\u2010" <= c <= "\u206f" for c in s)
    return ok / len(s) if s else 1.0


def _fix_meta(s: str) -> str:
    """Метаданные старых PDF бывают в UTF-16 с перепутанным порядком байт («ᜄ〄䔄…» вместо
    «Захарова»): переставляем байты, если так получается читаемый текст."""
    if _readable(s) >= 0.5:
        return s
    swapped = "".join(chr((ord(c) & 0xFF) << 8 | ord(c) >> 8) if ord(c) < 0x10000 else c for c in s)
    swapped = swapped.replace("\x00", "").strip()
    return swapped if _readable(swapped) >= 0.9 else s


def _page(pg: pymupdf.Page, pno: int, layout: bool = True) -> tuple[Page, list[Line]]:
    area = pg.rect.width * pg.rect.height or 1.0
    info = Page(pno, round(pg.rect.width, 2), round(pg.rect.height, 2), label=pg.get_label() or "")
    d = pg.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
    covered = 0.0
    n = 0
    lines: list[Line] = []
    for im in pg.get_image_info():
        r = pymupdf.Rect(im["bbox"]) & pg.rect
        if not r.is_empty:
            info.images.append(_r(r))
            covered += r.width * r.height
    for bno, b in enumerate(d["blocks"]):
        if b["type"] != 0:
            continue
        for ln in b["lines"]:
            spans = [
                Span(
                    s["text"],
                    s["font"],
                    round(s["size"], 2),
                    s["flags"],
                    round(s["bbox"][0], 1),
                    round(s["bbox"][2], 1),
                    round(s["bbox"][3], 1),
                )
                for s in ln["spans"]
                if s["text"]
            ]
            if not spans:
                continue
            line = Line(f"p{pno:04d}l{n:03d}", pno, bno, _r(ln["bbox"]), spans)
            n += 1
            info.chars += len(line.text.strip())
            lines.append(line)
    info.image_cover = round(min(1.0, covered / area), 3)
    info.figures = [_r(r) for r in _figure_regions(pg)]
    if info.chars >= 30 and layout:
        info.layout = _layout(pg)
        info.tables = _table_grids(pg)  # find_tables берёт разметку, уже посчитанную выше
    return info, lines


def _layout(pg: pymupdf.Page) -> list[tuple[float, float, float, float, str]]:
    """Области страницы по модели разметки PyMuPDF (pymupdf-layout, ONNX на CPU): text, title,
    section-header, formula, table, picture, caption, footnote, list-item, page-header…
    Модель только размечает области — текст по-прежнему берём из текстового слоя."""
    try:
        # «сырая» форма: её же переиспользует find_tables(union=True) — модель идёт один раз
        pg.get_layout(return_raw=True)
        raw = pg.layout_information or []
    except Exception:  # noqa: BLE001 — нет модели или битая страница: работаем без разметки
        return []
    return [
        (*_r(g["group_bbox"]), str(g["class_name"]))  # type: ignore[misc]
        for g in raw
        if isinstance(g, dict) and g.get("group_bbox") and g.get("class_name")
    ]


def _table_grids(pg: pymupdf.Page) -> list[dict]:
    """Таблицы: PyMuPDF find_tables в режиме union (области модели разметки + линейки) —
    находит и таблицы без вертикальных линеек (booktabs). Если полная сетка линеек накрывает
    таблицу модели, берём её: рамка модели бывает обрезана, а линейки — точные. Сетки линеек
    вне таблиц модели не берём: это рамки врезок и кода."""
    try:
        if not pg.get_drawings():
            return []
        found = pg.find_tables(union=True).tables
        ruled = pg.find_tables(use_layout=False).tables
    except Exception:  # noqa: BLE001 — битые пути
        return []
    out = []
    for t in found:
        box = pymupdf.Rect(t.bbox)
        for r in ruled:
            rb = pymupdf.Rect(r.bbox)
            if (rb + (-3, -3, 3, 3)).contains(box) and r.col_count >= t.col_count:
                t = r
                break
        if t.col_count >= 2:
            out.append(
                {
                    "bbox": _r(t.bbox),
                    "rows": [
                        [_r(c) if c is not None else None for c in row.cells] for row in t.rows
                    ],
                }
            )
    return out


def _r(r) -> tuple[float, float, float, float]:
    return tuple(round(float(x), 1) for x in r)  # type: ignore[return-value]


def _figure_regions(pg: pymupdf.Page) -> list[pymupdf.Rect]:
    """Векторные рисунки: скопления путей заметного размера (линии таблиц и рамки — отсеиваем)."""
    try:
        clusters = pg.cluster_drawings()
    except Exception:  # noqa: BLE001 — битые пути встречаются, рисунки тогда не ищем
        return []
    out = []
    for r in clusters:
        if r.width < 40 or r.height < 30:
            continue
        if r.width * r.height > 0.9 * pg.rect.width * pg.rect.height:
            continue  # рамка вокруг страницы
        paths = [p for p in pg.get_drawings() if pymupdf.Rect(p["rect"]) in r + (-1, -1, 1, 1)]
        if len(paths) < 6:
            continue  # пара линеек или рамка врезки — не рисунок
        out.append(r)
    return out


# --- анализ -----------------------------------------------------------------------

_DIGITS = re.compile(r"\d+")
_ROMAN = re.compile(
    r"^(?=[ivxlcdm]+$)m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$", re.I
)
_JUNK_TOC = re.compile(r"^_(Hlk|Toc|Ref|GoBack)\w*$|\.pdf$", re.I)


def norm_key(text: str) -> str:
    """Ключ для поиска повторов: без цифр, регистра и лишних пробелов."""
    t = unicodedata.normalize("NFKC", text).lower()
    t = _DIGITS.sub("#", t)
    return re.sub(r"\s+", " ", t).strip()


_ROMAN_VAL = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _page_number(text: str) -> tuple[str, int] | None:
    """Номер страницы: ("a", 12) — арабский, ("r", 4) — римский."""
    t = text.strip().strip("-–— ")
    if t.isdigit() and len(t) <= 4:
        return ("a", int(t))
    if t and _ROMAN.match(t):
        v = [_ROMAN_VAL[c] for c in t.lower()]
        return ("r", sum(-x if i + 1 < len(v) and x < v[i + 1] else x for i, x in enumerate(v)))
    return None


def _text_frame(doc: Doc) -> dict[int, tuple[float, float]]:
    """Зона колонтитулов на каждой странице: края типичной текстовой рамки документа.

    Рамка — 3-й и 97-й перцентили верха/низа строк по страницам того же размера.
    Зона — 12% высоты рамки от каждого края (внутрь) и всё, что за рамкой.
    """
    by_size: dict[tuple[float, float], list[Line]] = defaultdict(list)
    for ln in doc.lines:
        if ln.role == BODY:
            p = doc.pages[ln.page]
            by_size[(round(p.width), round(p.height))].append(ln)
    zones: dict[tuple[float, float], tuple[float, float]] = {}
    for key, lines in by_size.items():
        tops = sorted(ln.bbox[1] for ln in lines)
        bots = sorted(ln.bbox[3] for ln in lines)
        lo, hi = tops[len(tops) * 3 // 100], bots[len(bots) * 97 // 100]
        m = 0.12 * (hi - lo)
        zones[key] = (lo + m, hi - m)
    return {
        p.index: zones.get((round(p.width), round(p.height)), (0.0, p.height)) for p in doc.pages
    }


def analyze(doc: Doc) -> None:
    by_page = doc.page_lines()
    for ln in doc.lines:
        if not ln.text.strip():
            ln.role = BLANK
    _mark_running(doc, by_page)
    _mark_notice(doc, by_page)
    # служебные закладки Word/InDesign и закладки без страницы назначения — не навигация
    doc.toc = [t for t in doc.toc if not _JUNK_TOC.search(t.title) and t.title and t.page >= 0]
    doc.toc = _drop_stray_duplicates(doc.toc)
    doc.stats = _stats(doc)


# с запасом на ошибки tesseract: «цифровая коиия книги, хранящейся для иотомков»
_GOOGLE_NOTICE = re.compile(
    r"digital\s+copy\s+of\s+a\s+book\s+that\s+was\s+preserved\s+for\s+generations|"
    r"цифровая\s+ко\w{1,2}ия\s+книги,?\s+хранящейся\s+для\s+\w{0,2}отомков",
    re.I,
)


def _mark_notice(doc: Doc, by_page: dict[int, list[Line]]) -> None:
    """Уведомление Google Books (первые страницы сканов из Google/Internet Archive) — не текст
    книги: выбрасываем страницу целиком, иначе оно открывает книгу и заслоняет титул."""
    for pno in sorted(by_page)[:3]:
        body = [ln for ln in by_page[pno] if ln.role == BODY]
        if body and _GOOGLE_NOTICE.search(" ".join(ln.text for ln in body)):
            for ln in body:
                ln.role = NOTICE


def _drop_stray_duplicates(toc: list[TocEntry]) -> list[TocEntry]:
    """Закладки склеенных PDF дублируются и указывают не туда (на стр. 1). Выбрасываем
    закладку, если её страница выбивается из возрастающей последовательности (не входит в
    наибольшую неубывающую подпоследовательность) и такая же закладка есть в другом месте."""
    import bisect

    pages = [t.page for t in toc]
    # наибольшая неубывающая подпоследовательность (индексы)
    tails: list[int] = []
    tails_idx: list[int] = []
    prev = [-1] * len(pages)
    for i, p in enumerate(pages):
        k = bisect.bisect_right(tails, p)
        if k == len(tails):
            tails.append(p)
            tails_idx.append(i)
        else:
            tails[k] = p
            tails_idx[k] = i
        prev[i] = tails_idx[k - 1] if k else -1
    keep: set[int] = set()
    i = tails_idx[-1] if tails_idx else -1
    while i >= 0:
        keep.add(i)
        i = prev[i]
    seen = Counter((t.level, norm_key(t.title)) for t in toc)
    return [t for i, t in enumerate(toc) if i in keep or seen[(t.level, norm_key(t.title))] < 2]


def _edge_lines(lines: list[Line], k: int = 2) -> tuple[list[Line], list[Line]]:
    """Строки у верхнего и нижнего края текста страницы (по k «рядов» сверху и снизу)."""
    body = [ln for ln in lines if ln.role == BODY]
    rows: list[list[Line]] = []
    for ln in sorted(body, key=lambda x: x.bbox[1]):
        if rows and abs(rows[-1][0].bbox[1] - ln.bbox[1]) < 3:
            rows[-1].append(ln)
        else:
            rows.append([ln])
    top = [ln for row in rows[:k] for ln in row]
    bottom = [ln for row in rows[-k:] for ln in row] if len(rows) > k else []
    return top, bottom


def _mark_running(doc: Doc, by_page: dict[int, list[Line]]) -> None:
    """Колонтитулы и номера страниц: повторяются на многих страницах на одной высоте."""
    n_pages = len(doc.pages)
    min_rep = 3 if n_pages >= 6 else 2
    zone = _text_frame(doc)
    cand: list[tuple[Line, str]] = []  # (строка, "top"/"bottom")
    for pno, lines in by_page.items():
        top, bottom = _edge_lines(lines)
        ztop, zbot = zone[pno]
        cand += [(ln, "top") for ln in top if ln.bbox[3] <= ztop]
        cand += [(ln, "bottom") for ln in bottom if ln.bbox[1] >= zbot]

    # номера страниц: чистое число у края, и смещение (число − индекс) держится на многих страницах
    offsets: Counter[tuple[str, int]] = Counter()
    nums: list[tuple[Line, tuple[str, int]]] = []
    for ln, _ in cand:
        n = _page_number(ln.text)
        if n is not None:
            key = (n[0], n[1] - ln.page)
            nums.append((ln, key))
            offsets[key] += 1
    need = max(min_rep, round(0.05 * n_pages))
    for ln, key in nums:
        if offsets[key] >= need:
            ln.role = PAGENUM

    # колонтитулы: одинаковый ключ на одной высоте (±2% высоты) на нескольких страницах
    groups: dict[tuple[str, str], list[Line]] = defaultdict(list)
    for ln, edge in cand:
        if ln.role != BODY:
            continue
        key = norm_key(ln.text)
        if sum(ch.isalpha() for ch in key) < 3:
            continue  # числа и обрывки — это ячейки таблиц и код, а не колонтитулы
        groups[(edge, key)].append(ln)
    # 1) кандидаты — ключи, повторённые на min_rep+ страницах;
    # 2) у края есть «своя» высота колонтитула (мода по всем кандидатам) — подзаголовок,
    #    случайно оказавшийся вверху страниц, стоит ниже и не проходит;
    # 3) колонтитулы на этом краю есть хотя бы на 30% страниц — иначе это повторы в таблицах.
    picked: dict[str, list[Line]] = defaultdict(list)
    for (edge, _), lines in groups.items():
        if len({ln.page for ln in lines}) >= min_rep:
            picked[edge] += lines
    for edge, lines in picked.items():
        ys: Counter[int] = Counter(round(ln.bbox[1] / 2) for ln in lines)
        mode = ys.most_common(1)[0][0] * 2
        h = statistics.median(doc.pages[ln.page].height for ln in lines)
        # скан «гуляет» по высоте и кегль по OCR приблизителен — допуски шире
        ocr = sum(1 for ln in lines if doc.pages[ln.page].ocr) > len(lines) / 2
        # кегль OCR — оценка (по плотности знаков, а колонтитул бывает вразрядку): не фильтр
        ytol, stol = (0.04, 1e9) if ocr else (0.015, 0.0)
        hits = [ln for ln in lines if abs(ln.bbox[1] - mode) <= ytol * h]
        if not hits:
            continue
        # и тем же кеглем: «Глава 1» крупным шрифтом на месте колонтитула — заголовок главы
        size = Counter(ln.size for ln in hits).most_common(1)[0][0]
        stol = max(0.6, stol * size)
        hits = [ln for ln in hits if abs(ln.size - size) <= stol]
        if len({ln.page for ln in hits}) < 0.3 * n_pages:
            continue
        for ln in hits:
            ln.role = HEADER
        # край подтверждён: колонтитул с названием текущего раздела (меняется каждые
        # пару страниц, повторов мало) — та же высота, тот же кегль, у края
        for ln, e in cand:
            if (
                e == edge
                and ln.role == BODY
                and abs(ln.bbox[1] - mode) <= ytol * h
                and abs(ln.size - size) <= stol
            ):
                ln.role = HEADER


def _stats(doc: Doc) -> dict:
    sizes: Counter[float] = Counter()
    fonts: Counter[str] = Counter()
    cyr = lat = 0
    for ln in doc.lines:
        if ln.role != BODY:
            continue
        for s in ln.spans:
            n = len(s.text.strip())
            sizes[round(s.size, 1)] += n
            fonts[s.font] += n
            for ch in s.text:
                if "а" <= ch.lower() <= "я" or ch in "ёЁ":
                    cyr += 1
                elif "a" <= ch.lower() <= "z":
                    lat += 1
    scanned = sum(p.scanned for p in doc.pages)
    # испорченный слой: буквы есть, но почти не латиница/кириллица («²ÖÃÂÍÑÄ» — шрифт
    # со своей кодировкой без ToUnicode). Греческие/математические — немного, не мешают.
    good: Counter[int] = Counter()
    alpha: Counter[int] = Counter()
    for ln in doc.lines:
        if ln.role != BODY:
            continue
        for ch in ln.text:
            if ch == "\ufffd":  # глиф без Unicode
                alpha[ln.page] += 1
            elif ch.isalpha():
                alpha[ln.page] += 1
                lo = ch.lower()
                if "a" <= lo <= "z" or "а" <= lo <= "я" or lo == "ё":
                    good[ln.page] += 1
    garbled = sum(1 for p, n in alpha.items() if n >= 50 and good[p] / n < 0.6)
    text_pages = sum(1 for n in alpha.values() if n >= 50) or 1
    roles = Counter(ln.role for ln in doc.lines)
    return {
        "pages": len(doc.pages),
        "scanned_pages": scanned,
        "scanned": scanned > len(doc.pages) / 2,
        "garbled_pages": garbled,
        "garbled": garbled > 0.3 * text_pages,
        "body_size": sizes.most_common(1)[0][0] if sizes else 0,
        "body_font": fonts.most_common(1)[0][0] if fonts else "",
        "sizes": [[s, n] for s, n in sizes.most_common(12)],
        "lang": "ru" if cyr > 0.3 * (cyr + lat) else "en",
        "roles": dict(roles),
        "toc_entries": len(doc.toc),
    }
