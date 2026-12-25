"""Синтетика (`synth.py`): шрифт со старинными цифрами в символах частного использования и
«скан» с чужим текстовым слоем.

Старинные цифры. Шрифт TrueType (Liberation Serif) дополняется глифами `zero.oldstyle` …
`nine.oldstyle` — контуры обычных цифр, уменьшенные до высоты строчных (0 1 2), опущенные
ниже строки (3 4 5 7 9) или как есть (6 8), — и в cmap им даются коды частного
использования (по умолчанию U+F630…, как у шрифта «Мёбиуса»). Текст набирается этими
кодами: на странице — старинные цифры, в текстовом слое — символы частного использования.

Скан. Страница чистого PDF рисуется в серую картинку (поворот, шум, размытие, JPEG), под
неё — невидимый текстовый слой. Слой либо из слов чистой страницы с внесёнными ошибками
распознавания (`corrupt`: замены букв, как у слоя IA по дореформенному тексту, склейки
слов, «¬» на переносе, пропавшие строки), либо распознанный tesseract с чужим языком
(`tesseract:eng` — настоящие ошибки другого движка), либо слоя нет вовсе (`none` — скан без
слоя: текст даёт только наш OCR).
"""

from __future__ import annotations

import io
import random
import subprocess
import tempfile
from pathlib import Path

import pymupdf

DIGITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
LOW = {0, 1, 2}  # высотой строчных
DESC = {3, 4, 5, 7, 9}  # ниже строки


def oldstyle_font(src: Path, dst: Path, pua: int = 0xF630) -> Path:
    """TTF → TTF с глифами старинных цифр на кодах `pua`…`pua+9`."""
    from fontTools.pens.recordingPen import DecomposingRecordingPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTFont

    if dst.exists():
        return dst
    f = TTFont(str(src))
    gs = f.getGlyphSet()
    cmap = f.getBestCmap()
    glyf, hmtx = f["glyf"], f["hmtx"]
    xh = getattr(f["OS/2"], "sxHeight", 0) or int(f["head"].unitsPerEm * 0.45)
    cap = getattr(f["OS/2"], "sCapHeight", 0) or int(f["head"].unitsPerEm * 0.66)
    k = xh / cap * 1.06
    order = list(f.getGlyphOrder())
    for d, name in enumerate(DIGITS):
        base = cmap[ord("0") + d]
        rec = DecomposingRecordingPen(gs)
        gs[base].draw(rec)
        pen = TTGlyphPen(None)
        if d in LOW:
            tr = (1, 0, 0, k, 0, 0)
        elif d in DESC:
            tr = (1, 0, 0, 0.98, 0, -(cap * 1.04 - xh))
        else:
            tr = (1, 0, 0, 1, 0, 0)
        rec.replay(TransformPen(pen, tr))
        new = f"{name}.oldstyle"
        order.append(new)
        glyf.glyphOrder = order
        glyf[new] = pen.glyph()
        hmtx[new] = hmtx[base]
    f.setGlyphOrder(order)
    for t in f["cmap"].tables:
        if t.isUnicode():
            for d, name in enumerate(DIGITS):
                t.cmap[pua + d] = f"{name}.oldstyle"
    f["maxp"].numGlyphs = len(order)
    if "post" in f and f["post"].formatType == 2.0:
        f["post"].extraNames = []
        f["post"].mapping = {}
    for rec in f["name"].names:
        if rec.nameID in (1, 3, 4, 6):
            rec.string = str(rec.toUnicode()).replace("Liberation", "Synthold").replace(" ", "")
    dst.parent.mkdir(parents=True, exist_ok=True)
    f.save(str(dst))
    return dst


def save_fixed(doc: pymupdf.Document, out: Path) -> None:
    """Сохранить PDF побайтно одинаково при том же сиде: без дат и случайного id."""
    d = "D:20240101000000"
    doc.set_metadata(
        {"producer": "pdf2fb2 synth", "creator": "pdf2fb2 synth", "creationDate": d, "modDate": d}
    )
    doc.save(out, garbage=3, deflate=True, no_new_id=True)


def to_pua(s: str, pua: int) -> str:
    return "".join(chr(pua + ord(c) - 48) if "0" <= c <= "9" else c for c in s)


# --- скан ---------------------------------------------------------------------------------

# замены букв чужого OCR: дореформенные буквы и похожие по начертанию
_SUBST_RU = {
    "ѣ": ["Ъ", "ь", "$", "Ь"],
    "і": ["i", "1", "l"],
    "ъ": ["ь", "Ъ", "ъ", ""],
    "е": ["с", "е", "о"],
    "и": ["н", "п", "и"],
    "п": ["и", "н"],
    "ш": ["ш", "щ", "т"],
    "о": ["о", "0", "с"],
    "в": ["в", "п", "к"],
    "з": ["з", "3"],
    "ы": ["ьі", "ы"],
    "д": ["д", "л"],
    "м": ["м", "ш"],
}
_SUBST_EN = {
    "e": ["c", "o"],
    "l": ["1", "I"],
    "i": ["l", "1"],
    "h": ["b", "li"],
    "m": ["rn", "in"],
    "n": ["u", "ii"],
    "a": ["a", "o", "s"],
    "t": ["l", "f"],
    "c": ["e", "o"],
}


def corrupt_word(w: str, rng: random.Random, rate: float) -> str:
    sub = _SUBST_RU if any("а" <= c.lower() <= "я" or c in "ѣіъ" for c in w) else _SUBST_EN
    out = []
    for c in w:
        lc = c.lower()
        if lc in sub and rng.random() < (rate * 3 if lc in "ѣі" else rate):
            r = rng.choice(sub[lc])
            out.append(r.upper() if c.isupper() else r)
        else:
            out.append(c)
    s = "".join(out)
    if rng.random() < rate / 4:
        s = s + rng.choice(["$", "|", ",", "'"])
    return s


def _rot(x: float, y: float, cx: float, cy: float, a: float) -> tuple[float, float]:
    import math

    c, s = math.cos(a), math.sin(a)
    return cx + (x - cx) * c - (y - cy) * s, cy + (x - cx) * s + (y - cy) * c


def _page_image(page: pymupdf.Page, dpi: int, angle: float, rng: random.Random) -> bytes:
    from PIL import Image, ImageFilter

    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    im = im.rotate(angle, resample=Image.BICUBIC, fillcolor=250)
    # бумага: шум, крапины, лёгкое размытие, контраст как у ксерокопии
    # шум от сида (effect_noise PIL берёт общий генератор — скан не повторялся бы)
    noise = Image.frombytes("L", im.size, rng.randbytes(im.size[0] * im.size[1]))
    noise = noise.point(lambda v: 128 + (v - 128) * 40 // 128)
    im = Image.eval(im, lambda v: v)
    from PIL import ImageChops

    im = ImageChops.add(im, noise, scale=1.0, offset=-128)
    w, h = im.size
    px = im.load()
    for _ in range(int(w * h / 4000)):
        x, y = rng.randrange(w), rng.randrange(h)
        px[x, y] = rng.randrange(0, 120)
    im = im.filter(ImageFilter.GaussianBlur(0.6))
    im = im.point(lambda v: 0 if v < 70 else (255 if v > 215 else int((v - 70) * 255 / 145)))
    im = im.point(lambda v: max(v, 0) * 0.93 + 12)
    buf = io.BytesIO()
    im.convert("L").save(buf, "JPEG", quality=55)
    return buf.getvalue()


def scanify(
    clean: Path,
    out: Path,
    seed: int,
    layer: str = "corrupt",
    rate: float = 0.12,
    dpi: int = 150,
    font: Path | None = None,
) -> dict:
    """Чистый PDF → «скан» с чужим слоем. Возвращает сводку: сколько слов испорчено и
    пропущено, угол поворота по страницам."""
    rng = random.Random(seed)
    src = pymupdf.open(clean)
    dst = pymupdf.open()
    info = {"layer": layer, "rate": rate, "words": 0, "corrupted": 0, "dropped": 0, "angles": []}
    ffile = str(font) if font else None
    fnt = pymupdf.Font(fontfile=ffile) if ffile else pymupdf.Font("helv")
    for page in src:
        angle = rng.uniform(-1.2, 1.2)
        info["angles"].append(round(angle, 2))
        img = _page_image(page, dpi, angle, rng)
        np_ = dst.new_page(width=page.rect.width, height=page.rect.height)
        np_.insert_image(np_.rect, stream=img)
        if layer == "none":
            continue
        if layer.startswith("tesseract"):
            _tesseract_layer(np_, img, layer.split(":", 1)[1] if ":" in layer else "eng", dpi)
            continue
        cx, cy = page.rect.width / 2, page.rect.height / 2
        a = -angle * 3.141592653589793 / 180  # PIL крутит против часовой, y вниз
        tw = pymupdf.TextWriter(np_.rect)
        words = page.get_text("words", sort=True)
        lines: dict[tuple, list] = {}
        for w in words:
            lines.setdefault((w[5], w[6]), []).append(w)
        for _key, ws in lines.items():
            if rng.random() < rate / 6:  # строка не распознана
                info["dropped"] += len(ws)
                continue
            i = 0
            while i < len(ws):
                x0, y0, x1, y1, t = ws[i][:5]
                info["words"] += 1
                # склейка соседних слов в одно
                if i + 1 < len(ws) and rng.random() < rate / 5:
                    t = t + ws[i + 1][4]
                    x1 = ws[i + 1][2]
                    i += 1
                if t.endswith("-") and i == len(ws) - 1 and rng.random() < 0.5:
                    t = t[:-1] + "¬"
                c = corrupt_word(t, rng, rate)
                if c != t:
                    info["corrupted"] += 1
                size = max(4.0, (y1 - y0) * 0.8)
                tl = fnt.text_length(c, fontsize=size) or 1
                size = max(3.0, size * min(1.6, (x1 - x0) / tl))
                px, py = _rot(x0, y1 - (y1 - y0) * 0.2, cx, cy, a)
                try:
                    tw.append((px, py), c, font=fnt, fontsize=size)
                except Exception:  # noqa: BLE001 — символа нет в шрифте
                    pass
                i += 1
        tw.write_text(np_, render_mode=3)
    out.parent.mkdir(parents=True, exist_ok=True)
    save_fixed(dst, out)
    return info


def _tesseract_layer(page: pymupdf.Page, img: bytes, lang: str, dpi: int) -> None:
    """Слой tesseract: распознать картинку с языком `lang` и положить невидимый текст."""
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "p.jpg"
        p.write_bytes(img)
        subprocess.run(
            ["tesseract", str(p), str(Path(d) / "o"), "-l", lang, "--dpi", str(dpi), "pdf"],
            check=True,
            capture_output=True,
        )
        t = pymupdf.open(Path(d) / "o.pdf")
        tp = t[0]
        scale = page.rect.width / tp.rect.width
        tw = pymupdf.TextWriter(page.rect)
        fnt = pymupdf.Font("helv")
        for x0, y0, x1, y1, w, *_ in tp.get_text("words"):
            size = max(3.0, (y1 - y0) * scale * 0.8)
            tl = fnt.text_length(w, fontsize=size) or 1
            size = max(3.0, size * min(1.6, (x1 - x0) * scale / tl))
            try:
                tw.append(
                    (x0 * scale, y1 * scale - (y1 - y0) * scale * 0.2), w, font=fnt, fontsize=size
                )
            except Exception:  # noqa: BLE001
                pass
        tw.write_text(page, render_mode=3)
