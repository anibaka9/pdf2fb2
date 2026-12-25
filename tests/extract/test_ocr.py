"""Сведение двух распознаваний: координаты строк — tesseract, текст — VLM."""

import re
from pathlib import Path

import pytest

from pdf2fb2.extract.ocr import TLine, merge_lines
from pdf2fb2.stages.profile import GENRES


def tl(y, text):
    return TLine((50.0, y, 350.0, y + 12), text)


TESS = [
    tl(100, "Въ 1817 году я быль посланъ, вмъств съ"),  # ошибки tesseract
    tl(114, "гр. Толстымъ, на границу для встрфчи"),
    tl(128, "стараго короля и двухъ его сыновей."),
]


def words_of(lines):
    return [w for ln in lines for w in ln.text.split()]


def test_vlm_text_on_tesseract_lines():
    vlm = [
        "Въ 1817 году я былъ посланъ, вмѣстѣ съ",
        "гр. Толстымъ, на границу для встрѣчи",
        "стараго короля и двухъ его сыновей.",
    ]
    lines, st = merge_lines(3, TESS, vlm)
    assert [ln.text for ln in lines] == vlm
    assert [ln.bbox for ln in lines] == [t.bbox for t in TESS]
    assert [ln.id for ln in lines] == ["p0003l000", "p0003l001", "p0003l002"]
    assert st["tess_only"] == 0 and st["matched"] >= 12


def test_vlm_joined_lines_no_duplicates():
    # VLM склеил строки в абзац: слова всё равно раскладываются по строкам, без повторов
    vlm = [
        "Въ 1817 году я былъ посланъ, вмѣстѣ съ гр. Толстымъ, на границу для встрѣчи "
        "стараго короля и двухъ его сыновей."
    ]
    lines, st = merge_lines(0, TESS, vlm)
    assert words_of(lines) == vlm[0].split()
    assert all(ln.text for ln in lines)
    assert lines[2].text == "стараго короля и двухъ его сыновей."


def test_without_vlm_keeps_tesseract():
    lines, st = merge_lines(0, TESS, None)
    assert [ln.text for ln in lines] == [t.text for t in TESS]
    assert st["tess_only"] == 3


def test_genres_are_valid_fb2():
    xsd = Path(__file__).parents[2] / "src/pdf2fb2/output/schema/FictionBookGenres.xsd"
    vals = set(re.findall(r'enumeration value="([^"]+)"', xsd.read_text(encoding="utf-8")))
    assert set(GENRES) <= vals, set(GENRES) - vals


@pytest.mark.tesseract
def test_scan_page_with_tesseract_only(scan_text_pdf, tmp_path):
    from pdf2fb2.build.rules import build
    from pdf2fb2.checks import report as checks
    from pdf2fb2.extract.ocr import ocr_doc, pages_to_ocr
    from pdf2fb2.extract.textlayer import extract

    doc = extract(scan_text_pdf)
    assert pages_to_ocr(doc) == [0]
    res = ocr_doc(doc, scan_text_pdf, None)
    assert res.pages == [0] and doc.pages[0].ocr == "tesseract"
    text = " ".join(ln.text for ln in doc.lines).lower()
    assert "scanned" in text and "paragraph" in text
    built = build(doc, scan_text_pdf)
    report = checks.run(doc, built.book, extra_dropped=built.dropped)
    assert all(c.status != checks.FAIL for c in report.checks), report.markdown()


def test_inner_hyphens_joined():
    from pdf2fb2.extract.ocr import _inner_hyphens

    lines, _ = merge_lines(0, TESS, None)
    lines[0].spans[0].text = "Въ 1817 году я былъ по- сланъ, мір- системы и Тол- стой, А- Б"
    lines[1].spans[0].text = "мір-системы бывают"
    _inner_hyphens(lines)
    assert lines[0].text == "Въ 1817 году я былъ посланъ, мір-системы и Толстой, А- Б"
