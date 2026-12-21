"""Этапы 12 и 13: прогресс задания и название с авторами сразу после загрузки."""

import shutil

import pymupdf
import pytest
from test_llm_stages import FakeClient

from pdf2fb2.client import progress_text
from pdf2fb2.extract import extract
from pdf2fb2.pipeline import Job, convert, quick_info, quick_profile
from pdf2fb2.service import JobInfo, Profiler, Store, Tracker


def with_meta(src, dst, **meta):
    doc = pymupdf.open(src)
    doc.set_metadata(meta)
    doc.save(dst)
    return dst


def test_convert_reports_progress(tmp_path, book_pdf):
    seen: list[tuple[str, int, int]] = []
    convert(
        book_pdf,
        tmp_path / "b.fb2",
        tmp_path / "work",
        llm=False,
        progress=lambda *a: seen.append(a),
    )
    stages = [s for s, d, t in seen if t == 0]
    assert stages == ["разметка", "сборка", "вычитка", "проверки"]
    pages = [(d, t) for s, d, t in seen if s == "разметка" and t]
    assert pages == [(i, 10) for i in range(1, 11)]
    # повтор — разведка из кэша, страниц не считает
    seen.clear()
    convert(
        book_pdf,
        tmp_path / "b.fb2",
        tmp_path / "work",
        llm=False,
        progress=lambda *a: seen.append(a),
    )
    assert [a for a in seen if a[0] == "разметка"] == [("разметка", 0, 0)]


def test_tracker_eta_and_throttle(tmp_path, monkeypatch):
    import pdf2fb2.service as service

    store = Store(tmp_path)
    store.save(JobInfo("0123456789abcdef", "a.pdf", status="running"))
    now = [100.0]
    monkeypatch.setattr(service.time, "monotonic", lambda: now[0])
    tr = Tracker(store, "0123456789abcdef")
    tr("разметка", 0, 0)
    now[0] = 110.0
    tr("разметка", 10, 40)  # 1 с на страницу — ещё 30 с
    j = store.get("0123456789abcdef")
    assert (j.stage, j.done, j.total, j.eta) == ("разметка", 10, 40, 30.0)
    now[0] = 110.5
    tr("разметка", 11, 40)  # чаще раза в секунду не пишем
    assert store.get("0123456789abcdef").done == 10
    tr("разметка", 40, 40)  # конец этапа — пишем всегда
    assert store.get("0123456789abcdef").done == 40


def test_progress_text():
    assert progress_text("разметка", 120, 400, 185) == "разметка, стр. 120 из 400, ещё ~3 мин"
    assert progress_text("вычитка", 2, 9, 20) == "вычитка, запрос 2 из 9, ещё меньше минуты"
    assert progress_text("сборка", 0, 0, -1) == "сборка"
    assert progress_text("разметка", 5, 4000, 4000) == "разметка, стр. 5 из 4000, ещё ~1 ч 07 мин"


def test_quick_info_from_metadata(tmp_path, book_pdf):
    pdf = with_meta(book_pdf, tmp_path / "m.pdf", title="Quick Book", author="Ivan Petrov")
    assert quick_info(pdf, tmp_path / "work", llm=False) == ("Quick Book", "Ivan Petrov")
    quick = Job(pdf, tmp_path / "work").quick()
    assert all(not p.layout for p in quick.pages)  # без модели разметки
    # пустые метаданные — пусто, а не имя файла
    assert quick_info(book_pdf, tmp_path / "work", llm=False) == ("", "")


def test_quick_pages_limited(tmp_path, book_pdf, monkeypatch):
    import pdf2fb2.pipeline as pipeline

    monkeypatch.setattr(pipeline, "QUICK_PAGES", 3)
    quick = Job(book_pdf, tmp_path / "work").quick()
    assert len(quick.pages) == 3 and {ln.page for ln in quick.lines} == {0, 1, 2}


def test_final_profile_is_same_request(tmp_path, book_pdf):
    """Профиль при загрузке и в сборке — один запрос: второй раз ответ из кэша модели."""
    client = FakeClient(lambda stage, prompt: {"title": None, "authors": []})
    job = Job(book_pdf, tmp_path / "work")
    quick_profile(job, client)
    quick_profile(job, client, extract(book_pdf))
    assert len(client.prompts) == 2 and client.prompts[0] == client.prompts[1]


@pytest.mark.skipif(not shutil.which("tesseract"), reason="нет tesseract")
def test_quick_scan_uses_few_ocr_pages(tmp_path, scan_pdf, monkeypatch):
    import pdf2fb2.pipeline as pipeline

    # пустые страницы: текста не набирается — распознаются все пачки
    monkeypatch.setattr(pipeline, "QUICK_OCR_BATCH", 2)
    quick = Job(scan_pdf, tmp_path / "work").quick()
    assert [p.ocr for p in quick.pages] == ["tesseract"] * 3
    # текста достаточно — следующую пачку не распознаём
    monkeypatch.setattr(pipeline, "QUICK_OCR_CHARS", 0)
    quick = Job(scan_pdf, tmp_path / "work2").quick()
    assert [p.ocr for p in quick.pages] == ["tesseract", "tesseract", ""]


def test_profiler_sets_title_before_build(tmp_path, book_pdf):
    store = Store(tmp_path)
    pdf = with_meta(
        book_pdf, store.path("inbox", "0123456789abcdef", ".pdf"), title="Early", author="A B"
    )
    assert pdf.exists()
    store.save(JobInfo("0123456789abcdef", "x.pdf", added="1"))
    p = Profiler(store, llm=False)
    assert p.q.qsize() == 1
    p.process(p.q.get())
    j = store.get("0123456789abcdef")
    assert (j.title, j.authors, j.profiled, j.status) == ("Early", "A B", True, "queued")
    # готовое задание профиль не трогает
    store.update("0123456789abcdef", status="done", title="Final", profiled=False)
    p.process("0123456789abcdef")
    assert store.get("0123456789abcdef").title == "Final"
