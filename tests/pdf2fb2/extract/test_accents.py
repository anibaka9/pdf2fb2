import pymupdf

from pdf2fb2.extract import accents
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.ir import Doc


def _chars(spec: list[tuple[str, float, float]]) -> list[dict]:
    return [{"c": c, "bbox": (x0, 0.0, x1, 10.0), "span": 0} for c, x0, x1 in spec]


def _text(res) -> str:
    return "".join(ch for _, ch in res)


def test_accent_over_next_letter_and_cedilla_after():
    # «G¨ulc¸e»: умлаут сдвинут на u, седиль — на c
    res = accents.compose_line(
        _chars(
            [
                ("G", 0, 8),
                ("¨", 9.5, 12.5),
                ("u", 8, 14),
                ("l", 14, 17),
                ("c", 17, 22),
                ("¸", 18, 21),
                ("e", 22, 27),
            ]
        ),
        10.0,
    )
    assert _text(res) == "Gülçe"


def test_inserted_space_removed():
    # «Призн ´аюсь»: MuPDF вставил пробел перед знаком нулевой ширины
    res = accents.compose_line(
        _chars([("н", 98.1, 104.0), (" ", 104.0, 106.3), ("´", 106.3, 106.3), ("а", 104.0, 109.0)]),
        10.0,
    )
    assert _text(res) == "на́"


def test_real_space_kept():
    # «( ´Ecole»: пробел между скобкой и буквой — настоящий
    res = accents.compose_line(
        _chars([("(", 0, 3), (" ", 3, 6), ("´", 8, 11), ("E", 6, 13), ("c", 13, 18)]), 10.0
    )
    assert _text(res) == "( Éc"


def test_backtick_as_quote_untouched():
    # «People`s», «`Okay»: знак не над буквой
    assert (
        accents.compose_line(
            _chars([("e", 0, 5), ("`", 5, 8), ("s", 8, 12), (" ", 12, 15), ("`", 15, 18)]), 10.0
        )
        is None
    )


def test_dotless_i():
    res = accents.compose_line(_chars([("a", 0, 5), ("¨", 5.5, 8.5), ("ı", 5, 8)]), 10.0)
    assert _text(res) == "aï"


def _pdf(path) -> None:
    """«Gu¨» как в TeX: знак после буквы стоит над ней (сдвиг назад в TJ)."""
    doc = pymupdf.open()
    page = doc.new_page()
    font = doc.get_new_xref()
    doc.update_object(
        font,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    )
    doc.xref_set_key(page.xref, "Resources", f"<< /Font << /F1 {font} 0 R >> >>")
    stream = doc.get_new_xref()
    doc.update_object(stream, "<< >>")
    # «u» 556, «¨» 333: после «u» назад на 445 — середина знака над серединой «u»
    doc.update_stream(stream, b"BT /F1 12 Tf 72 720 Td [(Hyvu) 445 (\250) -111 (rinen)] TJ ET")
    doc.xref_set_key(page.xref, "Contents", f"{stream} 0 R")
    doc.save(path)


def test_extract_and_cached_ir(tmp_path):
    pdf = tmp_path / "acc.pdf"
    _pdf(pdf)
    doc = extract(pdf)
    assert "Hyvürinen" in "".join(ln.text for ln in doc.lines)
    orig = accents.repair
    try:
        accents.repair = lambda doc, src: 0
        old = extract(pdf)  # как IR в кэше до сведения
    finally:
        accents.repair = orig
    old.save(tmp_path / "ir.json")
    cached = Doc.load(tmp_path / "ir.json")
    assert accents.repair(cached, pdf) > 0
    assert "Hyvürinen" in "".join(ln.text for ln in cached.lines)
    assert accents.repair(cached, pdf) == 0


def test_inserted_space_after_bracket_and_cedilla():
    # «( ˙x)» и «C¸ aglar»: пробел вставлен извлечением, знаки по сторонам вплотную
    res = accents.compose_line(
        _chars(
            [("(", 222.0, 225.9), (" ", 225.9, 227.6), ("˙", 227.6, 230.4), ("x", 225.9, 231.6)]
        ),
        10.0,
    )
    assert _text(res) == "(ẋ"
    res = accents.compose_line(
        _chars([("C", 0, 7), ("¸", 2, 5), (" ", 5, 7), ("a", 7, 12)]),
        10.0,
    )
    assert _text(res) == "Ça"
