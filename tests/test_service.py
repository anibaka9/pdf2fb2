"""Сервис целиком: загрузка -> очередь -> FB2, отчёт, OPDS (без моделей)."""

import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

from lxml import etree

from pdf2fb2.service import Store, Worker, make_handler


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
    from pdf2fb2.service import JobInfo

    store = Store(tmp_path)
    store.save(JobInfo("0123456789abcdef", "a.pdf", status="running", added="1"))
    store.save(JobInfo("fedcba9876543210", "b.pdf", status="done", added="2"))
    w = Worker(store, llm=False)
    assert w.q.qsize() == 1
    assert store.get("0123456789abcdef").status == "queued"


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
