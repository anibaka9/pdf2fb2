"""Сервис целиком: загрузка -> очередь -> FB2, отчёт, OPDS (без моделей)."""

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from lxml import etree

from pdf2fb2.service.server import Store, Worker, make_handler


@pytest.mark.slow
def test_upload_convert_download(tmp_path, notes_pdf):
    store = Store(tmp_path / "data")
    worker = Worker(store, llm=False)
    worker.start()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, worker))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert urllib.request.urlopen(base + "/healthz").read() == b"ok"
        req = urllib.request.Request(
            base + "/api/upload",
            data=notes_pdf.read_bytes(),
            headers={"X-Filename": "%D0%BA%D0%BD%D0%B8%D0%B3%D0%B0.pdf"},  # «книга.pdf»
            method="POST",
        )
        job = json.loads(urllib.request.urlopen(req).read())
        assert job["name"] == "книга.pdf" and job["status"] == "queued"
        for _ in range(300):
            jobs = json.loads(urllib.request.urlopen(base + "/api/jobs").read())
            if jobs[0]["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        assert jobs[0]["status"] == "done", jobs[0]
        fb2 = urllib.request.urlopen(f"{base}/books/{job['id']}.fb2").read()
        assert b"Chapter One" in fb2
        report = urllib.request.urlopen(f"{base}/books/{job['id']}.report").read().decode()
        assert "Отчёт проверок" in report
        page = urllib.request.urlopen(base + "/").read().decode()
        assert f"books/{job['id']}.fb2" in page
        assert f"books/{job['id']}/read" in page
        # просмотр в браузере и отчёт со ссылками на место в книге
        read = urllib.request.urlopen(f"{base}/books/{job['id']}/read").read().decode()
        assert "Chapter One" in read and 'id="page-1"' in read
        assert 'id="pdfbtn"' in read and "data-s=" in read  # книга рядом с PDF
        pages = json.loads(urllib.request.urlopen(f"{base}/books/{job['id']}/pages.json").read())
        assert len(pages["pages"]) >= 1 and pages["els"]
        r = urllib.request.urlopen(f"{base}/books/{job['id']}/pdf/1/700")
        assert (
            r.headers["Content-Type"] == "image/png" and "immutable" in r.headers["Cache-Control"]
        )
        assert r.read()[:4] == b"\x89PNG"
        assert (store.root / "books" / f"{job['id']}.read" / "pdf" / "0-800.png").exists()
        gz = urllib.request.Request(
            f"{base}/books/{job['id']}/read", headers={"Accept-Encoding": "gzip"}
        )
        if len(read) > 4096:
            assert urllib.request.urlopen(gz).headers["Content-Encoding"] == "gzip"
        rep_html = urllib.request.urlopen(f"{base}/books/{job['id']}/report").read().decode()
        assert "Отчёт проверок" in rep_html and 'href="read"' in rep_html
        # редирект на FB2 и чужие пути
        assert urllib.request.urlopen(f"{base}/books/{job['id']}/fb2").read() == fb2
        for bad_path in (f"/books/{job['id']}/img/..", f"/books/{job['id']}/img/nope.png",
                         "/books/0123456789abcdef/read", f"/books/{job['id']}/pdf/99/800",
                         f"/books/{job['id']}/pdf/0/800"):  # fmt: skip
            try:
                urllib.request.urlopen(base + bad_path)
                raise AssertionError(f"ожидали 404: {bad_path}")
            except urllib.error.HTTPError as e:
                assert e.code == 404
        opds = etree.fromstring(urllib.request.urlopen(base + "/opds").read())
        links = opds.findall(".//{http://www.w3.org/2005/Atom}link[@type='application/fb2+xml']")
        assert [ln.get("href") for ln in links] == [f"books/{job['id']}.fb2"]
        # не PDF — отказ
        bad = urllib.request.Request(base + "/api/upload", data=b"hello", method="POST")
        try:
            urllib.request.urlopen(bad)
            raise AssertionError("ожидали 415")
        except urllib.error.HTTPError as e:
            assert e.code == 415
    finally:
        httpd.shutdown()


def test_restart_requeues(tmp_path):
    from pdf2fb2.service.server import JobInfo

    store = Store(tmp_path)
    store.save(JobInfo("0123456789abcdef", "a.pdf", status="running", added="1"))
    store.save(JobInfo("fedcba9876543210", "b.pdf", status="done", added="2"))
    w = Worker(store, llm=False)
    assert w.q.qsize() == 1
    assert store.get("0123456789abcdef").status == "queued"


@pytest.mark.slow
def test_submit_cli(tmp_path, notes_pdf, capsys, monkeypatch):
    import pdf2fb2.client as client
    from pdf2fb2.client import submit

    monkeypatch.setattr(client, "POLL", 0.2)

    store = Store(tmp_path / "data")
    worker = Worker(store, llm=False)
    worker.start()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, worker))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        out = tmp_path / "book.fb2"
        rc = submit(notes_pdf, f"http://127.0.0.1:{httpd.server_address[1]}", out, 120)
        text = capsys.readouterr().out
        assert rc == 0, text
        assert "Отчёт проверок" in text and out.read_bytes().startswith(b"<?xml")
    finally:
        httpd.shutdown()


def test_rebuild(tmp_path, notes_pdf, monkeypatch):
    """Пересборка готовой книги: в очередь заново, прежняя книга читается, пока ждёт.
    Конвейер подменён: здесь важна очередь, а не сборка (и tesseract не нужен)."""
    import types

    import pdf2fb2.pipeline as pipeline

    builds = []

    def fake_convert(pdf, out, **kw):
        builds.append(pdf)
        out.write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info><book-title>Notes</book-title></title-info></description>"
            f"<body><section><title><p>Chapter One</p></title><p>сборка {len(builds)}</p>"
            "</section></body></FictionBook>",
            "utf-8",
        )
        out.with_suffix(".report.md").write_text("# Отчёт проверок\n", "utf-8")
        # Просмотр перерисовывается, если FB2 новее его (`Store.reader`, сравнение mtime).
        # Часы файловой системы идут шагами (4 мс при HZ=250), а подделка пишет FB2 через
        # миллисекунды после того, как тест открыл просмотр прежней книги: метки могли совпасть,
        # и просмотр честно считался свежим — «сборка 1» вместо «сборка 2». Настоящая сборка
        # идёт минуты; метка FB2 сдвигается вперёд, как будто это время прошло.
        st = out.stat()
        os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        return types.SimpleNamespace(status="warn" if len(builds) == 1 else "ok")

    monkeypatch.setattr(pipeline, "convert", fake_convert)
    store = Store(tmp_path / "data")
    worker = Worker(store, llm=False)  # без потока: очередь разбираем руками
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, worker))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path):
        return urllib.request.urlopen(urllib.request.Request(base + path, method="POST"))

    try:
        req = urllib.request.Request(
            base + "/api/upload", data=notes_pdf.read_bytes(), method="POST"
        )
        job_id = json.loads(urllib.request.urlopen(req).read())["id"]
        worker.process(store.get(worker.q.get()))
        assert store.get(job_id).status == "done"
        page = urllib.request.urlopen(base + "/").read().decode()
        assert f"rebuild(this, '{job_id}')" in page and "пересобрать все" in page

        r = json.loads(post(f"/api/rebuild/{job_id}").read())
        assert r == {"queued": [job_id]}
        job = store.get(job_id)
        assert job.status == "queued" and job.rebuild and job.before == job.report
        # ждёт пересборки: прежние FB2, просмотр и OPDS на месте
        assert b"Chapter One" in urllib.request.urlopen(f"{base}/books/{job_id}.fb2").read()
        assert (
            "Chapter One" in urllib.request.urlopen(f"{base}/books/{job_id}/read").read().decode()
        )
        assert f"books/{job_id}.fb2".encode() in urllib.request.urlopen(base + "/opds").read()
        assert "пересборка" in urllib.request.urlopen(base + "/").read().decode()
        # уже в очереди — второй раз не ставим; «все» его тоже пропускают
        try:
            post(f"/api/rebuild/{job_id}")
            raise AssertionError("ожидали 409")
        except urllib.error.HTTPError as e:
            assert e.code == 409
        assert json.loads(post("/api/rebuild").read()) == {"queued": []}

        worker.process(store.get(worker.q.get()))
        job = store.get(job_id)
        assert job.status == "done" and not job.rebuild and len(builds) == 2
        assert "сборка 2" in urllib.request.urlopen(f"{base}/books/{job_id}/read").read().decode()
        assert "было ⚠️" in urllib.request.urlopen(base + "/").read().decode()
        assert json.loads(post("/api/rebuild").read()) == {"queued": [job_id]}
        for bad in ("/api/rebuild/0123456789abcdef", "/api/rebuild/xyz"):
            try:
                post(bad)
                raise AssertionError(f"ожидали 404: {bad}")
            except urllib.error.HTTPError as e:
                assert e.code == 404
    finally:
        httpd.shutdown()


def test_shelves(tmp_path, notes_pdf):
    """Полки: личные (по умолчанию) и для вычитки и оценок — загрузка с X-Shelf, перенос,
    OPDS и «пересобрать все» только по личным, главная со свёрнутым списком оценочных."""
    from pdf2fb2.service.server import JobInfo

    assert JobInfo("0123456789abcdef", "a.pdf").shelf == ""
    store = Store(tmp_path)
    mine, ev = "0123456789abcdef", "fedcba9876543210"
    for jid in (mine, ev):
        store.path("inbox", jid, ".pdf").write_bytes(b"%PDF-1.4")
        store.path("books", jid, ".fb2").write_text("<x/>")
        store.path("books", jid, ".report.md").write_text("# Отчёт")
    # старое задание без поля shelf — личное
    old = {"id": mine, "name": "моя.pdf", "status": "done", "added": "1", "title": "Моя"}
    store.path("jobs", mine, ".json").write_text(json.dumps(old, ensure_ascii=False))
    store.save(JobInfo(ev, "e.pdf", status="done", added="2", title="Оценочная", shelf="eval"))
    (tmp_path / "review").mkdir()
    (tmp_path / "review" / "review-1.json").write_text("{}")
    worker = Worker(store, llm=False)  # не запущен: очередь только копится
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, worker))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path, body=b"", headers=None):
        req = urllib.request.Request(base + path, data=body, headers=headers or {}, method="POST")
        try:
            r = urllib.request.urlopen(req)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def opds_ids():
        feed = etree.fromstring(urllib.request.urlopen(base + "/opds").read())
        return [e.text for e in feed.iter("{http://www.w3.org/2005/Atom}id")][1:]

    try:
        assert store.get(mine).shelf == ""
        page = urllib.request.urlopen(base + "/").read().decode()
        top, low = page.split("<details>")
        assert "Моя" in top and "Оценочная" not in top and "пересобрать все" in top
        assert "Для вычитки и оценок (1)" in low and "Оценочная" in low
        assert 'href="review/review-1/"' in low and "в мои" in low
        assert f"shelf(this, '{mine}', 'eval')" in top  # «в оценки»
        assert opds_ids() == [f"urn:pdf2fb2:{mine}"]
        # «пересобрать все» — только личные; оценочная — по одной
        code, body = post("/api/rebuild")
        assert code == 202 and json.loads(body)["queued"] == [mine]
        assert store.get(ev).status == "done"
        code, body = post(f"/api/rebuild/{ev}")
        assert code == 202 and json.loads(body)["queued"] == [ev]
        # перенос туда и обратно; чужая полка и нет книги — отказ
        assert post(f"/api/shelf/{mine}", b"eval")[0] == 200 and store.get(mine).shelf == "eval"
        assert opds_ids() == []
        assert post(f"/api/shelf/{mine}")[0] == 200 and store.get(mine).shelf == ""
        assert post(f"/api/shelf/{mine}", b"junk")[0] == 400
        assert post("/api/shelf/0000000000000000", b"eval")[0] == 404
        # загрузка с X-Shelf: eval — на полку оценок; неизвестная полка — отказ
        pdf = notes_pdf.read_bytes()
        code, body = post("/api/upload", pdf, {"X-Filename": "n.pdf", "X-Shelf": "eval"})
        assert code == 202 and json.loads(body)["shelf"] == "eval"
        assert store.get(json.loads(body)["id"]).shelf == "eval"
        assert post("/api/upload", pdf + b" ", {"X-Shelf": "nope"})[0] == 400
        code, body = post("/api/upload", pdf + b"\n%x")
        assert code == 202 and json.loads(body)["shelf"] == ""
    finally:
        httpd.shutdown()
