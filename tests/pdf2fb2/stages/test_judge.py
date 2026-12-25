"""Судья в отчёте (этап 23d) на поддельном клиенте: выборка, проверка ответа, строка шапки."""

import json

import pytest

from pdf2fb2.build.rules import build
from pdf2fb2.checks import report as checks
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.llm.client import BudgetExceeded, LLMError, Reply
from pdf2fb2.pipeline import convert
from pdf2fb2.stages import judge


class FakeClient:
    def __init__(self, answer, cost=0.004, cfg=None):
        self.answer = answer
        self.cost = cost
        self.cfg = cfg or {"model": "fake-judge", "pages": 4, "max_usd": 1.0}
        self.calls: list[dict] = []

    def stage(self, name):
        assert name == "judge"
        return self.cfg

    def chat(self, stage, prompt, system=None, images=None, **kw):
        self.calls.append({"stage": stage, "prompt": prompt, "images": images or []})
        data = self.answer(prompt)
        if isinstance(data, Exception):
            raise data
        return Reply(text=json.dumps(data, ensure_ascii=False), cost=self.cost, cached=False)


@pytest.fixture
def built(book_pdf):
    doc = extract(book_pdf)
    return doc, build(doc, book_pdf).book


def _block1(prompt: str) -> str:
    """Первые слова блока b1 из запроса — цитата, которая есть в книге."""
    line = next(ln for ln in prompt.splitlines() if ln.startswith("b1 "))
    return " ".join(line.removeprefix("b1 ").replace("⟨начат на прошлой стр.⟩", "").split()[:5])


def test_pages_even_and_deterministic(built):
    doc, book = built
    blocks = judge.page_blocks(book)
    assert set(judge.prose_pages(blocks)) == set(range(1, 11))
    a = judge.pick_pages(blocks, 4)
    assert a == judge.pick_pages(judge.page_blocks(book), 4)  # та же книга — те же страницы
    assert len(a) == 4 and a[0] <= 2 and a[-1] >= 9  # по всей книге, а не подряд
    assert judge.pick_pages(blocks, 20) == list(range(1, 11))
    assert judge.pick_pages(blocks, 0) == []


def test_page_blocks_mark_continuation(built):
    _, book = built
    blocks = judge.page_blocks(book)
    texts = [t for p in blocks for _, t in blocks[p]]
    # абзацы фикстуры идут через страницы: пометки по обе стороны есть
    assert any(t.startswith("⟨начат на прошлой стр.⟩") for t in texts)
    assert any(t.endswith("⟨продолжается на след. стр.⟩") for t in texts)


def test_judge_book_counts_verified_findings(built, book_pdf):
    doc, book = built

    def answer(prompt):
        assert "P1" in prompt and "P6" in prompt and "T7" not in prompt
        return {
            "defects": [
                {"class": "P1", "where": _block1(prompt), "block": "b1", "note": "оборван"},
                {"class": "P2", "where": "zebra quantum lollipop", "note": "выдумка"},
                {"class": "T7", "where": _block1(prompt), "note": "не та семья"},
            ]
        }

    c = FakeClient(answer)
    res = judge.judge_book(doc, book, book_pdf, c)
    assert len(c.calls) == 4 and all(len(x["images"]) == 1 for x in c.calls)
    assert all(x["images"][0].startswith(b"\x89PNG") for x in c.calls)
    assert len(res.judged) == 4 and len(res.broken) == 4
    assert all([f.cls for f in v.findings] == ["P1"] for v in res.verdicts)
    assert all(len(v.dropped) == 2 for v in res.verdicts)  # выдумка и чужой класс
    assert res.line() == "судья видит разрывы абзацев на 4 стр. из 4"
    ck = res.check()
    assert ck.status == checks.WARN and ck.numbers["broken"] == 4
    assert ck.details[0].startswith(f"стр. {res.pages[0]} · P1 — оборван")
    assert abs(res.cost - 0.016) < 1e-9


def test_judge_book_clean_and_errors(built, book_pdf):
    doc, book = built
    answers = iter([{"defects": []}, LLMError("boom"), {"defects": []}, {"defects": []}])
    res = judge.judge_book(doc, book, book_pdf, FakeClient(lambda p: next(answers)))
    assert len(res.judged) == 3 and not res.broken
    assert res.line() == "судья видит разрывы абзацев на 0 стр. из 3"
    ck = res.check()
    assert ck.status == checks.OK and "не судимы 1" in ck.summary


def test_judge_book_budget_and_cap(built, book_pdf):
    doc, book = built
    res = judge.judge_book(
        doc, book, book_pdf, FakeClient(lambda p: BudgetExceeded("потрачено $5 из $5"))
    )
    assert not res.judged and "потрачено" in res.line()
    assert res.line().startswith("судья не смотрел:")
    assert res.check().status == checks.WARN
    # потолок на книгу: после двух страниц по $0.03 при потолке $0.05 — стоп
    c = FakeClient(lambda p: {"defects": []}, cost=0.03, cfg={"pages": 4, "max_usd": 0.05})
    res = judge.judge_book(doc, book, book_pdf, c)
    assert len(c.calls) == 2 and "потолок $0.05" in res.skipped
    assert res.line() == "судья видит разрывы абзацев на 0 стр. из 2"


def test_judge_line_in_header_does_not_change_verdict():
    rep = checks.Report(checks.OK, [checks.Check("формат FB2", checks.OK, "ok")])
    res = judge.Result(pages=[3], verdicts=[judge.PageVerdict(3, [judge.Finding("P1", "x", "y")])])
    rep.add(res.check())
    rep.judge = res.line()
    assert rep.status == checks.OK
    md = rep.markdown()
    assert md.startswith(
        "# Отчёт проверок: ✅ все проверки пройдены · судья видит разрывы абзацев на 1 стр. из 1"
    )
    assert "## Судья: разрывы абзацев" in md and "🔎 **судья**" in md


def test_judge_classes_match_catalog():
    """Описания семьи в конвейере — копия каталога лаборатории."""
    from pdf2fb2_lab.defects import load

    cat = load()
    assert [(i, cat[i].name, cat[i].description) for i, _, _ in judge.CLASSES] == judge.CLASSES


@pytest.mark.slow
def test_convert_without_llm_skips_judge(book_pdf, tmp_path):
    rep = convert(book_pdf, tmp_path / "b.fb2", tmp_path / "work", llm=False)
    c = next(c for c in rep.checks if c.name == "судья")
    assert c.status == checks.OK
    assert rep.judge == "судья не смотрел: без моделей"
    assert " · судья не смотрел: без моделей" in rep.markdown().splitlines()[0]


def test_service_row_shows_judge():
    from pdf2fb2.service.server import JobInfo, _row, judge_short

    rep = checks.Report(checks.OK, [])
    assert judge_short(rep) == ""
    rep.add(
        judge.Result(pages=[1, 2], verdicts=[judge.PageVerdict(1), judge.PageVerdict(2)]).check()
    )
    assert judge_short(rep) == "0/2"
    row = _row(JobInfo("0" * 16, "a.pdf", status="done", report="ok", judge="3/8"), True)
    assert "✅" in row and "судья: разрывы на 3 стр. из 8" in row
    assert "судья" not in _row(JobInfo("0" * 16, "a.pdf", status="done", report="ok"), True)


def test_block_number_as_quote():
    blocks = [("para", "⟨начат на прошлой стр.⟩ � �"), ("para", "Рис. 15.")]
    raw = {"defects": [{"class": "P2", "where": "b1"}, {"class": "P2", "where": "b9"}]}
    raw = judge.block_quotes(raw, blocks)
    assert raw["defects"][0] == {"class": "P2", "where": "� �", "block": "b1"}
    assert raw["defects"][1]["where"] == "b9"  # такого блока нет — остаётся, отбросит verify
    found, dropped = judge.verify(raw, {"P2"}, "\n".join(t for _, t in blocks), "")
    assert [f.block for f in found] == ["b1"] and len(dropped) == 1


def test_pipeline_stage(built, book_pdf, tmp_path):
    from pdf2fb2 import pipeline

    doc, book = built
    job = pipeline.Job(book_pdf, tmp_path / "work")
    seen = []
    c = FakeClient(lambda p: {"defects": []})
    res = pipeline._judge(job, doc, book, book_pdf, c, None, seen.append)
    assert seen == ["судья"] and len(c.calls) == 4  # страниц — из конфига этапа
    assert job.path("judge", "judge.json").exists()
    off = pipeline._judge(job, doc, book, book_pdf, c, 0, seen.append)
    assert off.line() == "судья не смотрел: выключен" and len(c.calls) == 4
    assert off.check().status == checks.OK
