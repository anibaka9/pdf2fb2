"""Этап 17, заголовки (`structure.py`): кандидаты, правки модели, проверка «структура»."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf
from conftest import body_lines

from pdf2fb2.build.headings import find
from pdf2fb2.build.rules import build
from pdf2fb2.checks import report as checks
from pdf2fb2.checks.outline import from_book
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.llm.client import LLMError, Reply
from pdf2fb2.stages import structure


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.prompts: list[str] = []

    def chat(self, stage, prompt, system=None, **kw):
        assert stage == structure.STAGE
        self.prompts.append(prompt)
        data = self.answer(prompt)
        if isinstance(data, Exception):
            raise data
        return Reply(text=json.dumps(data, ensure_ascii=False), cost=0.001, cached=False)


def _pdf(tmp_path: Path) -> Path:
    """Две главы по закладкам. В первой — жирные подразделы «1.1 Basics», «1.2 Details»
    и нумерованный список «1. … 2. …» с отступом; во второй — жирное «Acknowledgements»."""
    doc = pymupdf.open()

    def text(pg, y, lines):
        # после заголовка текст — с заглавной (со строчной — продолжение жирного начала)
        for t in lines:
            t = t[0].upper() + t[1:]
            pg.insert_text((40, y), t, fontsize=10, fontname="tiro")
            y += 14
        return y

    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Chapter One", fontsize=16, fontname="tibo")
    y = text(pg, 90, body_lines(1, 6))
    pg.insert_text((40, y + 10), "1.1 Basics", fontsize=10, fontname="tibo")
    y = text(pg, y + 30, body_lines(2, 6))
    pg.insert_text((60, y + 4), "1. first item of the list goes here", fontsize=10, fontname="tiro")
    pg.insert_text((60, y + 18), "2. second item of the list here", fontsize=10, fontname="tiro")
    text(pg, y + 36, body_lines(3, 6))
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "1.2 Details", fontsize=10, fontname="tibo")
    text(pg, 80, body_lines(4, 10))
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Chapter Two", fontsize=16, fontname="tibo")
    y = text(pg, 90, body_lines(5, 8))
    pg.insert_text((40, y + 10), "Acknowledgements", fontsize=10, fontname="tibo")
    text(pg, y + 30, body_lines(6, 3))
    doc.set_toc([[1, "Chapter One", 1], [1, "Chapter Two", 3]])
    path = tmp_path / "s.pdf"
    doc.save(path)
    return path


def _ids(prompt: str) -> dict[str, str]:
    """id кандидата по его тексту (из запроса — как это видит модель)."""
    out = {}
    for m in re.finditer(r"^(p\d{4}l\d{3}) \| \d+ \| [^|]+ \| (.+?) ⟶", prompt, re.M):
        out[m.group(2).strip()] = m.group(1)
    return out


def _keys(prompt: str) -> dict[str, str]:
    out = {}
    for m in re.finditer(r"^(h\d+) \| \d \| \d+ \| [^|]+ \| \s*(.+)$", prompt, re.M):
        out[m.group(2).strip()] = m.group(1)
    return out


def test_candidates_skip_list_items(tmp_path):
    pdf = _pdf(tmp_path)
    doc = extract(pdf)
    bp = doc.page_lines()
    found = find(doc, bp, doc.stats["body_size"])
    texts = [c.text for c in structure.candidates(doc, bp, found, doc.stats["body_size"])]
    assert "1.1 Basics" in texts and "1.2 Details" in texts and "Acknowledgements" in texts
    assert not any("item" in t for t in texts), texts
    assert not any(t.startswith("Chapter") for t in texts)  # уже заголовки


def test_model_edits_applied_and_checked(tmp_path):
    pdf = _pdf(tmp_path)
    doc = extract(pdf)

    def answer(prompt):
        ids, keys = _ids(prompt), _keys(prompt)
        return {
            "add": [
                {"id": ids["1.1 Basics"], "text": "1.1 Basics", "level": 2},
                # уровень через ступень — код прижимает к предыдущему + 1
                {"id": ids["1.2 Details"], "text": "1.2 Details", "level": 4},
                {"id": ids["Acknowledgements"], "text": "Something else", "level": 2},
                {"id": "p0099l001", "text": "made up", "level": 2},
            ],
            "remove": [{"heading": keys["Chapter Two"], "why": "проверка"}],
            "level": [{"heading": "h99", "level": 2}],
        }

    client = FakeClient(answer)
    res = structure.Result()

    def revise(d, bp, found, size):
        nonlocal res
        res = structure.revise(d, bp, found, size, client, "Test")

    built = build(doc, pdf, revise=revise)
    titles = [(e.level, e.title) for e in from_book(built.book)]
    assert titles == [
        (1, "Chapter One"),
        (2, "1.1 Basics"),
        (3, "1.2 Details"),
        (1, "Chapter Two"),
    ], titles
    assert res.added_count == 2
    assert not res.removed  # закладку модель не снимает
    assert any("не снимается" in x for x in res.rejected)
    assert any("4 → 3" in x for x in res.relevelled)
    rejected = " ".join(res.rejected)
    assert "не совпадает" in rejected and "p0099l001" in rejected and "h99" in rejected
    # «структура» сверяет с источником + добавленными
    report = checks.run(doc, built.book, extra_dropped=built.dropped, structure=built.structure)
    st = next(c for c in report.checks if c.name == "структура")
    assert st.numbers["expected"] == 4 and st.numbers["matched"] == 4, st
    assert st.status == checks.OK, st
    prov = next(c for c in report.checks if c.name == "происхождение")
    assert prov.status == checks.OK, prov
    chk = structure.check(res)
    assert chk.numbers["added"] == 2 and chk.numbers["rejected"] == 4


def test_typographic_heading_can_be_removed(tmp_path):
    """Заголовок, найденный кодом по оформлению (не навигация автора), модель снимает:
    строка становится абзацем, текст на месте."""
    doc = pymupdf.open()
    for k, head in enumerate(["Chapter One", "Chapter Two", "Chapter Three"]):
        pg = doc.new_page(width=420, height=600)
        pg.insert_text((40, 60), head, fontsize=16, fontname="tibo")
        y = 90
        for t in body_lines(k, 12):
            pg.insert_text((40, y), t[0].upper() + t[1:], fontsize=10, fontname="tiro")
            y += 14
    pdf = tmp_path / "t.pdf"
    doc.save(pdf)
    d = extract(pdf)

    def answer(prompt):
        return {"remove": [{"heading": _keys(prompt)["Chapter Two"], "why": "тест"}]}

    res = structure.Result()

    def revise(dd, bp, found, size):
        nonlocal res
        assert found.source == "оформление"
        res = structure.revise(dd, bp, found, size, FakeClient(answer), "Book")

    built = build(d, pdf, revise=revise)
    assert [e.title for e in from_book(built.book)] == ["Chapter One", "Chapter Three"]
    assert len(res.removed) == 1
    report = checks.run(d, built.book, extra_dropped=built.dropped, structure=built.structure)
    assert next(c for c in report.checks if c.name == "происхождение").status == checks.OK


def test_missing_heading_after_model_is_reported(tmp_path):
    """Заголовок, добавленный моделью, которого в книге не оказалось, — замечание
    «структура», как и пропавший пункт источника."""
    pdf = _pdf(tmp_path)
    doc = extract(pdf)

    def answer(prompt):
        ids = _ids(prompt)
        return {"add": [{"id": ids["1.1 Basics"], "text": "1.1 Basics", "level": 2}]}

    def revise(d, bp, found, size):
        structure.revise(d, bp, found, size, FakeClient(answer), "Test")

    built = build(doc, pdf, revise=revise)
    exp = built.structure["expected"]
    assert [t for _, t in exp] == ["Chapter One", "1.1 Basics", "Chapter Two"]


def test_without_model_or_refused(tmp_path):
    pdf = _pdf(tmp_path)
    doc = extract(pdf)
    bp = doc.page_lines()
    found = find(doc, bp, doc.stats["body_size"])
    res = structure.revise(doc, bp, found, doc.stats["body_size"], None)
    assert not res.called and res.candidates >= 3
    chk = structure.check(res)
    assert chk.status == checks.WARN and "без модели" in chk.summary
    refused = FakeClient(lambda p: LLMError("HTTP 400: content filter"))
    found = find(doc, bp, doc.stats["body_size"])
    before = dict(found.by_line)
    res = structure.revise(doc, bp, found, doc.stats["body_size"], refused)
    assert found.by_line == before
    chk = structure.check(res)
    assert chk.status == checks.WARN and "не выполнен" in chk.summary


def test_join_split_heading(tmp_path):
    """Заголовок, разрезанный на два подряд, модель склеивает; «структура» ждёт целый."""
    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Chapter One", fontsize=16, fontname="tibo")
    pg.insert_text((40, 80), "The Sergeant", fontsize=16, fontname="tibo")
    y = 110
    for t in body_lines(1, 10):
        pg.insert_text((40, y), t[0].upper() + t[1:], fontsize=10, fontname="tiro")
        y += 14
    doc.set_toc([[1, "Chapter One", 1], [1, "The Sergeant", 1]])
    pdf = tmp_path / "j.pdf"
    doc.save(pdf)
    d = extract(pdf)

    def answer(prompt):
        keys = _keys(prompt)
        return {"join": [{"heading": keys["Chapter One"]}, {"heading": keys["The Sergeant"]}]}

    res = structure.Result()

    def revise(dd, bp, found, size):
        nonlocal res
        res = structure.revise(dd, bp, found, size, FakeClient(answer), "Book")

    built = build(d, pdf, revise=revise)
    assert [e.title for e in from_book(built.book)] == ["Chapter One The Sergeant"]
    assert len(res.joined) == 1 and len(res.rejected) == 1, res
    assert [t for _, t in built.structure["expected"]] == ["Chapter One The Sergeant"]
    report = checks.run(d, built.book, extra_dropped=built.dropped, structure=built.structure)
    st = next(c for c in report.checks if c.name == "структура")
    assert st.numbers["matched"] == 1 == st.numbers["expected"], st
