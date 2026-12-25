import pymupdf
import pytest

from pdf2fb2.extract import glyphs
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.ir import Doc

# шрифт без ToUnicode с именами глифов, которых MuPDF не знает: капитель, старинные цифры
# с бессмысленным именем на кодах цифр, знак суммы TeX
DIFFERENCES = (
    "48 /uniF639 /onefitted /uniF63A 65 /afii10017small /afii10021small"
    " 97 /summationdisplay /parenleftbigg /Rbbb"
)


def _pdf(path, text: bytes, base: str = "Helvetica") -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    font = doc.get_new_xref()
    doc.update_object(
        font,
        f"<< /Type /Font /Subtype /Type1 /BaseFont /{base}"
        f" /Encoding << /Type /Encoding /Differences [{DIFFERENCES}] >> >>",
    )
    doc.xref_set_key(page.xref, "Resources", f"<< /Font << /F1 {font} 0 R >> >>")
    stream = doc.get_new_xref()
    doc.update_object(stream, "<< >>")
    doc.update_stream(stream, b"BT /F1 12 Tf 72 720 Td (" + text + b") Tj ET")
    doc.xref_set_key(page.xref, "Contents", f"{stream} 0 R")
    doc.save(path)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("afii10017small", "а"),
        ("zerooldstyle", "0"),
        ("one.oldstyle", "1"),
        ("a.sc", "a"),
        ("onefitted", "1"),
        ("summationdisplay", "∑"),
        ("parenleftbigg", "("),
        ("radicalBig", "√"),
        ("bigintegralversion2", "∫"),
        ("Rbbb", "ℝ"),
        ("parenlefttp", "\u239b"),  # кусок скобки — символ Unicode, а не частного использования
        ("Ccal", "𝒞"),
        ("Bcal", "ℬ"),
        ("dispvarint", "∫"),
        ("barex", "|"),
        ("radicalvertex", glyphs.DROP),  # стойка корня — не символ
        ("bracehtipupleft", glyphs.DROP),
        ("a0", ""),  # шрифт рисования: «a0» — не буква «a»
        ("d54", ""),
        ("uniF639", ""),  # имя без смысла — только по коду цифры
    ],
)
def test_glyph_names(name, text):
    assert glyphs._from_name(name) == text


def test_known_pua_layouts():
    assert glyphs.from_pua("\uf730") == "0"  # старинные цифры Adobe
    assert glyphs.from_pua("\uf761") == "a"  # капитель Adobe
    assert glyphs.from_pua("\uf8f4") == "\u23aa"
    assert glyphs.from_pua("\uf639") == ""  # раскладка Charter — не общая


def test_extract_fixes_unknown_and_private_use(tmp_path):
    pdf = tmp_path / "glyphs.pdf"
    _pdf(pdf, b"012 AB abc")
    raw = pymupdf.open(pdf)[0].get_text(flags=glyphs.FLAGS)  # без починки — квадратики
    assert raw.strip() == "\uf639\uf6dc\uf63a \ufffd\ufffd \ufffd\ufffd\ufffd"
    # старинные цифры: «uniF639» и «uniF63A» — по кодам цифр, «onefitted» — по имени;
    # капитель — строчными, знаки формул TeX — по имени без размера
    assert "".join(ln.text for ln in extract(pdf).lines).strip() == "012 ад ∑(ℝ"


def test_unknown_glyph_by_name_and_width():
    narrow = glyphs.Font(1, "F", simple=True, symbolic=False, names={7: "afii10017small"})
    narrow.widths = {7: 500}
    wide = glyphs.Font(2, "F", simple=True, symbolic=False, names={7: "summationdisplay"})
    wide.widths = {7: 1400}
    assert glyphs._resolve_unknown(7, [narrow], 6.0, 12) == "а"
    # одноимённые шрифты страницы разошлись — какой ближе по ширине глифа
    assert glyphs._resolve_unknown(7, [narrow, wide], 16.5, 12) == "∑"
    assert glyphs._resolve_unknown(7, [narrow, wide], 6.2, 12) == "а"
    assert glyphs._resolve_unknown(8, [narrow, wide], 6.0, 12) == ""


def test_drawing_fonts():
    for name in ("LINE10", "LCIRCLEW10", "XYDASH10", "XYATIP10"):
        assert glyphs.DRAWING_FONT.match(name)
    assert not glyphs.DRAWING_FONT.match("CMEX10")


def test_repair_cached_ir_is_idempotent(tmp_path):
    pdf = tmp_path / "glyphs.pdf"
    _pdf(pdf, b"012 AB abc")
    orig = glyphs.repair
    try:
        glyphs.repair = lambda doc, src: 0
        old = extract(pdf)  # как IR в кэше до починки
    finally:
        glyphs.repair = orig
    old.save(tmp_path / "ir.json")
    doc = Doc.load(tmp_path / "ir.json")
    assert glyphs.repair(doc, pdf) > 0
    assert "".join(ln.text for ln in doc.lines).strip() == "012 ад ∑(ℝ"
    assert glyphs.repair(doc, pdf) == 0


def test_escaped_glyph_names(tmp_path):
    """Имя в /Differences с экранированием `#XX` (`a#2Esc` = `a.sc`) раньше роняло извлечение:
    `pymupdf.unescape` не существует (holdout7, 💥 после 23f)."""
    assert glyphs.pdf_name("a#2Esc") == "a.sc"
    assert glyphs.pdf_name("one#2eoldstyle") == "one.oldstyle"
    assert glyphs.pdf_name("plain") == "plain"
    global DIFFERENCES
    old = DIFFERENCES
    DIFFERENCES = "97 /a#2Esc /b#2Esc"
    try:
        pdf = tmp_path / "esc.pdf"
        _pdf(pdf, b"ab")
        assert "".join(ln.text for ln in extract(pdf).lines).strip() == "ab"
    finally:
        DIFFERENCES = old


def test_glyph_repair_failure_keeps_page(tmp_path, monkeypatch):
    pdf = tmp_path / "glyphs.pdf"
    _pdf(pdf, b"012 AB abc")

    def boom(*a, **k):
        raise RuntimeError("сбой")

    monkeypatch.setattr(glyphs, "fix_page", boom)
    doc = extract(pdf)  # не падает: страница остаётся с квадратиками
    assert any("\ufffd" in ln.text for ln in doc.lines)
