"""Вычитка человеком, сторона лаборатории (`pdf2fb2_lab/notes.py`): страницы отчёта, привязка
замечания к блоку и странице, раскладка по классам (модель подменена), замер по замечаниям.
Хранение замечаний и маршруты сервиса — `tests/service/test_notes_store.py`."""

import json
import types

from test_placemap import paged

from pdf2fb2.output.fb2 import write
from pdf2fb2_lab import notes as nt
from pdf2fb2_lab import placemap

BOOK = "0123456789abcdef"

REPORT = """# Отчёт проверок: ⚠️

- ✅ **происхождение** — всё на месте
- ⚠️ **форма абзацев** — оборваны 16%
  - стр. 3: …position-
  - стр. 7: …fully
- ⚠️ **обрывки** — много
  - больше всего на стр. 12 (5), 14 (3), 20–21 (2)
- ✅ **символы** — U+FFFD 1
  - U+FFFD: стр. 4 (1 стр.)
- ⚠️ **символы** — частного использования
  - частного использования: стр. 5, 6 (2 стр.)

## Скелет книги

- 1 / Глава (стр. 99)
"""


def test_report_pages():
    p = nt.report_pages(REPORT)
    assert p[3] == {"P1", "P2", "P4", "P6"} and 7 in p
    assert p[12] == {"P1", "P2"} and p[14] == {"P1", "P2"} and {20, 21} <= set(p)
    assert p[5] == {"T3", "T6"} and p[6] == {"T3", "T6"}
    assert 4 not in p  # ✅ — не утверждение о странице
    assert 99 not in p  # скелет — не проверки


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


def test_quote_span():
    t = "Мы начинаем изучение  систем с того, что исследуем"
    a, b = nt.quote_span(t, "изучение систем")
    assert t[a:b] == "изучение  систем"
    a, b = nt.quote_span(t, "начинаем … того")
    assert t[a:b].startswith("начинаем") and t[a:b].endswith("того")
    assert nt.quote_span(t, "нет такого") is None
    assert nt.quote_span(t, "") is None


def test_score_uses_verdicts(tmp_path):
    folder = tmp_path / "t"
    folder.mkdir()
    f1 = {"cls": "T7", "where": "a", "note": "", "unit": 10}
    f2 = {"cls": "T7", "where": "b", "note": "", "unit": 30}
    f3 = {"cls": "P1", "where": "c", "note": "", "unit": 50}
    f4 = {"cls": "S1", "where": "d", "note": "", "unit": 70}
    key = {"books": {BOOK: {"kept": [2], "pages": {"2": {"judge": {"findings": [f1, f2, f3, f4]},
                                                           "report": []}}}}}  # fmt: skip
    fid = [nt.finding_id(BOOK, 2, f) for f in (f1, f2, f3)]
    v = {fid[0]: {"verdict": "yes"}, fid[1]: {"verdict": "no"}, fid[2]: {"verdict": "unsure"}}
    export = {"state": {BOOK: {"viewed": {"2": "t"}, "notes": [], "verdicts": v}}}
    items = [
        {"book": BOOK, "id": "a", "page": 2, "unit": 10,  # та же беда, что подтверждённая f1
         "classes": [{"class": "T7", "confidence": 0.9, "why": ""}]},
        {"book": BOOK, "id": "b", "page": 2, "unit": 90,  # судья пропустил
         "classes": [{"class": "T7", "confidence": 0.9, "why": ""}]},
    ]  # fmt: skip
    for name, obj in (("key.json", key), ("notes.json", export), ("classified.json", items)):
        (folder / name).write_text(json.dumps(obj, ensure_ascii=False), "utf-8")
    res = nt.score(folder)
    j = res["sources"]["judge"]["classes"]
    assert j["T7"]["claims"] == 2 and j["T7"]["precision"] == 0.5
    assert j["T7"]["pos"] == 2 and j["T7"]["recall"] == 0.5
    assert j["P1"]["claims"] == 0 and j["P1"]["unsure"] == 1
    assert [m["class"] for m in res["missed_by_human"]] == ["S1"]
    assert res["verdicts"]["T7"] == {"yes": 1, "no": 1}
    assert "ответы человека" in nt.render(res)
