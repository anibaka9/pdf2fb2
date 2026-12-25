"""Регрессионный набор `pdf2fb2-lab bench` на синтетическом PDF, без моделей."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pdf2fb2_lab import bench
from pdf2fb2_lab.cli import main


def _samples(tmp_path: Path, book_pdf: Path) -> Path:
    samples = tmp_path / "samples"
    (samples / "user").mkdir(parents=True)
    (samples / "outlines").mkdir()
    shutil.copy(book_pdf, samples / "user" / "synthetic-book.pdf")
    # имя эталона короче имени PDF — как у Брайанта
    (samples / "outlines" / "synthetic.txt").write_text(
        "# эталон\nChapter 2\nNo Such Heading\n", encoding="utf-8"
    )
    return samples


@pytest.mark.slow
def test_run_collects_numbers_and_outline(tmp_path, book_pdf):
    samples = _samples(tmp_path, book_pdf)
    (samples / "blocks").mkdir()
    (samples / "blocks" / "synthetic-book.txt").write_text(
        "## эпиграф → <epigraph>\nстр. 1: «No such epigraph line here»\n"
        "## листинг → обычный текст\nстр. 2: «Nothing to see here either»\n",
        encoding="utf-8",
    )
    pdfs = bench.find_pdfs([samples])
    assert [p.name for p in pdfs] == ["synthetic-book.pdf"]
    res = bench.run(pdfs, tmp_path / "work", llm=False, samples=samples, log=lambda _: None)
    (row,) = res["books"]
    assert row["status"] in ("ok", "warn")
    assert row["checks"]["происхождение"] == "ok"
    assert row["coverage"] > 0.99
    assert row["headings"] >= 1
    assert row["cost"] == 0
    assert row["outline_ref"] == "synthetic.txt"
    assert row["outline_expected"] == 2
    assert row["outline_matched"] == 1
    assert row["outline_missing"] == ["No Such Heading"]
    blocks = row["blocks"]
    assert blocks["reference"] == "synthetic-book.txt" and blocks["scored"]
    assert blocks["examples"] == 1 and blocks["found"] == 0 and blocks["plain"] == 1
    assert "synthetic-book" in bench.table(res)


def test_diff_marks_better_and_worse():
    old = {
        "time": "t0",
        "revision": "a",
        "books": [
            {
                "name": "x",
                "status": "warn",
                "checks": {"покрытие слов": "warn", "сноски": "ok"},
                "coverage": 0.98,
                "extra": 0.001,
                "headings": 10,
                "seconds": 10,
                "cost": 0.01,
            },
            {"name": "gone", "status": "ok"},
        ],
    }
    new = {
        "time": "t1",
        "revision": "b",
        "books": [
            {
                "name": "x",
                "status": "warn",
                "checks": {"покрытие слов": "ok", "сноски": "warn"},
                "coverage": 0.995,
                "extra": 0.002,
                "headings": 12,
                "seconds": 11,
                "cost": 0.0,
            },
            {"name": "fresh", "status": "ok"},
        ],
    }
    d = bench.diff(old, new)
    assert "↑ покрытие слов: ⚠️ → ✅" in d
    assert "↓ сноски: ✅ → ⚠️" in d
    assert "↑ покрытие: 98.000% → 99.500%" in d
    assert "↓ лишний текст" in d
    assert "· заголовков: 10 → 12" in d
    assert "время" not in d  # шум
    assert "· траты, $: 0.0100 → 0.0000" in d  # кэш, не улучшение
    assert "fresh: новая книга" in d and "gone: нет в этом прогоне" in d
    assert "лучше 2, хуже 2" in d


def test_previous_same_mode(tmp_path):
    runs = tmp_path / "runs"
    a = bench.save({"time": "2026-12-01T10:00:00", "revision": "a", "llm": True, "books": []}, runs)
    bench.save({"time": "2026-12-02T10:00:00", "revision": "b", "llm": False, "books": []}, runs)
    c = bench.save({"time": "2026-12-03T10:00:00", "revision": "c", "llm": True, "books": []}, runs)
    assert bench.previous(runs, llm=True) == c
    assert bench.previous(runs, llm=True, exclude=c) == a
    assert bench.previous(runs, llm=False).name.endswith("-nollm.json")


@pytest.mark.slow
def test_cli_bench_twice_compares(tmp_path, book_pdf, capsys):
    samples = _samples(tmp_path, book_pdf)
    args = ["bench", "--no-llm", "--samples", str(samples), "--work", str(tmp_path / "w")]
    args += ["--runs", str(tmp_path / "runs")]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "прошлого прогона нет" in out and "| synthetic-book" in out
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "Сравнение с" in out
    saved = sorted((tmp_path / "runs").glob("*.json"))
    assert len(saved) >= 1
    assert json.loads(saved[-1].read_text())["books"][0]["name"] == "synthetic-book"


def test_previous_prefers_main_revision(tmp_path):
    """Параллельные сессии пишут в одну папку: сравнивать с последним прогоном на ревизии
    из main, а не с чужой веткой; без таких — с последним."""
    runs = tmp_path / "runs"
    m = bench.save(
        {"time": "2026-12-01T10:00:00", "revision": "m1", "llm": True, "books": []}, runs
    )
    bench.save({"time": "2026-12-02T10:00:00", "revision": "b1", "llm": True, "books": []}, runs)
    x = bench.save(
        {"time": "2026-12-03T10:00:00", "revision": "m1-dirty", "llm": True, "books": []}, runs
    )
    assert bench.previous(runs, llm=True, is_main=lambda r: r == "m1") == m
    assert bench.previous(runs, llm=True, is_main=lambda r: False) == x
    assert not bench.on_main("m1-dirty") and not bench.on_main("norev")
