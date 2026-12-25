"""Справка в docs/reference/ — живой документ: строки, собранные из кода и каталога, должны
совпадать с источником (этап 24k). Упал тест — поправь документ: ожидаемая строка в сообщении."""

import importlib
import re
import tomllib
from pathlib import Path

from pdf2fb2.checks import report as checks
from pdf2fb2.cli import build_parser
from pdf2fb2.llm.client import DEFAULT_CONFIG
from pdf2fb2_lab.cli import build_parser as lab_parser
from pdf2fb2_lab.defects import CATALOG

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "docs" / "reference"


def defect_rows() -> list[str]:
    """Строки таблицы классов в docs/reference/defects.md из каталога лаборатории."""
    cat = tomllib.loads(CATALOG.read_text(encoding="utf-8"))
    rows = []
    for d in cat["defect"]:
        caught = "; ".join(
            f"{c['by']}: {c['check']}" if c.get("check") else c["by"] for c in d.get("caught", [])
        )
        rows.append(
            f"| {d['id']} | {d['name']} | {d['weight']} | {d['description']} | {caught or '—'} |"
        )
    return rows


def check_lines() -> list[str]:
    """Строки docs/reference/checks.md из checks.EXPLAIN и checks.NOT_CHECKED."""
    out = [f"- **{name}** — {text}" for name, text in checks.EXPLAIN.items()]
    return out + [f"- {x}" for x in checks.NOT_CHECKED] + [checks.JUDGE_NOTE, checks.REVIEW_NOTE]


def stage_rows() -> list[str]:
    """Начала строк таблицы этапов в docs/reference/config.md из пакетного config.toml."""
    cfg = tomllib.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    return [f"| `{name}` | `{st['model']}` |" for name, st in cfg["stages"].items()]


def _missing(doc: str, lines: list[str]) -> list[str]:
    text = (REF / doc).read_text(encoding="utf-8")
    return [x for x in lines if x not in text]


def test_defects_doc_matches_catalog():
    assert _missing("defects.md", defect_rows()) == []


def test_checks_doc_matches_code():
    assert _missing("checks.md", check_lines()) == []


def test_config_doc_lists_stages():
    assert _missing("config.md", stage_rows()) == []


def _commands(parser) -> list[str]:
    return list(next(a for a in parser._actions if a.dest == "command").choices)


def test_cli_doc_lists_commands():
    """Каждая подкоманда обоих CLI — `pdf2fb2` и `pdf2fb2-lab` — описана в cli.md."""
    text = (REF / "cli.md").read_text(encoding="utf-8")
    core, lab = _commands(build_parser()), _commands(lab_parser())
    assert [c for c in core + lab if f"\n## {c}\n" not in text] == []
    assert [c for c in core if f"`pdf2fb2 {c}" not in text] == []
    assert [c for c in lab if f"`pdf2fb2-lab {c}" not in text] == []
    assert not set(core) & set(lab)


def test_checks_doc_thresholds():
    text = (REF / "checks.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `(\w+)\.(\w+)` \| ([^|]+) \|", text, re.M)
    assert rows
    wrong = [
        (m, n, v)
        for m, n, v in rows
        if str(getattr(importlib.import_module(f"pdf2fb2.checks.{m}"), n)) != v.strip()
    ]
    assert wrong == []
