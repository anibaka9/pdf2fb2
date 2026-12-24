"""Визуальный судья на поддельном клиенте: вход и проверку ответа делает код; замер — по
готовым вердиктам."""

import json

import pytest
from test_reader import paged_book

from pdf2fb2 import judge as jg
from pdf2fb2 import judgeeval as je
from pdf2fb2.fb2 import write
from pdf2fb2.llm import LLMError, Reply


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.calls: list[dict] = []

    def stage(self, name):
        return {"model": "fake"}

    def chat(self, stage, prompt, system=None, images=None, **kw):
        self.calls.append({"stage": stage, "prompt": prompt, "images": images or [], **kw})
        data = self.answer(prompt)
        if isinstance(data, Exception):
            raise data
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        return Reply(text=text, cost=0.001, cached=False)


def _pair(**kw):
    base = dict(
        page=3,
        pdf_png=b"PDF",
        book_png=b"BOOK",
        blocks=["b1 # Глава 1", "b2 Первый абзац книги про кроликов и удавов."],
        start="page-3",
    )
    return jg.Pair(**{**base, **kw})


CLASSES = [("P1", "обрыв", "фраза продолжается"), ("T1", "потерян текст", "нет строки")]


def test_verify_keeps_only_checkable():
    raw = {
        "defects": [
            {"class": "P1", "where": "абзац книги про кроликов", "block": "b2", "note": "обрыв"},
            {"class": "T1", "where": "строка только в PDF", "block": None, "note": "нет"},
            {"class": "S9", "where": "Первый абзац", "note": "класс не из списка"},
            {"class": "P1", "where": "зебра квантовый леденец", "note": "выдумка"},
            {"class": "P1", "where": "абзац книги про кроликов", "block": "b2", "note": "повтор"},
            {"class": "t1: потерян", "where": "", "note": "без цитаты, id с пояснением"},
            "не объект",
        ]
    }
    found, dropped = jg.verify(
        raw, {"P1", "T1"}, "b2 Первый абзац книги про кроликов", "Строка только в PDF."
    )
    assert [(f.cls, f.found_in) for f in found] == [("P1", "book"), ("T1", "pdf"), ("T1", "")]
    assert len(dropped) == 3
    assert any("не из списка" in d for d in dropped)
    assert any("цитаты нет" in d for d in dropped)
    # голый список вместо объекта — тоже ответ; мусор — «не по схеме»
    found, _ = jg.verify([{"class": "P1", "where": "", "note": ""}], {"P1"}, "", "")
    assert [f.cls for f in found] == ["P1"]
    assert jg.verify({"x": 1}, {"P1"}, "", "")[1] == ["ответ не по схеме: нет списка defects"]


def test_span_and_pages():
    pages = jg.anchors(["page-1", "page-3", "page-5", "n1", "page-x"])
    assert pages == [1, 3, 5]
    assert jg.span(3, pages) == ("page-3", "page-5")
    assert jg.span(4, pages) == ("page-3", "page-5")  # своего якоря нет: абзац начат раньше
    assert jg.span(5, pages) == ("page-5", None)
    assert jg.span(0, pages) == (None, "page-1")
    assert jg.parse_pages("3,5-7, 9-8,40", 10) == [3, 5, 6, 7]


def test_judge_pair_order_and_prompt():
    client = FakeClient(lambda p: {"defects": [{"class": "P1", "where": "Первый абзац книги"}]})
    v = jg.judge_pair(client, _pair(), "book", "", CLASSES, order="book-first")
    call = client.calls[0]
    assert call["images"] == [b"BOOK", b"PDF"]
    assert "Картинка 1 — место в книге" in call["prompt"]
    assert "- P1: обрыв. фраза продолжается" in call["prompt"]
    assert "b2 Первый абзац книги" in call["prompt"]
    assert v.classes == {"P1"} and v.cost == 0.001 and v.order == "book-first"
    jg.judge_pair(client, _pair(), "book", "", CLASSES, order="pdf-first", tag="2")
    assert client.calls[1]["images"] == [b"PDF", b"BOOK"]
    assert client.calls[1]["prompt"].endswith("(проверка 2)")
    # порядок по умолчанию — случайный, но один и тот же для пары
    assert jg.order_for("b", 3) == jg.order_for("b", 3)
    assert {jg.order_for("b", p) for p in range(20)} == {"pdf-first", "book-first"}


def test_judge_pair_errors_and_empty_book():
    v = jg.judge_pair(FakeClient(lambda p: LLMError("HTTP 500")), _pair(), "b", "", CLASSES)
    assert v.error.startswith("LLMError") and not v.findings
    v = jg.judge_pair(FakeClient(lambda p: "не json"), _pair(), "b", "", CLASSES)
    assert v.error.startswith("JSONDecodeError")
    client = FakeClient(lambda p: {"defects": []})
    v = jg.judge_pair(client, _pair(book_png=b"", blocks=[], empty=True), "b", "", CLASSES)
    assert client.calls[0]["images"] == [b"PDF"]
    assert "в книге ничего не нашлось" in client.calls[0]["prompt"]
    assert v.findings == [] and not v.error


def test_class_list_visible_only():
    ids = [c[0] for c in jg.class_list()]
    assert "P1" in ids and "N3" in ids
    assert "M1" not in ids and "S3" not in ids  # по паре страниц не видно


def _browser_ok() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001 — нет playwright или браузера: тест пропускается
        return False


@pytest.mark.skipif(not _browser_ok(), reason="нет playwright/chromium (extra lab)")
def test_renderer_cuts_place(tmp_path):
    fb2 = tmp_path / "b.fb2"
    write(paged_book(), fb2)
    with jg.Renderer() as r:
        png, blocks, start, partial = r.book_place(fb2, 1)
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and start == "page-1" and not partial
        assert blocks[0] == "## Глава 1"  # прошлый блок — название книги — не берётся
        assert any("Длинный абзац" in b for b in blocks)
        assert "[сноска] Текст сноски." in blocks  # сноска места — под ним
        assert not any("Ещё на стр. 3" in b for b in blocks)
        # у стр. 3 свой якорь: место — с предыдущего блока (хвост прошлой страницы)
        _, blocks, start, _ = r.book_place(fb2, 3)
        assert start == "page-3"
        assert any("Ещё на стр. 3" in b for b in blocks)
        assert not any("вложенный" in b for b in blocks)


def _row(kind, book, page, truth, got, known=(), key=None):
    return {
        "sample": {
            "kind": kind,
            "book": book,
            "page": page,
            "truth": list(truth),
            "known": list(known),
            "key": key or f"{kind}:{book}:{page}",
        },
        "verdict": {
            "findings": [{"cls": c} for c in got],
            "dropped": [],
            "cost": 0.002,
            "cached": False,
            "error": "",
        },
    }


def test_score_mutations_and_reference():
    known = ["broken", "glued", "missing", "extra"]
    rows = [
        _row("mut", "a", 1, ["P1"], ["P1"]),
        _row("mut", "a", 2, ["P1"], ["P2"]),  # семья, не строго
        _row("mut", "a", 3, ["P1"], []),
        _row("base", "a", 1, [], []),
        _row("base", "a", 2, [], ["P2"]),  # было и на исходной — не «новое»
        _row("ref", "r", 1, ["broken"], ["P1", "S2"], known),
        _row("ref", "r", 2, [], ["P1"], known),  # ложное на чистой
        _row("ref", "r", 3, [], [], known),
        _row("assert", "gut-36227-der-fremde", 5, ["P6", "broken"], ["P6"], known),
    ]
    s = je.score(rows)
    m = s["mutations"]["P1"]
    assert m == {"n": 3, "recall": 0.333, "recall_family": 0.667, "new": 0.333, "base_had": 1}
    assert s["base_pages"] == 2 and s["base_clean"] == 1
    assert s["reference_recall"]["broken"] == {"n": 2, "recall": 1.0}
    assert s["reference_recall"]["assert:P6"] == {"n": 1, "recall": 1.0}
    assert s["reference_precision"]["P1"] == {"n": 2, "precision": 0.5, "unverified": 0}
    assert s["reference_precision"]["S2"]["unverified"] == 1
    assert s["reference_clean"] == {"pages": 2, "silent": 0.5, "silent_verifiable": 0.5}
    assert s["cost_per_page"] == 0.002


def test_repeatability():
    a = [_row("ref", "r", 1, [], ["P1"]), _row("ref", "r", 2, [], ["P1", "T1"])]
    b = [_row("ref", "r", 1, [], ["P1"]), _row("ref", "r", 2, [], ["P1"])]
    r = je.repeatability(a, b)
    assert r["pairs"] == 2 and r["identical"] == 0.5 and r["jaccard"] == 0.75
    assert r["per_class"] == {"P1": "2/2", "T1": "0/1"}


def test_truth_groups():
    t = {"broken": 2, "glued": 0, "missing": 3, "extra": 9}
    assert je.truth_groups(t, "gutenberg-tei") == (
        ["broken", "extra"],
        ["broken", "glued", "missing", "extra"],
    )
    bad, known = je.truth_groups(t, "arxiv-1col")
    assert bad == ["broken"] and "extra" not in known


def test_verify_extra_text_must_be_in_book():
    raw = {"defects": [{"class": "T5", "where": "Колонтитул страницы 12"}]}
    found, dropped = jg.verify(raw, {"T5"}, "книга без него", "Колонтитул страницы 12")
    assert found == [] and "только в PDF" in dropped[0]
