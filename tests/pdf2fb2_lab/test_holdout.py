"""Отложенный набор (`holdout.py`): срезы без чтения, выборка, сводка только из цифр."""

from __future__ import annotations

import json
import random
import shutil

import pymupdf
import pytest

from pdf2fb2_lab import holdout as ho
from pdf2fb2_lab.cli import main


def test_producer_class():
    pc = ho.producer_class
    assert pc({"producer": "pdfTeX-1.40.25", "creator": "LaTeX with hyperref"}) == "tex"
    assert pc({"producer": "GPL Ghostscript 9.22", "creator": "dvips(k) 5.991"}) == "tex"
    assert pc({"producer": "GNU Ghostscript 7.05", "creator": "Windows NT 4.0"}) == "ghostscript"
    assert pc({"producer": "Acrobat Distiller 5.0", "creator": "Microsoft Word"}) == "word"
    assert pc({"producer": "Acrobat Distiller 5.0.5 for Macintosh"}) == "distiller"
    assert pc({"producer": "Adobe PDF Library 11.0", "creator": "Adobe InDesign CC"}) == "publisher"
    assert pc({"producer": "Prince 16.2 (www.princexml.com)"}) == "publisher"
    assert pc({"producer": "Google Books PDF Converter"}) == "scan-google"
    assert (
        pc({"producer": "Internet Archive PDF 1.4.25", "creator": "Internet Archive"}) == "scan-ia"
    )
    assert pc({"producer": "ABBYY FineReader 15"}) == "scan-abbyy"
    assert pc({}) == "unknown"
    assert pc({"producer": "Something 1.0"}) == "other"


def test_profile_counts_only(book_pdf):
    p = ho.profile(book_pdf)
    assert p["pages"] == 10 and p["scan"] == "no" and p["lang"] == "en" and p["columns"] == 1
    # только счётчики и метаданные: ни одного куска текста страницы
    assert set(p) == {
        "pages",
        "producer",
        "creator",
        "producer_class",
        "scan",
        "lang",
        "columns",
        "outline",
        "toc_entries",
    }


def test_stratified_balances_slices_and_is_repeatable():
    cands = [{"id": i, "s": "a"} for i in range(10)] + [{"id": 100 + i, "s": "b"} for i in range(2)]
    pick = ho.stratified(cands, lambda c: c["s"], 4, random.Random(7))
    assert sum(c["s"] == "b" for c in pick) == 2  # малый срез не тонет в большом
    again = ho.stratified(cands, lambda c: c["s"], 4, random.Random(7))
    assert [c["id"] for c in pick] == [c["id"] for c in again]
    assert len(ho.stratified(cands, lambda c: c["s"], 50, random.Random(1))) == 12


def test_judge_pages_repeatable(book_pdf):
    a = ho.judge_pages(book_pdf, 3, 42)
    assert a == ho.judge_pages(book_pdf, 3, 42) and len(a) == 3
    assert all(1 <= p <= 10 for p in a)


def _raw() -> dict:
    def book(name, status, checks, gold=None, pages=100):
        row = {"name": name, "status": status, "checks": checks, "pages": pages, "cost": 0.01}
        if gold:
            row["gold"] = {"scored": True, **gold}
        return row

    ok = {"форма абзацев": "ok", "сноски": "ok", "структура": "ok", "покрытие слов": "ok"}
    manifest = [
        {"name": "a", "source": "gutenberg", "slices": {"producer_class": "tex", "lang": "en"}},
        {"name": "b", "source": "arxiv", "slices": {"producer_class": "tex", "lang": "en"}},
        {"name": "c", "source": "ia", "slices": {"producer_class": "scan-ia", "lang": "ru"}},
    ]
    gold_bad = {
        "slice": "gutenberg-tex",
        "para_f1": 0.6,
        "para_broken": 50,
        "para_glued": 3,
        "missing": 0.001,
        "extra": 0.0,
        "notes_f1": 0.9,
        "head_recall": 0.9,
    }
    gold_good = {
        "slice": "arxiv-1col",
        "para_f1": 0.95,
        "para_broken": 2,
        "para_glued": 1,
        "missing": 0.001,
        "extra": 0.2,
        "notes_f1": None,
        "head_recall": 0.9,
    }
    judge_find = {"cls": "P1", "where": "цитата, которую сводка не покажет", "note": "x"}
    return {
        "time": "2026-12-24T20:00:00",
        "revision": "abc1234",
        "llm": True,
        "seed": 1,
        "manifest": manifest,
        "bench": {
            "books": [
                book("a", "ok", ok, gold_bad),
                book("b", "ok", ok, gold_good),
                book("c", "warn", {**ok, "сверка с картинкой": "warn"}),
                {"name": "d", "status": "error", "error": "ValueError: «цитата» из книги"},
            ]
        },
        "judge": {
            "c": {
                "pages": [1, 2, 3],
                "verdicts": [
                    {"page": 1, "findings": [judge_find]},
                    {"page": 2, "findings": [judge_find, {"cls": "T3", "where": "q"}]},
                    {"page": 3, "findings": []},
                ],
            }
        },
        "judge_cost": 0.01,
    }


def test_summary_numbers_and_no_text():
    s = ho.summarize(_raw())
    h = s["headline"]
    assert h["status"] == {"ok": 2, "warn": 1, "fail": 0, "error": 1}
    assert s["errors"] == {"ValueError": 1}
    assert h["green"] == 2 and h["green_bad"] == 1  # «a»: ✅, а эталон — абзацы разорваны
    assert h["gold_bad"] == 1 and h["with_gold"] == 2
    assert h["judge_serious"] == 1  # «c»: P1 на двух страницах
    fam = s["by_family"]["P1/P2/P6 абзацы разорваны"]
    assert fam["gold_books"] == 1 and fam["judge_trusted_per100"] == round(200 / 3, 1)
    assert s["by_family"]["T3/T6 символы"]["judge_opinion_per100"] == round(100 / 3, 1)
    assert s["by_family"]["T3/T6 символы"]["judge_trusted_per100"] is None
    assert s["by_family"]["D1/D2 скан и OCR"]["report_books"] == 1  # сверка с картинкой ⚠️
    assert s["by_slice"]["source"]["gutenberg"]["green_bad"] == 1
    text = ho.render(s) + json.dumps(s, ensure_ascii=False)
    assert "цитата" not in text and '"a"' not in text  # ни цитат, ни имён книг


def test_compare_reports_changes():
    old = ho.summarize(_raw())
    raw = _raw()
    raw["bench"]["books"][0]["gold"]["para_f1"] = 0.95
    new = ho.summarize(raw)
    out = ho.compare(old, new)
    assert "отчёт ✅, а беда есть: 1 → 0" in out
    assert ho.compare(new, new).endswith("без изменений")


@pytest.mark.slow
def test_cli_holdout_no_llm(tmp_path, book_pdf):
    root = tmp_path / "set"
    root.mkdir()
    shutil.copy(book_pdf, root / "x.pdf")
    with pymupdf.open(root / "x.pdf") as d:
        assert d.page_count == 10
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "seed": 5,
                "books": [{"name": "x", "file": "x.pdf", "source": "synthetic", "slices": {}}],
            }
        ),
        encoding="utf-8",
    )
    runs = tmp_path / "runs"
    rc = main(
        ["holdout", str(root), "--no-llm", "--work", str(tmp_path / "w"), "--runs", str(runs)]
    )
    assert rc == 0
    assert len(list(runs.glob("*.raw.json"))) == 1
    (sp,) = runs.glob("*.summary.json")
    s = json.loads(sp.read_text(encoding="utf-8"))
    assert s["headline"]["books"] == 1 and not s["llm"]
    assert (runs / sp.name.replace(".json", ".md")).is_file()


def test_pool_set_and_seen(tmp_path, monkeypatch):
    """`--set`: папка и зерно набора; источники прежних наборов отсеиваются, а у holdout6
    (собран до этого фильтра) — нет."""
    from pdf2fb2_lab import holdout_pool as hp

    for name in ("SET", "SEED", "ROOT", "DL", "POOL"):  # use_set меняет их — вернуть после
        monkeypatch.setattr(hp, name, getattr(hp, name))
    monkeypatch.setenv("HOME", str(tmp_path))
    old = tmp_path / "books" / "holdout6"
    old.mkdir(parents=True)
    books = [{"origin": {"gid": 2745, "aid": "1407.2662v3", "index": "Индекс:X.pdf"}}]
    moved = [{"origin": {"url": "https://example.org/a.pdf"}}]
    (old / "manifest.json").write_text(json.dumps({"books": books, "moved": moved}))
    hp.use_set("holdout7")
    assert hp.ROOT == tmp_path / "books" / "holdout7" and hp.SEED == hp.SEEDS["holdout7"]
    assert hp.seen() == {
        "gid:2745",
        "aid:1407.2662",
        "index:Индекс:X.pdf",
        "url:https://example.org/a.pdf",
    }
    hp.use_set("holdout6")
    assert hp.seen() == set()
