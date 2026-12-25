"""IR источника: страницы, строки со шрифтами и координатами, закладки, статистика.

Строит его этап 3 (`extract.textlayer`, распознавание — `extract.ocr`). Опорная единица
происхождения — строка PDF (`p0028l012`): каждая строка в итоге либо попадает в книгу ровно
один раз, либо выбрасывается правилом с явной причиной (`role`).
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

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

# шрифты формул TeX (math italic, symbols, extensions: CMMI10, SCBSY10, LMMathItalic…),
# AMS, Word (Cambria Math), STIX; у Symbol считаем не-маркеры
_MATH_FONT = re.compile(
    r"^(?:[A-Z]{6}\+)?(?:\w*?(?:MI|SY|EX)\d+$|MSAM|MSBM|EUFM|EUSM|EUEX|LMMath|STIXMath|"
    r"STIXGeneral-Italic|CambriaMath|Cambria-Math|Cambria Math|XITSMath|Asana|rsfs|esint|wasy)",
    re.I,
)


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
            re.search(r"mono|courier|tt\d+(?![a-z])|consol", self.font, re.I)
        )

    @property
    def math(self) -> bool:
        """Шрифт формул (TeX math italic, символы, AMS, Cambria Math…), не моноширинный."""
        if self.mono or re.search(r"TT|Mono|Courier|Consol", self.font):
            return False  # CMTTSY10 и подобные — моноширинный код, не формула
        return bool(_MATH_FONT.match(self.font)) or (
            self.font.startswith("Symbol") and self.text.strip() != "•"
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
