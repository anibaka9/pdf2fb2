from pdf2fb2.extract import BODY, HEADER, PAGENUM, Doc, extract, norm_key
from pdf2fb2.pipeline import Job


def by_text(doc, text):
    return [ln for ln in doc.lines if ln.text.strip() == text]


def test_running_header_and_page_numbers(book_pdf):
    doc = extract(book_pdf)
    assert {ln.role for ln in by_text(doc, "Running Head")} == {HEADER}
    assert len(by_text(doc, "Running Head")) == 9
    nums = [ln for ln in doc.lines if ln.role == PAGENUM]
    assert sorted(int(ln.text) for ln in nums) == list(range(1, 11))


def test_headings_are_not_running_headers(book_pdf):
    doc = extract(book_pdf)
    # подзаголовки «Section N» вверху текста и «Chapter 2» на месте колонтитула — не выбрасываются
    for t in ("Section 3", "Section 7", "Chapter 2"):
        assert [ln.role for ln in by_text(doc, t)] == [BODY], t


def test_body_lines_survive(book_pdf):
    doc = extract(book_pdf)
    body = [ln for ln in doc.lines if ln.role == BODY]
    assert len(body) == 10 * 12 + 3
    assert doc.stats["lang"] == "en"
    assert doc.stats["body_size"] == 10.0
    assert not doc.stats["scanned"]


def test_scan_detected(scan_pdf):
    doc = extract(scan_pdf)
    assert doc.stats["scanned"] and doc.stats["scanned_pages"] == 3


def test_ids_unique_and_cache_roundtrip(book_pdf, tmp_path):
    job = Job(book_pdf, tmp_path / "work")
    doc = job.extract()
    assert len({ln.id for ln in doc.lines}) == len(doc.lines)
    again = job.extract()  # из кэша
    assert isinstance(again, Doc)
    assert [ln.text for ln in again.lines] == [ln.text for ln in doc.lines]
    assert [ln.role for ln in again.lines] == [ln.role for ln in doc.lines]


def test_norm_key():
    assert norm_key("  Глава 12.  Итоги ") == norm_key("глава 3. итоги")


def test_fix_meta_swapped_utf16():
    from pdf2fb2.extract import _fix_meta

    garbled = "".join(chr((ord(c) & 0xFF) << 8 | ord(c) >> 8) for c in "Е.Б. Захарова")
    assert _fix_meta(garbled) == "Е.Б. Захарова"
    assert _fix_meta("Attention Is All You Need") == "Attention Is All You Need"
    assert _fix_meta("Граф П. Д. Киселёв") == "Граф П. Д. Киселёв"


def test_google_notice_page_dropped(tmp_path):
    import pymupdf

    from pdf2fb2.extract import NOTICE

    pdf = pymupdf.open()
    pg = pdf.new_page()
    pg.insert_text((72, 72), "This is a digital copy of a book that was preserved for generations")
    pg.insert_text((72, 90), "on library shelves before it was carefully scanned by Google.")
    pg = pdf.new_page()
    pg.insert_text((72, 72), "Chapter one. The real text of the book starts here.")
    path = tmp_path / "g.pdf"
    pdf.save(path)
    doc = extract(path)
    roles = {ln.text.strip()[:7]: ln.role for ln in doc.lines if ln.text.strip()}
    assert roles["This is"] == NOTICE and roles["on libr"] == NOTICE
    assert roles["Chapter"] == BODY
