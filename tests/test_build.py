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
