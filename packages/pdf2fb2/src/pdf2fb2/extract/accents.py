"""Диакритика отдельно от буквы (T6, этап 23h): «G¨ulc¸ehre» → «Gülçehre», «Призн ´аюсь» →
«Признáюсь», «˙x» → «ẋ» — без моделей, по положению знаков на странице.

Откуда берётся. TeX (и не только) ставит над буквой отдельный глиф знака — кегельный «¨»,
«´», «ˇ» — и сдвигает его на букву; текстовый слой отдаёт его отдельным символом рядом
с буквой, а MuPDF ещё и вставляет пробел, если знак сдвинут назад («Призн ´аюсь»).

Что делается. Знак, середина которого по горизонтали стоит над соседней буквой (до неё или
после, через вставленный пробел), становится комбинирующим знаком этой буквы (NFC: «ü»,
«ç», а где готовой буквы нет — буква и знак). Обратная кавычка «`» и «´» как апостроф
(«People`s», «`Okay»), «`код`» в моноширинном тексте над буквой не стоят — остаются как
были. Пробел, вставленный извлечением рядом со знаком, убирается, если буква под знаком стоит
вплотную к соседнему знаку («( ˙x)» → «(ẋ)»).
"""

from __future__ import annotations

import logging
import unicodedata

import pymupdf

log = logging.getLogger(__name__)

FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP

# кегельный знак → комбинирующий
COMBINING = {
    "\u00a8": "\u0308",  # ¨
    "\u00b4": "\u0301",  # ´
    "`": "\u0300",
    "\u02c6": "\u0302",  # ˆ
    "\u02dc": "\u0303",  # ˜
    "\u00af": "\u0304",  # ¯
    "\u02d8": "\u0306",  # ˘
    "\u02d9": "\u0307",  # ˙
    "\u02da": "\u030a",  # ˚
    "\u02dd": "\u030b",  # ˝
    "\u02c7": "\u030c",  # ˇ
    "\u00b8": "\u0327",  # ¸
    "\u02db": "\u0328",  # ˛
}
BELOW = {"\u00b8", "\u02db"}  # седиль и огонек TeX ставит после буквы
DOTLESS = {"ı": "i", "ȷ": "j"}  # «na¨ıve»: знак над i без точки
SLACK = 0.05  # допуск «над буквой», доля кегля
GLUE = 0.15  # буквы по сторонам вставленного пробела — вплотную, доля кегля


def suspect(text: str) -> bool:
    return any(c in COMBINING for c in text)


def compose_line(chars: list[dict], size: float) -> list[tuple[int, str]] | None:
    """Символы строки rawdict (`c`, `bbox`, `span` — номер span) → [(span, символ)] после
    сведения знаков с буквами; None — сводить нечего."""
    out = [[c["span"], c["c"]] for c in chars]
    drop: set[int] = set()
    tol = SLACK * size

    def letter(j: int) -> bool:
        return 0 <= j < len(chars) and j not in drop and chars[j]["c"].isalpha()

    def over(j: int, x: float) -> bool:
        b = chars[j]["bbox"]
        return b[0] - tol <= x <= b[2] + tol

    for i, c in enumerate(chars):
        if c["c"] not in COMBINING:
            continue
        x = (c["bbox"][0] + c["bbox"][2]) / 2
        nxt = i + 1
        gap = None
        if nxt < len(chars) and chars[nxt]["c"] == " " and i + 2 < len(chars):
            gap, nxt = nxt, i + 2  # пробел, вставленный извлечением после знака
        prv = i - 1
        if prv >= 0 and chars[prv]["c"] == " " and prv - 1 >= 0:
            prv_gap, prv = prv, prv - 1
        else:
            prv_gap = None
        order = [prv, nxt] if c["c"] in BELOW else [nxt, prv]
        base = next((j for j in order if letter(j) and over(j, x)), None)
        if base is None:
            continue
        mark = COMBINING[c["c"]]
        b = DOTLESS.get(out[base][1], out[base][1])
        out[base][1] = unicodedata.normalize("NFC", b + mark)
        drop.add(i)
        # пробел, которого в наборе нет: «Призн ´аюсь», «( ˙x)» — знаки по сторонам вплотную
        for sp, left, right in ((gap, i - 1, nxt), (prv_gap, prv, i + 1)):
            if sp is None or base not in (left, right) or left < 0 or chars[left]["c"].isspace():
                continue
            if chars[right]["bbox"][0] - chars[left]["bbox"][2] < GLUE * size:
                drop.add(sp)
    if not drop:
        return None
    return [(s, ch) for k, (s, ch) in enumerate(out) if k not in drop]


def fix_page(pg: pymupdf.Page) -> dict[tuple, str]:
    """Сведённый текст span страницы: (шрифт, x0, x1, низ, прежний текст) → новый текст."""
    fixes: dict[tuple, str] = {}
    raw = pg.get_text("rawdict", flags=FLAGS)
    for b in raw["blocks"]:
        for ln in b.get("lines", []):
            spans = [s for s in ln["spans"] if s["chars"]]
            if not any(suspect(c["c"]) for s in spans for c in s["chars"]):
                continue
            chars = [dict(c, span=k) for k, s in enumerate(spans) for c in s["chars"]]
            size = max(s["size"] for s in spans)
            res = compose_line(chars, size)
            if res is None:
                continue
            texts = ["" for _ in spans]
            for k, ch in res:
                texts[k] += ch
            for k, s in enumerate(spans):
                old = "".join(c["c"] for c in s["chars"])
                if texts[k] != old:
                    key = (s["font"], round(s["bbox"][0], 1), round(s["bbox"][2], 1))
                    fixes[key + (round(s["bbox"][3], 1), old)] = texts[k]
    return fixes


def repair(doc, pdf) -> int:
    """Свести диакритику с буквами в IR (`model.ir.Doc`) по PDF `pdf` (путь или открытый
    документ). Распознанные страницы не трогает; повторный вызов ничего не меняет (у span
    со сведённым текстом прежний ключ не совпадёт) — нужно и для IR из кэша."""
    ocr = {p.index for p in doc.pages if p.ocr}
    pages: dict[int, list] = {}
    for ln in doc.lines:
        if ln.page not in ocr and suspect(ln.text):
            pages.setdefault(ln.page, []).append(ln)
    if not pages:
        return 0
    src = pdf if isinstance(pdf, pymupdf.Document) else pymupdf.open(pdf)
    changed = 0
    dropped: set[int] = set()
    for pno, lines in pages.items():
        try:
            fixes = fix_page(src[pno])
        except Exception:  # noqa: BLE001 — сведение знаков не должно ронять книгу
            log.warning("диакритика стр. %d не сведена", pno + 1, exc_info=True)
            continue
        if not fixes:
            continue
        for ln in lines:
            keep = []
            for sp in ln.spans:
                k = (sp.font, sp.x0, sp.x1, sp.y1, sp.text)
                if k in fixes:
                    sp.text = fixes[k]
                    changed += 1
                if sp.text:
                    keep.append(sp)
            ln.spans = keep
            if not keep:
                dropped.add(id(ln))
    if dropped:
        doc.lines = [ln for ln in doc.lines if id(ln) not in dropped]
    return changed
