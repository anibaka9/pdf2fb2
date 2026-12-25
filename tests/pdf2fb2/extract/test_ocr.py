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


def test_lines_read_in_other_order():
    # tesseract прочёл колонтитул после текста, VLM — первым; строки сводятся по сходству,
    # а не по порядку, и плохой tesseract (дореформенный текст) строку не теряет
    tess = [*TESS, TLine((150.0, 40, 250.0, 50), "ГЛАВА ПЕРВАЯ. 17")]
    vlm = [
        "ГЛАВА ПЕРВАЯ. 17",
        "Въ 1817 году я былъ посланъ, вмѣстѣ съ",
        "гр. Толстымъ, на границу для встрѣчи",
        "стараго короля и двухъ его сыновей.",
    ]
    lines, st = merge_lines(0, tess, vlm)
    assert [ln.text for ln in lines] == [*vlm[1:], vlm[0]]
    assert st["tess_only"] == 0


def test_margin_note_read_across_row():
    # VLM прочёл помету на полях слева и строку текста одной строкой: помета уходит в свою
    # строку tesseract и встаёт перед строкой текста, без повтора
    tess = [
        TLine((10.0, 100, 40.0, 112), "Весь этотв"),
        TLine((50.0, 100, 350.0, 112), "Весь этотъ день прошелъ какъ нельзя лучше."),
        TLine((50.0, 114, 350.0, 126), "Мы веселились какъ дѣти, Ася была мила."),
    ]
    vlm = [
        "Весь этотъ Весь этотъ день прошелъ какъ нельзя лучше.",
        "Мы веселились какъ дѣти, Ася была мила.",
    ]
    lines, _ = merge_lines(0, tess, vlm)
    assert [ln.text for ln in lines] == ["Весь этотъ", *vlm[0].split(" ", 2)[2:], vlm[1]]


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


# дореформенный текст: как его печатает слой (Викитека), как читает tesseract (rus) и как —
# плохой чужой слой IA («ъ» вместо «ѣ», ни одной ѣ)
OLD_LAYER = (
    "Онъ хотѣлъ сдѣлать это непремѣнно, но человѣкъ въ часовнѣ молчалъ; "
    "свиданія не было, и молчаніе его голова помнила долго "
)
OLD_TESS = (
    "Онь хотьль сдьлать это непремьнно, но человьк вь часовнь молчаль; "
    "свиданя не было, и молчаше его голова помнила долго "
)
OLD_IA = (
    "Онъ хотълъ сдълать это непремънно, но человъкъ въ часовнъ молчалъ; "
    "свиданiя не было, и молчанiе его голова помнила долго "
)


def test_old_orthography_layer_agreement():
    from pdf2fb2.checks.witness import norm_words
    from pdf2fb2.extract.ocr import layer_agreement

    lay, img, ia = norm_words(OLD_LAYER), norm_words(OLD_TESS), norm_words(OLD_IA)
    assert layer_agreement(img, lay) < 0.4  # как раньше: ошибки tesseract — против слоя
    assert layer_agreement(img, lay, old=True) == 1.0
    # ошибка слоя не прощается: «хотълъ» в слое — не «хотѣлъ», какой бы ни был tesseract
    assert layer_agreement(img, ia, old=True) <= 0.5
    # современный текст — то же, что прежняя сверка (пересечение мешков слов)
    modern = norm_words("Мой дядя самых честных правил, когда не в шутку занемог")
    assert layer_agreement(modern[:-1], modern) == pytest.approx(len(modern[:-1]) / len(modern))


def test_foreign_layer_old_orthography(monkeypatch):
    from pdf2fb2.extract.ocr import foreign_layer

    _tess_with(monkeypatch, lambda p: (OLD_TESS * 3).strip())
    good = foreign_layer(_doc({i: (OLD_LAYER * 3).strip() for i in range(8)}), None)
    assert good.old and good.pages == [] and good.agreement == 1.0
    bad = foreign_layer(_doc({i: (OLD_IA * 3).strip() for i in range(8)}), None)
    assert not bad.old and bad.pages == list(range(8))
