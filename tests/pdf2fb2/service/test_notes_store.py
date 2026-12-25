"""Вычитка человеком, сторона сервиса (`service/notes.py`): хранение замечаний, задания
вычитки, слой находок судьи с ответами человека, страницы `review/` и маршруты сервиса."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from pdf2fb2.service import notes as sn
from pdf2fb2.service.server import JobInfo, Store, Worker, make_handler

BOOK = "0123456789abcdef"


def test_apply_save_edit_delete_viewed(tmp_path):
    n = sn.apply(
        tmp_path,
        BOOK,
        {
            "op": "save",
            "note": {"s": 5, "k": 7, "quote": "слово", "start": 3, "end": 8, "page": 12,
                     "text": " курсив потерялся ", "severity": "minor"},
        },
    )  # fmt: skip
    assert n["text"] == "курсив потерялся" and n["s"] == 5 and n["k"] == 7 and n["page"] == 12
    # правка: текст и важность меняются, место — нет
    e = sn.apply(tmp_path, BOOK, {"op": "save", "note": {"id": n["id"], "text": "иначе",
                                                          "s": 99, "severity": ""}})  # fmt: skip
    assert e["text"] == "иначе" and e["s"] == 5 and e["severity"] == ""
    sn.apply(tmp_path, BOOK, {"op": "viewed", "page": 12})
    st = sn.book_state(tmp_path, BOOK)
    assert len(st["notes"]) == 1 and "12" in st["viewed"]
    assert sn.apply(tmp_path, BOOK, {"op": "viewed", "page": 12, "on": False})["on"] is False
    sn.apply(tmp_path, BOOK, {"op": "delete", "id": n["id"]})
    assert sn.load_book(tmp_path, BOOK) == {
        "notes": [],
        "viewed": {},
        "verdicts": {},
        "updated": sn.load_book(tmp_path, BOOK)["updated"],
    }
    for bad in (
        {"op": "save", "note": {"text": "  "}},
        {"op": "save", "note": {"text": "x", "severity": "huge"}},
        {"op": "delete", "id": "nope"},
        {"op": "viewed", "page": 0},
        {"op": "drop"},
    ):
        with pytest.raises(ValueError):
            sn.apply(tmp_path, BOOK, bad)
    with pytest.raises(ValueError):
        sn.apply(tmp_path, "../etc", {"op": "viewed", "page": 1})


def test_task_pages_and_html(tmp_path):
    t = sn.save_task(
        tmp_path,
        "r1",
        {"version": 1, "books": [{"id": BOOK, "title": "Книга <b>", "pages": [3, 2, 2, 4]}]},
    )
    assert t["books"][0]["pages"] == [2, 3, 4]
    sn.apply(tmp_path, BOOK, {"op": "viewed", "page": 2})
    sn.apply(tmp_path, BOOK, {"op": "save", "note": {"text": "x", "page": 3, "s": 1}})
    assert sn.book_state(tmp_path, BOOK)["task_pages"] == [2, 3, 4]
    page = sn.task_html(tmp_path, t)
    assert "Книга &lt;b&gt;" in page and "просмотрено 1 из 3" in page
    assert f"books/{BOOK}/read?review=1#pdf-3" in page  # первая непросмотренная
    assert "просмотрено 1 из 3" in sn.index_html(tmp_path)
    ex = sn.export(tmp_path, "r1")
    assert ex["state"][BOOK]["notes"][0]["text"] == "x"
    for bad in ({"version": 2, "books": []}, {"version": 1, "books": [{"id": "x", "pages": [1]}]},
                {"version": 1, "books": [{"id": BOOK, "pages": []}]}):  # fmt: skip
        with pytest.raises(ValueError):
            sn.save_task(tmp_path, "r2", bad)


def test_service_routes(tmp_path):
    store = Store(tmp_path / "data")
    store.save(JobInfo(BOOK, "b.pdf", status="done"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, Worker(store, llm=False)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(
            base + path, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"},
        )  # fmt: skip
        return json.loads(urllib.request.urlopen(req).read())

    try:
        r = post("/api/review/t1", {"version": 1, "books": [{"id": BOOK, "pages": [5, 6]}]})
        assert r["url"] == "review/t1/"
        try:
            post("/api/review/t2", {"version": 1, "books": [{"id": "f" * 16, "pages": [1]}]})
            raise AssertionError("книги нет — ожидали 400")
        except urllib.error.HTTPError as e:
            assert e.code == 400
        n = post(f"/books/{BOOK}/notes", {"op": "save", "note": {"text": "обрыв", "page": 5}})
        post(f"/books/{BOOK}/notes", {"op": "viewed", "page": 5})
        st = json.loads(urllib.request.urlopen(f"{base}/books/{BOOK}/notes.json").read())
        assert st["notes"][0]["id"] == n["id"] and st["viewed"].keys() == {"5"}
        assert st["task_pages"] == [5, 6]
        # задание вычитки на личной книге (полка eval не нужна); ссылка — в свёрнутом списке
        home = urllib.request.urlopen(base + "/").read().decode()
        assert 'href="review/t1/"' in home.split("<details>")[1]
        page = urllib.request.urlopen(base + "/review/t1/").read().decode()
        assert "просмотрено 1 из 2" in page
        ex = json.loads(urllib.request.urlopen(base + "/review/t1/notes.json").read())
        assert ex["state"][BOOK]["notes"][0]["text"] == "обрыв"
        try:
            post("/books/ffffffffffffffff/notes", {"op": "viewed", "page": 1})
            raise AssertionError("ожидали 404")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        httpd.shutdown()


def _layer(fid="abcdef012345", sha=""):
    return {"version": 1, "fb2_sha": sha, "pages": [5], "findings": [
        {"id": fid, "s": 3, "start": 4, "end": 9, "page": 5, "cls": "T7",
         "name": "выделение потеряно", "note": "курсив", "where": "слово"},
        {"id": "bbbbbbbbbbbb", "s": 4, "start": 7, "end": 2, "page": 5, "cls": "T1",
         "name": "потерян текст", "note": "нет строки", "where": "", "pdf": True},
    ]}  # fmt: skip


def test_judge_layer_and_verdicts(tmp_path):
    root = tmp_path
    (root / "books").mkdir()
    (root / "books" / f"{BOOK}.fb2").write_text("<x/>", "utf-8")
    lay = sn.save_layer(root, BOOK, _layer())
    assert lay["findings"][1]["start"] is None  # конец раньше начала — ко всему блоку
    with pytest.raises(ValueError):
        sn.apply(root, BOOK, {"op": "verdict", "id": "ffffffffffff", "verdict": "yes"})
    with pytest.raises(ValueError):
        sn.apply(root, BOOK, {"op": "verdict", "id": "abcdef012345", "verdict": "да"})
    sn.apply(
        root, BOOK, {"op": "verdict", "id": "abcdef012345", "verdict": "no", "comment": "есть"}
    )
    st = sn.book_state(root, BOOK)
    assert st["judge"][0]["verdict"] == "no" and st["judge"][0]["comment"] == "есть"
    assert "verdict" not in st["judge"][1] and st["judge_pages"] == [5]
    sn.save_layer(root, BOOK, _layer())  # перезаливка слоя ответы не теряет
    assert sn.book_state(root, BOOK)["judge"][0]["verdict"] == "no"
    sn.apply(root, BOOK, {"op": "verdict", "id": "abcdef012345", "verdict": ""})
    assert "verdict" not in sn.book_state(root, BOOK)["judge"][0]
    # слой другой сборки книги не показывается
    sn.save_layer(root, BOOK, _layer(sha="0" * 16))
    st = sn.book_state(root, BOOK)
    assert st.get("judge_stale") and "judge" not in st
    sn.save_layer(root, BOOK, _layer(sha=sn.file_sha(root / "books" / f"{BOOK}.fb2")))
    assert len(sn.book_state(root, BOOK)["judge"]) == 2


def test_judge_layer_route(tmp_path):
    store = Store(tmp_path / "data")
    store.save(JobInfo(BOOK, "b.pdf", status="done"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, Worker(store, llm=False)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(
            base + path, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"},
        )  # fmt: skip
        return json.loads(urllib.request.urlopen(req).read())

    try:
        assert post(f"/api/judge/{BOOK}", _layer())["findings"] == 2
        r = post(f"/books/{BOOK}/notes", {"op": "verdict", "id": "abcdef012345", "verdict": "yes"})
        assert r["verdict"] == "yes"
        st = json.loads(urllib.request.urlopen(f"{base}/books/{BOOK}/notes.json").read())
        assert st["judge"][0]["verdict"] == "yes"
        with pytest.raises(urllib.error.HTTPError):
            post("/api/judge/ffffffffffffffff", _layer())
    finally:
        httpd.shutdown()
