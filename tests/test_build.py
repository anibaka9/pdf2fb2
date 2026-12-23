import pymupdf

from pdf2fb2 import checks
from pdf2fb2.book import NoteRef, Para, Section, Styled
from pdf2fb2.build import build
from pdf2fb2.extract import extract
from pdf2fb2.fb2 import validate, write


def paras(sec: Section) -> list[str]:
    return [checks._inline_text(p.inlines) for p in sec.content if isinstance(p, Para)]


def refs(p: Para) -> list[NoteRef]:
    return [x for x in p.inlines if isinstance(x, NoteRef)]


def test_structure_notes_and_checks(notes_pdf, tmp_path):
    doc = extract(notes_pdf)
    built = build(doc, notes_pdf)
    book = built.book
    titles = [checks._inline_text(s.title[0].inlines) for s in book.sections]
    assert titles == ["Chapter One", "Chapter Two"]
    ch1 = paras(book.sections[0])
    # абзац через границу страницы, перенос «con-|tinues» склеен
    assert any("line continues on the next page and then stops." in p for p in ch1), ch1
    assert len(ch1) == 3, ch1
    p1, p2, p3 = (b for b in book.sections[0].content if isinstance(b, Para))
    # сноска внизу стр. 1 — по маркеру «1»; «2» на той же странице без сноски — степень
    assert [r.label for r in refs(p1)] == ["1"]
    assert any(isinstance(x, Styled) and x.style == "sup" for x in p2.inlines)
    # концевое примечание: «1» на стр. 2 -> блок NOTES; заголовок блока выброшен с причиной
    assert [r.label for r in refs(p3)] == ["1"]
    assert sorted(n.label for n in book.notes) == ["1", "1"]
    assert "заголовок блока примечаний" in built.dropped.values()
    out = tmp_path / "x.fb2"
    write(book, out)
    assert validate(out) == []
    report = checks.run(doc, book, fb2_path=out, extra_dropped=built.dropped)
    assert report.status == checks.OK, report.markdown()


def test_naive_samples_book_is_complete(book_pdf):
    doc = extract(book_pdf)
    built = build(doc, book_pdf)
    report = checks.run(doc, built.book, extra_dropped=built.dropped)
    prov = next(c for c in report.checks if c.name == "происхождение")
    assert prov.status == checks.OK, report.markdown()
    assert report.metrics["coverage"] == 1.0


def test_two_columns(twocol_pdf):
    doc = extract(twocol_pdf)
    book = build(doc, twocol_pdf).book
    texts = [t for s in book.sections for t in paras(s)]
    starts = [
        t.split()[t.split().index(next(w for w in t.split() if w.startswith("Para")))]
        for t in texts
    ]
    # 4 абзаца по тексту, Para01 продолжается в правой колонке (Para10 — его продолжение)
    assert len(texts) == 3, texts
    assert starts == ["Para00", "Para01", "Para11"], texts
    assert "goes on" in texts[1] and "Para10" in texts[1]


def test_text_over_page_image_is_text(tmp_path):
    """Скан статьи со скрытым текстовым слоем мельче основного кегля: картинка страницы —
    фон, текст — абзацы, а не «подписи рисунка»."""
    from conftest import body_lines

    doc = pymupdf.open()
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 100, 140), False)
    pix.set_rect(pix.irect, (230,))
    for i in range(8):
        pg = doc.new_page(width=420, height=600)
        size = 10
        if i in (4, 5):
            pg.insert_image(pymupdf.Rect(30, 60, 390, 560), pixmap=pix)
            size = 9
        y = 80
        for t in body_lines(i, 20):
            pg.insert_text((40, y), t, fontsize=size, fontname="tiro")
            y += 14
        pg.insert_text((200, 580), str(i + 1), fontsize=9, fontname="tiro")
    path = tmp_path / "bg.pdf"
    doc.save(path)
    ir = extract(path)
    built = build(ir, path)
    text = " ".join(t for s in built.book.sections for t in paras(s))
    assert "4.10" in text and "5.10" in text, text[-500:]
    assert built.stats.get("figures", 0) == 0


def test_footnote_marker_in_heading_is_linked(tmp_path):
    """Метка сноски в заголовке («Chapter One¹») — ссылка на сноску, а не цифра в тексте
    заголовка: иначе сноска остаётся без ссылки (так теряла их Mathematica, этап 17)."""
    import pymupdf
    from conftest import line

    from pdf2fb2.book import NoteRef
    from pdf2fb2.build import build
    from pdf2fb2.extract import extract

    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Chapter One", fontsize=16, fontname="tibo")
    pg.insert_text((40 + pymupdf.get_text_length("Chapter One", "tibo", 16), 54), "1", fontsize=8)
    y = line(pg, 100, [("The first paragraph starts here and it goes on", 10, 0)], x=52)
    line(pg, y, [("to the end of the page.", 10, 0)], justify=False)
    line(pg, 540, [("1", 6, 4), (" A note on the chapter title.", 8, 0)], justify=False, size=8)
    doc.set_toc([[1, "Chapter One", 1]])
    pdf = tmp_path / "h.pdf"
    doc.save(pdf)
    built = build(extract(pdf), pdf)
    (sec,) = built.book.sections
    refs = [x for p in sec.title for x in p.inlines if isinstance(x, NoteRef)]
    assert len(refs) == 1 and built.book.notes, (sec.title, built.book.notes)
