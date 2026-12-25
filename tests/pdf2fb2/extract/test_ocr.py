"""Сведение двух распознаваний: координаты строк — tesseract, текст — VLM."""

import re
from importlib import resources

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
    xsd = resources.files("pdf2fb2.output") / "schema" / "FictionBookGenres.xsd"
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


def _doc(pages: dict[int, str], cover: float = 0.9):
    from pdf2fb2.model.ir import Doc, Line, Page, Span

    pg, lines = [], []
    for i, text in pages.items():
        pg.append(Page(i, 400, 600, chars=len(text), image_cover=cover))
        for k, row in enumerate(text.split("\n")):
            span = Span(row, "Courier", 10, 0, 50, 350, 100 + 12 * k)
            lines.append(
                Line(f"p{i:04d}l{k:03d}", i, 0, (50, 88 + 12 * k, 350, 100 + 12 * k), [span])
            )
    return Doc("x.pdf", pg, lines, [], {})


def test_scan_with_punctuation_only_layer_is_ocred():
    # слой, где кириллица потеряна в однобайтовой кодировке: 40 знаков, ни одной буквы
    from pdf2fb2.extract.ocr import pages_to_ocr

    doc = _doc({0: "— 47 —\n,\n«»,,11\n-1 .' 1\n«*, ,1. ' 9, -, ,1,\n1.\n2", 1: "Текст " * 20})
    assert pages_to_ocr(doc) == [0]
    # та же страница без картинки (обычная страница чисел) — не скан
    assert pages_to_ocr(_doc({0: "— 47 — ,., 11 -1 .' 1 «*, ,1. ' 9, -, ,1,"}, cover=0.1)) == []


PROSE = (
    "Гетманъ войска запорожскаго договоръ постановленiе между гетманомъ "
    "старшиною казаками вольности права обычаи привилегии "
)


def _tess_with(monkeypatch, text_of):
    import pdf2fb2.checks.witness as w

    monkeypatch.setattr(
        w, "tess_pages", lambda pdf, pages, cache: {p: [((0, 0, 1, 1), text_of(p))] for p in pages}
    )


def test_foreign_layer_bad_replaced(monkeypatch):
    from pdf2fb2.extract.ocr import foreign_layer

    good = (PROSE * 3).strip()
    bad = " ".join(w[::-1] for w in good.split())  # слой не совпадает с картинкой
    doc = _doc({i: bad for i in range(8)})
    _tess_with(monkeypatch, lambda p: good)
    res = foreign_layer(doc, None)
    assert res.pages == list(range(8)) and res.agreement == 0.0 and res.sampled == 6


def test_foreign_layer_good_kept(monkeypatch):
    from pdf2fb2.extract.ocr import foreign_layer

    good = (PROSE * 3).strip()
    doc = _doc({i: good for i in range(8)})
    # tesseract ошибается в части слов, но слой с картинкой в целом совпадает
    _tess_with(monkeypatch, lambda p: good.replace("войска", "воиска"))
    res = foreign_layer(doc, None)
    assert res.pages == [] and res.agreement >= 0.9
    # страниц-картинок нет — и проверять нечего
    assert foreign_layer(_doc({0: good}, cover=0.1), None).sampled == 0
