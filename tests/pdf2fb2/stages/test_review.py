"""Модель-рецензент на поддельном клиенте: вход собирает код, замечания проверяет код."""

import json

import pytest

from pdf2fb2.build.rules import build
from pdf2fb2.checks import report as checks
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.llm.client import LLMError, Reply
from pdf2fb2.model.book import Book, Cell, Section, Table, Text, para
from pdf2fb2.pipeline import convert
from pdf2fb2.stages.review import KINDS, pick_pages, review, verify


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.calls: list[dict] = []

    def chat(self, stage, prompt, system=None, images=None, **kw):
        self.calls.append({"stage": stage, "prompt": prompt, "images": images or []})
        data = self.answer(prompt)
        if isinstance(data, Exception):
            raise data
        return Reply(text=json.dumps(data, ensure_ascii=False), cost=0.002, cached=False)


def _built(book_pdf):
    doc = extract(book_pdf)
    b = build(doc, book_pdf)
    rep = checks.run(doc, b.book, extra_dropped=b.dropped, structure=b.structure)
    return doc, b, rep


def test_verify_keeps_only_checkable(book_pdf):
    doc = extract(book_pdf)
    line = next(
        ln.text for ln in doc.lines if ln.page == 2 and ln.role == "body" and len(ln.text) > 30
    )
    quote = " ".join(line.split()[-4:])  # с номером строки «2.N» — только на стр. 3
    raw = {
        "notes": [
            {
                "page": 3,
                "kind": "нет подзаголовков",
                "text": "ok",
                "quote": quote,
                "confidence": 0.9,
            },
            # цитата есть, но на другой странице — место берётся по цитате
            {"page": 9, "kind": "прочее", "text": "moved", "quote": quote, "confidence": 0.8},
            {"page": 99, "kind": "прочее", "text": "нет такой страницы", "confidence": 0.9},
            {"page": 2, "kind": "что-то своё", "text": "вид не из списка", "confidence": 0.9},
            {"page": 2, "kind": "прочее", "text": "выдумка", "quote": "zebra quantum lollipop"},
            {"page": 4, "kind": "прочее", "text": "сомневаюсь", "confidence": 0.1},
            {"page": 5, "kind": "врезка", "text": "вид по началу", "confidence": 0.7},
            "не объект",
        ]
    }
    notes, dropped, low = verify(raw, doc)
    assert [(n.page, n.kind, n.text) for n in notes] == [
        (3, "нет подзаголовков", "ok"),
        (3, "прочее", "moved"),
        (5, "врезка или заметка на полях не выделена", "вид по началу"),
    ]
    assert low == 1
    assert len(dropped) == 4
    assert any("страницы 99" in d for d in dropped)
    assert any("цитаты нет" in d for d in dropped)
    assert verify({"oops": 1}, doc)[1] == ["ответ не по схеме: нет списка notes"]


def test_review_prompt_and_report(book_pdf, tmp_path):
    doc, b, rep = _built(book_pdf)

    def answer(prompt):
        return {
            "notes": [
                {
                    "page": 6,
                    "kind": "подозрительно короткий раздел",
                    "text": "глава 2 короче остальных",
                    "quote": None,
                    "confidence": 0.7,
                }
            ]
        }

    client = FakeClient(answer)
    rv = review(doc, b.book, rep.checks, book_pdf, client, b.structure)
    call = client.calls[0]
    assert call["stage"] == "review"
    assert "## Скелет книги" in call["prompt"] and "Chapter 2" in call["prompt"]
    assert all(k in call["prompt"] for k in KINDS)
    assert len(call["images"]) == rv.images
    assert [n.page for n in rv.notes] == [6]
    c = rv.check()
    assert c.status == checks.WARN and "1 замечаний" in c.summary
    assert c.numbers["notes"] == 1 and c.numbers["dropped"] == 0
    assert c.numbers["kinds"] == {"подозрительно короткий раздел": 1}
    assert c.numbers["cost"] == 0.002

    before = rep.status
    rep.add(c, rv.lines())
    assert rep.status == before  # мнение модели на итог не влияет
    assert rep.checks[-1].name == "формат FB2"  # рецензент — перед форматом
    assert rep.status != checks.FAIL
    from pdf2fb2_lab.bench import summarize

    rep.save(tmp_path / "report.json")
    got = summarize(json.loads((tmp_path / "report.json").read_text(encoding="utf-8")))
    assert got["review_notes"] == 1 and got["review_dropped"] == 0
    md = rep.markdown()
    assert "## Замечания рецензента" in md
    assert "- стр. 6 · **подозрительно короткий раздел** — глава 2 короче остальных" in md
    assert "Мнение модели" in md
    head, section = md.split("## Замечания рецензента")
    assert "**рецензент**" not in head  # не в общем списке проверок
    assert "- 💬 **рецензент** — 1 замечаний" in section


def test_review_model_error_is_warning(book_pdf):
    doc, b, rep = _built(book_pdf)
    rv = review(doc, b.book, rep.checks, book_pdf, FakeClient(lambda p: LLMError("boom")))
    c = rv.check()
    assert c.status == checks.WARN and "не выполнен" in c.summary and not rv.notes


def test_review_request_repeats_on_rerun(book_pdf):
    """Повторный прогон той же книги — тот же запрос рецензента (ответ из кэша, $0), хотя
    этапы до него взяли ответы из кэша: цена и число новых вызовов в сводке другие."""
    import dataclasses

    doc, b, rep = _built(book_pdf)

    def run(cost: str, calls: int):
        extra = [
            checks.Check("профиль", checks.OK, f"из модели: название; ${cost}"),
            checks.Check("вычитка", checks.OK, f"merge_auto: 3, llm_calls: {calls}; ${cost}"),
            checks.Check("переделка", checks.OK, f"2 правки, ${cost} (из кэша {calls})"),
        ]
        cl = FakeClient(lambda p: {"notes": []})
        review(doc, b.book, [dataclasses.replace(c) for c in rep.checks] + extra, book_pdf, cl)
        return cl.calls[0]

    first, again = run("0.0123", 4), run("0.0000", 0)
    assert first["prompt"] == again["prompt"]
    assert first["images"] == again["images"]
    assert "$0" not in first["prompt"] and "llm_calls" not in first["prompt"]
    assert "merge_auto: 3" in first["prompt"]


def test_pick_pages_finds_layout_table():
    """Таблица из строк вёрстки (пустые ячейки, продолжения со строчной) — в выборке."""
    from pdf2fb2.model.ir import Doc, Page

    rows = [
        ["Size", "Type"],
        ["From a few", "Small early"],
        ["", "state (Ur"],
        ["thousand to", "in XVIII-"],
        ["tens of thou-", ""],
    ]
    table = Table(
        rows=[[Cell([Text(c)]) for c in r] for r in rows],
        sources=["p0002l001"],
    )
    sec = Section(title=[para("One", "p0000l000")], content=[para("x" * 50, "p0000l001"), table])
    book = Book(title="t", lang="en", sections=[sec])
    doc = Doc("t.pdf", [Page(i, 100, 100) for i in range(5)], [], [], {})
    got = pick_pages(doc, book, [])
    assert got and got[0].page == 3 and "table" in got[0].kinds


@pytest.mark.slow
def test_convert_without_llm_skips_review(book_pdf, tmp_path):
    rep = convert(book_pdf, tmp_path / "b.fb2", tmp_path / "work", llm=False)
    c = next(c for c in rep.checks if c.name == "рецензент")
    assert c.status == checks.OK and "пропущен" in c.summary
    assert "💬 **рецензент** — пропущен: без моделей" in rep.markdown()


def test_review_does_not_change_verdict():
    """Решение человека 2026-12-23: итог книги — только проверки кода."""
    ok = checks.Report(checks.OK, [checks.Check("формат FB2", checks.OK, "ok")])
    ok.add(checks.Check("рецензент", checks.WARN, "7 замечаний"), ["стр. 1 · **прочее** — x"])
    assert ok.status == checks.OK
    assert ok.markdown().startswith("# Отчёт проверок: ✅")
    bad = checks.Report(checks.OK, [checks.Check("формат FB2", checks.OK, "ok")])
    bad.add(checks.Check("рецензент", checks.WARN, "не выполнен: boom"))
    assert bad.status == checks.OK
    warn = checks.Report(checks.WARN, [checks.Check("сноски", checks.WARN, "x")])
    warn.add(checks.Check("рецензент", checks.OK, "0 замечаний"))
    assert warn.status == checks.WARN


def test_bench_diff_does_not_score_reviewer():
    from pdf2fb2_lab import bench

    old = {"books": [{"name": "a", "status": "ok", "checks": {"рецензент": "ok"}}]}
    new = {"books": [{"name": "a", "status": "ok", "checks": {"рецензент": "warn"}}]}
    d = bench.diff(old, new)
    assert "· рецензент: ✅ → ⚠️" in d and "↓" not in d
