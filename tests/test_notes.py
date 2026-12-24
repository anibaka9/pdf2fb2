"""Вычитка человеком (`notes.py`): хранение замечаний в сервисе, задание, привязка замечания
к блоку и странице, раскладка по классам (модель подменена), замер по замечаниям."""

import json
import threading
import types
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from test_placemap import paged

from pdf2fb2 import notes as nt
from pdf2fb2 import placemap
from pdf2fb2.fb2 import write
from pdf2fb2.service import JobInfo, Store, Worker, make_handler

BOOK = "0123456789abcdef"


def test_apply_save_edit_delete_viewed(tmp_path):
    n = nt.apply(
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
    e = nt.apply(tmp_path, BOOK, {"op": "save", "note": {"id": n["id"], "text": "иначе",
                                                          "s": 99, "severity": ""}})  # fmt: skip
    assert e["text"] == "иначе" and e["s"] == 5 and e["severity"] == ""
    nt.apply(tmp_path, BOOK, {"op": "viewed", "page": 12})
    st = nt.book_state(tmp_path, BOOK)
    assert len(st["notes"]) == 1 and "12" in st["viewed"]
    assert nt.apply(tmp_path, BOOK, {"op": "viewed", "page": 12, "on": False})["on"] is False
    nt.apply(tmp_path, BOOK, {"op": "delete", "id": n["id"]})
    assert nt.load_book(tmp_path, BOOK) == {
        "notes": [],
        "viewed": {},
        "updated": nt.load_book(tmp_path, BOOK)["updated"],
    }
    for bad in (
        {"op": "save", "note": {"text": "  "}},
        {"op": "save", "note": {"text": "x", "severity": "huge"}},
        {"op": "delete", "id": "nope"},
        {"op": "viewed", "page": 0},
        {"op": "drop"},
    ):
        with pytest.raises(ValueError):
            nt.apply(tmp_path, BOOK, bad)
    with pytest.raises(ValueError):
        nt.apply(tmp_path, "../etc", {"op": "viewed", "page": 1})


def test_task_pages_and_html(tmp_path):
    t = nt.save_task(
        tmp_path,
        "r1",
        {"version": 1, "books": [{"id": BOOK, "title": "Книга <b>", "pages": [3, 2, 2, 4]}]},
    )
    assert t["books"][0]["pages"] == [2, 3, 4]
    nt.apply(tmp_path, BOOK, {"op": "viewed", "page": 2})
    nt.apply(tmp_path, BOOK, {"op": "save", "note": {"text": "x", "page": 3, "s": 1}})
    assert nt.book_state(tmp_path, BOOK)["task_pages"] == [2, 3, 4]
    page = nt.task_html(tmp_path, t)
    assert "Книга &lt;b&gt;" in page and "просмотрено 1 из 3" in page
    assert f"books/{BOOK}/read?review=1#pdf-3" in page  # первая непросмотренная
    assert "просмотрено 1 из 3" in nt.index_html(tmp_path)
    ex = nt.export(tmp_path, "r1")
    assert ex["state"][BOOK]["notes"][0]["text"] == "x"
    for bad in ({"version": 2, "books": []}, {"version": 1, "books": [{"id": "x", "pages": [1]}]},
                {"version": 1, "books": [{"id": BOOK, "pages": []}]}):  # fmt: skip
        with pytest.raises(ValueError):
            nt.save_task(tmp_path, "r2", bad)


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
        assert "вычитка" in urllib.request.urlopen(base + "/").read().decode()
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


def _book(tmp_path):
    """Книга `paged()` (3 страницы) и карта просмотра: блок → его страницы."""
    book, pages, parts = paged()
    fb2 = tmp_path / "b.fb2"
    write(book, fb2)
    pm = placemap.build(fb2, pages)
    els = []
    for i, u in enumerate(pm.units):
        if not u.notes:
            els.append([pm.tree.getpath(u.el), [[p - 1, 0, 0, 10, 10] for p in pm.pages_of(i)]])
    smap = {"pages": [[600, 800]] * 3, "els": els}
    return fb2, pm, smap, parts


def test_book_index_resolve_and_agree(tmp_path):
    fb2, pm, smap, (a, b1, b2, c, d1, d2, e) = _book(tmp_path)
    ix = nt.BookIndex(tmp_path / "b.pdf", fb2, smap, pm)
    s_b = next(s for s, p in enumerate(ix.paths) if ix.texts[ix.unit_of_path[p]].startswith(b1))
    i = ix.unit(s_b)
    # замечание к началу абзаца B — стр. 1, к его продолжению — стр. 2
    assert ix.page_at(i, 0) == 1 and ix.page_at(i, len(b1) + 5) == 2
    note = {"s": s_b, "start": len(b1) + 5, "end": len(b1) + 12, "page": 1}
    assert nt.resolve(note, ix) == (i, 2)
    # без data-s — по цитате на странице просмотра
    assert nt.resolve({"s": None, "quote": c[:30], "page": 2}, ix)[0] == ix.locate(c, pm.place(2))
    # карта просмотра согласна с картой мест; сдвинутая на страницу — нет
    assert ix.agree(2, pm.place(2))[0] == 1.0
    shifted = {
        **smap,
        "els": [[p, [[(r[0] + 1) % 3, *r[1:]] for r in rs]] for p, rs in smap["els"]],
    }
    bad = nt.BookIndex(tmp_path / "b.pdf", fb2, shifted, pm)
    assert bad.agree(2, pm.place(2))[0] < nt.AGREE_MIN


def test_parse_classes_and_questions(tmp_path):
    known = {"T7", "F7", "P1"}
    cs, new, dropped = nt.parse_classes(
        {"classes": [{"class": "t7", "confidence": 0.9, "why": "курсив"},
                     {"class": "X9", "confidence": 1}, {"class": "T7", "confidence": 0.2},
                     {"class": "NEW", "confidence": "0.5"}],
         "new": {"name": "пробел потерян", "description": "…"}},
        known,
    )  # fmt: skip
    assert [c["class"] for c in cs] == ["T7", "NEW"] and new["name"] == "пробел потерян"
    assert any("X9" in d for d in dropped)
    items = [
        {"book": BOOK, "id": "a1", "text": "курсив", "page": 3,
         "classes": [{"class": "T7", "confidence": 0.95, "why": ""}]},
        {"book": BOOK, "id": "b2", "text": "что-то", "page": 4,
         "classes": [{"class": "P1", "confidence": 0.5, "why": "обрыв?"}]},
        {"book": BOOK, "id": "c3", "text": "новое", "page": 4, "new": new,
         "classes": [{"class": "NEW", "confidence": 0.9, "why": ""}]},
    ]  # fmt: skip
    assert [nt.is_question(x) for x in items] == [False, True, True]
    md = nt.questions_md(items, [("P1", "абзац оборван", "")])
    assert "`b2`" in md and "`c3`" in md and "`a1`" not in md and "пробел потерян" in md
    ans = tmp_path / "answers.txt"
    ans.write_text("b2 нет\nc3 T1  # пробел — текст\n", "utf-8")
    fin = nt.final_classes(items, ans)
    assert fin == {(BOOK, "a1"): {"T7"}, (BOOK, "b2"): set(), (BOOK, "c3"): {"T1"}}
    assert nt.final_classes(items)[(BOOK, "b2")] == set()  # без ответа: только уверенные


class FakeClient:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def chat(self, stage, prompt, system=None, images=None):
        self.prompts.append((prompt, len(images or [])))
        return types.SimpleNamespace(cost=0.001, json=lambda: self.answer)


class FakeRenderer:
    def __init__(self, pm):
        self.pm, self.marks = pm, []

    def book_map(self, pdf, fb2):
        return self.pm

    def pair(self, pdf, fb2, page, mark=None):
        self.marks.append((page, mark))
        return types.SimpleNamespace(pdf_png=b"p", book_png=b"b")


def test_classify_with_fake_model(tmp_path, monkeypatch):
    fb2, pm, smap, (a, b1, b2, c, d1, d2, e) = _book(tmp_path)
    data = tmp_path / "data"
    (data / "books").mkdir(parents=True)
    (data / "inbox").mkdir()
    (data / "books" / f"{BOOK}.fb2").write_bytes(fb2.read_bytes())
    (data / "books" / f"{BOOK}.pages.json").write_text(json.dumps(smap), "utf-8")
    ix = nt.BookIndex(tmp_path / "b.pdf", fb2, smap, pm)
    s_c = next(s for s, p in enumerate(ix.paths) if ix.texts[ix.unit_of_path[p]].startswith(c))
    export = {
        "books": [{"id": BOOK, "title": "Книга", "pages": [2]}],
        "state": {BOOK: {"notes": [
            {"id": "n1", "s": s_c, "quote": c[:12], "start": 0, "end": 12, "page": 2,
             "text": "курсив потерялся", "severity": "minor"},
        ], "viewed": {"2": "t"}}},
    }  # fmt: skip
    folder = tmp_path / "task"
    folder.mkdir()
    client = FakeClient({"classes": [{"class": "T7", "confidence": 0.9, "why": "курсив"}]})
    r = FakeRenderer(pm)
    items = nt.classify(folder, data, export, client=client, renderer=r, log=lambda *_: None)
    assert items[0]["classes"][0]["class"] == "T7" and items[0]["page"] == 2
    assert r.marks == [(2, (ix.unit(s_c), 0, 12))]
    prompt, n_img = client.prompts[0]
    assert "курсив потерялся" in prompt and "мелочь" in prompt and n_img == 2
    assert (folder / "classified.json").exists() and "спорных 0" in (
        folder / "questions.md"
    ).read_text("utf-8")
    # повторно — из готового, модель не зовётся
    nt.classify(folder, data, export, client=client, renderer=r, log=lambda *_: None)
    assert len(client.prompts) == 1


def test_score_matches_by_place_and_family(tmp_path):
    folder = tmp_path / "t"
    folder.mkdir()
    key = {"books": {BOOK: {"kept": [2, 3, 4], "pages": {
        "2": {"judge": {"findings": [
            {"cls": "P1", "where": "x", "note": "", "unit": 10},  # совпало семьёй (P6)
            {"cls": "T2", "where": "лишнее", "note": "колонтитул", "unit": 30},  # не нашёл человек
        ]}, "report": ["P1", "P2"]},
        "3": {"judge": {"findings": []}, "report": []},
        "4": {"judge": {"findings": [{"cls": "T7", "where": "y", "note": "", "unit": 50}]},
              "report": []},
    }}}}  # fmt: skip
    export = {"state": {BOOK: {"viewed": {"2": "t", "3": "t"}, "notes": []}}}
    items = [
        {"book": BOOK, "id": "a", "page": 2, "unit": 11,
         "classes": [{"class": "P6", "confidence": 0.9, "why": ""}]},
        {"book": BOOK, "id": "b", "page": 3, "unit": 20,
         "classes": [{"class": "T7", "confidence": 0.9, "why": ""}]},
        {"book": BOOK, "id": "c", "page": 4, "unit": 50,  # страница не просмотрена
         "classes": [{"class": "T7", "confidence": 0.9, "why": ""}]},
    ]  # fmt: skip
    for name, obj in (("key.json", key), ("notes.json", export), ("classified.json", items)):
        (folder / name).write_text(json.dumps(obj, ensure_ascii=False), "utf-8")
    res = nt.score(folder)
    assert res["pages_viewed"] == 2 and res["notes_on_viewed"] == 2 and res["pages_clean"] == 0
    j = res["sources"]["judge"]
    assert j["classes"]["P1"]["precision"] == 0 and j["classes"]["P1"]["precision_family"] == 1
    assert j["classes"]["P6"]["recall_family"] == 1 and j["classes"]["T7"]["recall"] == 0
    assert j["classes"]["T2"]["precision_family"] == 0
    assert [m["class"] for m in res["missed_by_human"]] == ["T2"]
    rep = res["sources"]["report"]
    assert rep["any"] == {"precision": 1.0, "recall": 0.5, "claims": 1, "bad": 2}
    assert "возможно, пропустил человек (1)" in nt.render(res)
