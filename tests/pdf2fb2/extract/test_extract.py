from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.ir import BODY, HEADER, PAGENUM, Doc
from pdf2fb2.pipeline import EXTRACT_VERSION, Job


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


def test_fix_meta_swapped_utf16():
    from pdf2fb2.extract.textlayer import _fix_meta

    garbled = "".join(chr((ord(c) & 0xFF) << 8 | ord(c) >> 8) for c in "Е.Б. Захарова")
    assert _fix_meta(garbled) == "Е.Б. Захарова"
    assert _fix_meta("Attention Is All You Need") == "Attention Is All You Need"
    assert _fix_meta("Граф П. Д. Киселёв") == "Граф П. Д. Киселёв"


def test_google_notice_page_dropped(tmp_path):
    import pymupdf

    from pdf2fb2.model.ir import NOTICE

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


def test_rotated_pages_read_unrotated(tmp_path):
    """23a: страница с /Rotate (разворот альбомом) — текстовый слой в координатах видимой
    страницы, строки горизонтальны; вырезка вокруг строк внизу не пустеет (FzErrorArgument)."""
    import pymupdf

    from pdf2fb2.stages.blocks import Block, crop

    pdf = pymupdf.open()
    pg = pdf.new_page(width=595, height=842)  # портрет; видимая страница — 842×595
    pg.set_rotation(90)
    # текст рисуем так, чтобы после поворота он читался прямо, — как в книгах МЦНМО
    for i, y in enumerate((60, 300, 560)):
        p = pymupdf.Point(40, y) * pg.derotation_matrix
        pg.insert_text(p, f"Line number {i} of the spread text", rotate=90)
    src = tmp_path / "rot.pdf"
    pdf.save(src)

    job = Job(src, tmp_path / "work")
    assert job.src != src and job.src.exists()
    doc = job.extract()
    assert doc.source == str(src)
    view = pymupdf.open(src)[0].rect  # то, что видит человек и рисует «PDF рядом»
    body = [ln for ln in doc.lines if ln.text.strip().startswith("Line number")]
    assert len(body) == 3
    for ln in body:
        x0, y0, x1, y1 = ln.bbox
        assert x1 - x0 > y1 - y0  # горизонтальная строка
        assert 0 <= x0 < x1 <= view.width and 0 <= y0 < y1 <= view.height

    low = max(body, key=lambda ln: ln.bbox[3])
    with pymupdf.open(job.src) as d:
        assert crop(d, Block("g", 0, 1, [low], [low.text]))


def test_unrotated_pdf_is_source_itself(book_pdf, tmp_path):
    assert Job(book_pdf, tmp_path / "work").src == book_pdf


def test_ocr_cache_adds_only_missing_pages(book_pdf, tmp_path, monkeypatch):
    # страницы чужого слоя: кэш под своим именем, начат с прежнего, уже распознанное
    # не распознаётся снова
    import pdf2fb2.pipeline as pl
    from pdf2fb2.extract.ocr import OcrResult

    calls: list[list[int]] = []

    def fake(doc, src, client, progress=None, pages=None):
        calls.append(list(pages))
        for p in pages:
            doc.pages[p].ocr = "tesseract"
        return OcrResult(pages=list(pages))

    monkeypatch.setattr(pl, "ocr_doc", fake)
    monkeypatch.setattr(pl, "pages_to_ocr", lambda doc: [0])
    job = Job(book_pdf, tmp_path / "work")
    doc = job.extract()
    job.ocr(doc, None)
    _, check = job.ocr(job.extract(), None, pages=[0, 1])
    assert calls == [[0], [1]]
    assert "ещё" in check.summary
    names = sorted(p.name for p in (job.dir / "ocr").glob("ir*.json"))
    assert names == [
        f"ir.v{EXTRACT_VERSION}.layer.tess.check.json",
        f"ir.v{EXTRACT_VERSION}.layer.tess.json",
        f"ir.v{EXTRACT_VERSION}.tess.check.json",
        f"ir.v{EXTRACT_VERSION}.tess.json",
    ]
    job.ocr(job.extract(), None, pages=[0, 1])
    assert len(calls) == 2  # всё из кэша


def test_ocr_cache_of_old_merge_is_remerged(book_pdf, tmp_path, monkeypatch):
    # кэш прежнего сведения строк с VLM: сводится заново только по кэшу моделей
    # (cache_only), результат — в кэш нового сведения, распознавания заново нет
    import pdf2fb2.pipeline as pl
    from pdf2fb2.extract.ocr import MERGE_VERSION, OcrResult

    calls: list[tuple[list[int], bool]] = []

    def fake(doc, src, client, progress=None, pages=None, cache_only=False):
        calls.append((list(pages), cache_only))
        for p in pages:
            doc.pages[p].ocr = "vlm"
        return OcrResult(pages=list(pages))

    monkeypatch.setattr(pl, "ocr_doc", fake)
    monkeypatch.setattr(pl, "pages_to_ocr", lambda doc: [0])
    job = Job(book_pdf, tmp_path / "work")
    doc = job.extract()
    doc.pages[0].ocr = "vlm"
    (job.dir / "ocr").mkdir()
    old = job.path("ocr", f"ir.v{EXTRACT_VERSION}.vlm.json")
    doc.save(old)
    check = '{"name": "распознавание", "status": "ok", "summary": "1 стр.", "details": []}'
    old.with_suffix(".check.json").write_text(check, encoding="utf-8")
    _, got = job.ocr(job.extract(), object())
    assert calls == [([0], True)] and got.summary == "1 стр."
    new = job.path("ocr", f"ir.v{EXTRACT_VERSION}.m{MERGE_VERSION}.vlm.json")
    assert new.exists() and new.with_suffix(".check.json").exists()
    job.ocr(job.extract(), object())
    assert len(calls) == 1  # дальше — из нового кэша
