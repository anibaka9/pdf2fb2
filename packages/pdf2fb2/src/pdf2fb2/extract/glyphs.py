"""Символы, которые текстовый слой отдаёт неверно (T3, этап 23f): U+FFFD и символы частного
использования (PUA) — по имени глифа в самом PDF, без моделей.

Откуда они берутся. У шрифта нет ToUnicode для части кодов, и MuPDF берёт Unicode по имени
глифа; имени он не знает — получается U+FFFD («afii10017small» — капитель Charter у МЦНМО,
«summationdisplay», «parenleftbig» у шрифтов формул TeX), а имя вида «uniF639» даёт символ
частного использования (старинные цифры Charter, куски больших скобок «parenlefttp»).

Что делается. Для каждого такого символа находится его код в шрифте (U+FFFD — повторным
извлечением с `TEXT_USE_CID_FOR_UNKNOWN_UNICODE`, символ частного использования — обратным
поиском по именам кодировки шрифта или по cmap встроенной программы шрифта), имя глифа
(`/Differences` кодировки, встроенная кодировка программы Type1/CFF, имена глифов TrueType)
и по имени — настоящий символ: список глифов Adobe, суффиксы начертаний («.oldstyle»,
«small», «.sc»), имена шрифтов формул TeX, известные раскладки частного использования
(старинные цифры и капитель Adobe, куски скобок Symbol, Wingdings). Старинная цифра
с бессмысленным именем («uniF639») стоит на коде обычной цифры — по нему и берётся цифра.
Не вышло — символ остаётся как был (проверка «символы» его покажет); глифы шрифтов
рисования TeX (линии `picture`, стрелки xy-pic) — не текст, они убираются.
"""

from __future__ import annotations

import io
import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

import pymupdf

log = logging.getLogger(__name__)

FFFD = "\ufffd"
FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP

# шрифты рисования TeX: глифы — отрезки линий, дуги, стрелки диаграмм, а не буквы
DRAWING_FONT = re.compile(r"^(LINEW?10|LCIRCLEW?10|XY[A-Z]+\d+)$")

# куски больших скобок и прочее частного использования Adobe Symbol — в Unicode есть
# свои символы (U+239B…), их и ставим
PUA_SYMBOL = {
    0xF8E6: "\u23d0",
    0xF8E7: "\u23af",
    0xF8E8: "®",
    0xF8E9: "©",
    0xF8EA: "™",
    0xF8EB: "\u239b",
    0xF8EC: "\u239c",
    0xF8ED: "\u239d",
    0xF8EE: "\u23a1",
    0xF8EF: "\u23a2",
    0xF8F0: "\u23a3",
    0xF8F1: "\u23a7",
    0xF8F2: "\u23a8",
    0xF8F3: "\u23a9",
    0xF8F4: "\u23aa",
    0xF8F5: "\u23ae",
    0xF8F6: "\u239e",
    0xF8F7: "\u239f",
    0xF8F8: "\u23a0",
    0xF8F9: "\u23a4",
    0xF8FA: "\u23a5",
    0xF8FB: "\u23a6",
    0xF8FC: "\u23ab",
    0xF8FD: "\u23ac",
    0xF8FE: "\u23ad",
}

# Wingdings (символьный TrueType: код c → U+F000+c) — маркеры списков
WINGDINGS = {
    0x6C: "●",
    0x6D: "❍",
    0x6E: "■",
    0x6F: "□",
    0x71: "❑",
    0x72: "❒",
    0x73: "⬧",
    0x74: "⧫",
    0x75: "◆",
    0x76: "❖",
    0x77: "⬥",
    0xA1: "○",
    0xA4: "◉",
    0xA7: "▪",
    0xD8: "➢",
    0xE8: "➔",
    0xFC: "✔",
    0xFE: "☑",
}

# имена глифов шрифтов формул TeX (CMEX, MathDesign, Latin Modern) после снятия размера
TEX_NAMES = {
    "summation": "∑",
    "product": "∏",
    "coproduct": "∐",
    "integral": "∫",
    "bigintegral": "∫",
    "contintegral": "∮",
    "union": "∪",
    "intersection": "∩",
    "unionmulti": "⊎",
    "unionsq": "⊔",
    "logicaland": "∧",
    "logicalor": "∨",
    "circleplus": "⊕",
    "circlemultiply": "⊗",
    "circledot": "⊙",
    "radical": "√",
    "radicalbt": "√",
    "angbracketleft": "⟨",
    "angbracketright": "⟩",
    "floorleft": "⌊",
    "floorright": "⌋",
    "ceilingleft": "⌈",
    "ceilingright": "⌉",
    "vextendsingle": "|",
    "vextenddouble": "‖",
    "slash": "/",
    "backslash": "\\",
    "barex": "|",
    "bardblex": "‖",
    "arrowvert": "|",
    "Arrowvert": "‖",
    "varint": "∫",
    "dispvarint": "∫",
    "iint": "∬",
    "dispiint": "∬",
    "iiint": "∭",
    "dispiiint": "∭",
    "oint": "∮",
    "dispoint": "∮",
    "hatwide": "^",
    "tildewide": "~",
}
# куски составных знаков без своего смысла: верх и стойка большого корня, концы
# горизонтальной фигурной скобки, черта «↦» — не символы, убираются
TEX_DROP = re.compile(r"^(radicalvertex|radicaltp|bracehtip\w+|mapstochar|radicalex)$")
DROP = "\0"  # «убрать символ» в ответе _from_name
SPACE_GAP = 0.2  # промежуток между глифами от 0.2 кегля — пробел между словами
# OMX (CMEX): код 0 — «parenleftbig», а в CFF код 0 не кодируется
CMEX_ZERO = "("
DOUBLE_STRUCK = {"C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ", "R": "ℝ", "Z": "ℤ"}
# размер и вариант глифа формулы: parenleftbigg, summationdisplay, radicallow, …version2
_TEX_SIZE = re.compile(r"(?:big|Big|bigg|Bigg|text|display|low|version\d+|\d+)+$")
# суффиксы начертаний имени без точки: «zerooldstyle», «Asmall», «onefitted»
_STYLE = re.compile(r"(oldstyle|small|fitted|superior|inferior|taboldstyle)$")


def _agl(name: str) -> str:
    from fontTools import agl  # noqa: PLC0415 — нужен только книгам с такими символами

    try:
        return agl.toUnicode(name)
    except Exception:
        return ""


def _pua(ch: str) -> bool:
    o = ord(ch)
    return 0xE000 <= o <= 0xF8FF or o >= 0xF0000


def _clean(t: str) -> str:
    """Годный результат: есть, без частного использования и U+FFFD."""
    return t if t and FFFD not in t and not any(_pua(c) for c in t) else ""


def from_pua(ch: str) -> str:
    """Известная раскладка частного использования: старинные цифры и капитель Adobe
    («zerooldstyle», «Asmall» по списку глифов Adobe), куски скобок Symbol."""
    o = ord(ch)
    if o in PUA_SYMBOL:
        return PUA_SYMBOL[o]
    from fontTools import agl  # noqa: PLC0415

    for name, uvs in agl.LEGACY_AGL2UV.items():
        if uvs == [o]:
            return _from_name(name, pua=False)
    return ""


def _from_name(name: str, pua: bool = True) -> str:
    """Имя глифа → символ(ы) или ''."""
    if not name or name == ".notdef":
        return ""
    if TEX_DROP.match(name):
        return DROP
    base, _, suffix = name.partition(".")
    t = _agl(base)
    small = suffix in ("sc", "smcp", "c2sc") or base.endswith("small")
    if not _clean(t):
        m = _STYLE.search(base)
        if m:
            t = _agl(base[: m.start()])
    if not _clean(t) and base.endswith("bbb") and len(base) == 4:
        t = DOUBLE_STRUCK.get(base[0]) or (
            unicodedata.lookup(f"MATHEMATICAL DOUBLE-STRUCK CAPITAL {base[0]}")
            if base[0].isupper()
            else ""
        )
    if not _clean(t) and base.endswith("cal") and len(base) == 4 and base[0].isupper():
        t = _script(base[0])
    if not _clean(t):
        stem = _TEX_SIZE.sub("", base)
        # «a0», «d54» шрифтов рисования — не «a» и «d»: снимаем размер только у длинных имён
        if base in TEX_NAMES:
            t = TEX_NAMES[base]
        elif stem != base and len(stem) >= 4:
            t = TEX_NAMES.get(stem) or _agl(stem)
    if t and pua and len(t) == 1 and _pua(t):
        t = from_pua(t)
    t = _clean(t)
    return t.lower() if small else t


def _script(letter: str) -> str:
    for name in (f"SCRIPT CAPITAL {letter}", f"MATHEMATICAL SCRIPT CAPITAL {letter}"):
        try:
            return unicodedata.lookup(name)
        except KeyError:
            continue
    return ""


# --- шрифты страницы ------------------------------------------------------------


@dataclass
class Font:
    xref: int
    name: str  # как в span: без префикса подмножества, обрезано как у MuPDF
    simple: bool
    symbolic: bool
    names: dict[int, str] = field(default_factory=dict)  # код → имя глифа
    widths: dict[int, float] = field(default_factory=dict)  # код → ширина /1000
    uni: dict[int, str] = field(default_factory=dict)  # Unicode (из cmap программы) → имя

    def glyph(self, code: int) -> str:
        return self.names.get(code, "")


def pdf_name(raw: str) -> str:
    """Имя PDF без экранирования: `#XX` — байт XX (ISO 32000, 7.3.5): `a#2Esc` → `a.sc`."""
    if "#" not in raw:
        return raw
    return re.sub(r"#([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), raw)


def _differences(doc: pymupdf.Document, xref: int) -> dict[int, str]:
    kind, val = doc.xref_get_key(xref, "Encoding")
    if kind == "xref":
        kind, val = doc.xref_get_key(int(val.split()[0]), "Differences")
    elif kind == "dict":
        m = re.search(r"/Differences\s*(\[.*?\])", val, re.S)
        kind, val = ("array", m.group(1)) if m else ("null", "")
    else:
        return {}
    if kind != "array":
        return {}
    out: dict[int, str] = {}
    code = 0
    for tok in re.findall(r"/[^\s/\[\]<>()]+|\d+", val):
        if tok[0] == "/":
            out[code] = pdf_name(tok[1:])
            code += 1
        else:
            code = int(tok)
    return out


def _widths(doc: pymupdf.Document, xref: int) -> dict[int, float]:
    kind, first = doc.xref_get_key(xref, "FirstChar")
    wk, wv = doc.xref_get_key(xref, "Widths")
    if kind != "int":
        return {}
    if wk == "xref":
        wv = doc.xref_object(int(wv.split()[0]))
    nums = re.findall(r"-?\d+(?:\.\d+)?", wv)
    return {int(first) + i: float(n) for i, n in enumerate(nums)}


def _program(doc: pymupdf.Document, xref: int, font: Font) -> None:
    """Встроенная программа шрифта: кодировка Type1/CFF (коды без /Differences), имена глифов
    и cmap TrueType/OpenType (символ частного использования → имя глифа)."""
    try:
        _, ext, _, buf = doc.extract_font(xref)
    except Exception:
        return
    if not buf:
        return
    try:
        if ext in ("pfa", "pfb"):
            head = buf.split(b"eexec", 1)[0].decode("latin-1")
            for code, name in re.findall(r"dup\s+(\d+)\s*/([^\s/]+)\s+put", head):
                font.names.setdefault(int(code), name)
        elif ext == "cff":
            from fontTools.cffLib import CFFFontSet  # noqa: PLC0415

            cff = CFFFontSet()
            cff.decompile(io.BytesIO(buf), None)
            enc = cff[cff.fontNames[0]].Encoding
            if isinstance(enc, list):
                for code, name in enumerate(enc):
                    if name and name != ".notdef":
                        font.names.setdefault(code, name)
        elif ext in ("ttf", "otf"):
            from fontTools.ttLib import TTFont  # noqa: PLC0415

            tt = TTFont(io.BytesIO(buf), lazy=True)
            cmap = tt.getBestCmap() or {}
            font.uni = {u: n for u, n in cmap.items() if 0xE000 <= u <= 0xF8FF}
            if font.symbolic and not font.names:
                for u, n in cmap.items():
                    if 0xF000 <= u <= 0xF0FF:
                        font.names.setdefault(u - 0xF000, n)
    except Exception:
        return


def page_fonts(doc: pymupdf.Document, pno: int, cache: dict[int, Font]) -> dict[str, list[Font]]:
    out: dict[str, list[Font]] = {}
    for xref, _ext, typ, base, *_ in doc.get_page_fonts(pno):
        if xref not in cache:
            name = base[:31].split("+", 1)[-1] if base else ""
            desc_flags = 0
            fk, fv = doc.xref_get_key(xref, "FontDescriptor")
            if fk == "xref":
                k, v = doc.xref_get_key(int(fv.split()[0]), "Flags")
                desc_flags = int(v) if k == "int" else 0
            f = Font(
                xref,
                name,
                simple=typ in ("Type1", "MMType1", "TrueType", "Type3"),
                symbolic=bool(desc_flags & 4),
            )
            if f.simple:
                f.names = _differences(doc, xref)
                f.widths = _widths(doc, xref)
            _program(doc, xref, f)
            cache[xref] = f
        f = cache[xref]
        out.setdefault(f.name, []).append(f)
        out.setdefault(f"Type3 ({xref} 0 R)", []).append(f)
    return out


# --- символы страницы -------------------------------------------------------------


def _candidates(fonts: dict[str, list[Font]], name: str) -> list[Font]:
    """Шрифты страницы под именем span. MuPDF называет span то по /BaseFont, то по имени
    внутри программы шрифта («SyntholdSerif» при «SyntholdSerif Bold») — тогда по началу."""
    if name in fonts:
        return fonts[name]
    n = _norm(name)
    out = {
        f.xref: f
        for k, v in fonts.items()
        if k and (_norm(k).startswith(n) or n.startswith(_norm(k)))
        for f in v
    }
    return list(out.values())


def _norm(name: str) -> str:
    return re.sub(r"[\s_,-]", "", name).lower()


def _key(font: str, origin) -> tuple[str, float, float]:
    return font, round(origin[0], 1), round(origin[1], 1)


def _resolve_unknown(code: int, fonts: list[Font], width: float, size: float) -> str:
    """U+FFFD с кодом `code`: имя глифа у шрифтов страницы с этим именем; разошлись — по
    ширине глифа."""
    found: dict[str, list[float]] = {}
    for f in fonts:
        t = _from_name(f.glyph(code))
        if not t and code == 0 and f.name.startswith("CMEX"):
            t = CMEX_ZERO
        if t:
            w = f.widths.get(code)
            found.setdefault(t, []).append(abs(w * size / 1000 - width) if w else 1e9)
    if len(found) == 1:
        return next(iter(found))
    if found:
        return min(found, key=lambda t: min(found[t]))
    return ""


def _resolve_pua(ch: str, fonts: list[Font]) -> str:
    """Символ частного использования: имя глифа у шрифтов страницы; имя ничего не говорит
    («uniF639»), а глиф стоит на коде цифры — эта цифра; иначе известные раскладки."""
    o = ord(ch)
    found: set[str] = set()
    for f in fonts:
        if f.uni.get(o):
            t = _from_name(f.uni[o])
            if t:
                found.add(t)
        if 0xF000 <= o <= 0xF0FF and "wingdings" in f.name.lower():
            t = WINGDINGS.get(o - 0xF000, "")
            if t:
                found.add(t)
        for code, name in f.names.items():
            if [ord(c) for c in _agl(name.partition(".")[0]) or ""] != [
                o
            ] and name != f"uni{o:04X}":
                continue
            t = _from_name(name)
            if not t and 0x30 <= code <= 0x39 and not (f.symbolic and o - 0xF000 == code):
                t = chr(code)
            if t:
                found.add(t)
    if len(found) == 1:
        return found.pop()
    if found:
        return ""
    return from_pua(ch)


def fix_page(doc: pymupdf.Document, pno: int, cache: dict[int, Font]) -> dict[tuple, str]:
    """Починенный текст span страницы `pno` с U+FFFD или символами частного использования:
    (шрифт, x0, x1, низ, прежний текст) → новый текст (пустой — span убрать)."""
    pg = doc[pno]
    raw = pg.get_text("rawdict", flags=FLAGS)
    spans = [
        s
        for b in raw["blocks"]
        for ln in b.get("lines", [])
        for s in ln["spans"]
        if any(c["c"] == FFFD or _pua(c["c"]) for c in s["chars"])
        for s in [dict(s, dir=tuple(round(x, 3) for x in ln["dir"]))]
    ]
    if not spans:
        return {}
    fonts = page_fonts(doc, pno, cache)
    # код глифа U+FFFD — из извлечения с кодами вместо U+FFFD, символ к символу по шрифту и
    # точке начала; в одной точке бывает несколько символов (поворот, нулевая ширина) —
    # тогда по порядку
    codes: dict[tuple, int] = {}
    where: dict[int, tuple] = {}
    if any(c["c"] == FFFD for s in spans for c in s["chars"]):
        cid = pg.get_text("rawdict", flags=FLAGS | pymupdf.TEXT_USE_CID_FOR_UNKNOWN_UNICODE)
        for page, store in ((cid, codes), (raw, None)):
            seen: dict[tuple, int] = {}
            for b in page["blocks"]:
                for ln in b.get("lines", []):
                    for sp in ln["spans"]:
                        for c in sp["chars"]:
                            k = _key(sp["font"], c["origin"])
                            seen[k] = seen.get(k, -1) + 1
                            if store is None:
                                where[id(c)] = (*k, seen[k])
                            else:
                                store[(*k, seen[k])] = ord(c["c"])
    out: dict[tuple, str] = {}
    for s in spans:
        cands = _candidates(fonts, s["font"])
        drawing = bool(DRAWING_FONT.match(s["font"]))
        old = "".join(c["c"] for c in s["chars"])
        new = []
        prev = None
        for c in s["chars"]:
            ch = c["c"]
            # пробелы между словами — промежутком без глифа пробела; MuPDF ставит их сам, но
            # не у глифов без Unicode («Номинация«Студентыиаспиранты»»): ставим по промежутку
            if (
                prev is not None
                and s["dir"] == (1.0, 0.0)
                and (bad(ch) or bad(prev["c"]))
                and c["bbox"][0] - prev["bbox"][2] >= SPACE_GAP * s["size"]
                and new
                and not new[-1].endswith(" ")
                and ch != " "
            ):
                new.append(" ")
            prev = c
            if ch == FFFD:
                code = codes.get(where.get(id(c), ()))
                w = c["bbox"][2] - c["bbox"][0]
                # код простого шрифта — байт; больше — MuPDF вернул не код, а символ
                ok = code is not None and (code < 256 or not all(f.simple for f in cands))
                t = _resolve_unknown(code, cands, w, s["size"]) if ok else ""
                new.append("" if drawing or t == DROP else t or ch)
            elif _pua(ch):
                t = _resolve_pua(ch, cands)
                new.append("" if t == DROP else t or ch)
            else:
                new.append(ch)
        text = "".join(new)
        if text != old:
            b = s["bbox"]
            out[(s["font"], round(b[0], 1), round(b[2], 1), round(b[3], 1), old)] = text
    return out


def bad(text: str) -> bool:
    return any(c == FFFD or _pua(c) for c in text)


def fix_spans(
    pdf: pymupdf.Document,
    pages: dict[int, list],
    cache: dict[int, Font] | None = None,
    on_drop: Callable | None = None,
) -> int:
    """Починить span IR (`model.ir.Span`) по страницам: `pages` — номер страницы → строки
    (`Line`) этой страницы с плохими символами. Возвращает, сколько span изменено."""
    cache = {} if cache is None else cache
    changed = 0
    for pno, lines in pages.items():
        try:
            fixes = fix_page(pdf, pno, cache)
        except Exception:  # noqa: BLE001 — починка символов не должна ронять книгу: страница как есть
            log.warning("символы стр. %d не починены", pno + 1, exc_info=True)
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
            if not keep and on_drop:
                on_drop(ln)
    return changed


def repair(doc, pdf) -> int:
    """Починить символы текстового слоя в IR (`model.ir.Doc`) по PDF `pdf` (путь или открытый
    документ). Распознанные страницы не трогает; повторный вызов ничего не портит — нужно и
    для IR из кэша, извлечённого до этой починки."""
    ocr = {p.index for p in doc.pages if p.ocr}
    pages: dict[int, list] = {}
    for ln in doc.lines:
        if ln.page not in ocr and bad(ln.text):
            pages.setdefault(ln.page, []).append(ln)
    if not pages:
        return 0
    src = pdf if isinstance(pdf, pymupdf.Document) else pymupdf.open(pdf)
    dropped: set[int] = set()
    n = fix_spans(src, pages, on_drop=lambda ln: dropped.add(id(ln)))
    if dropped:
        doc.lines = [ln for ln in doc.lines if id(ln) not in dropped]
    return n
