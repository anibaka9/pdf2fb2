"""Контракты import-linter (решения 0061, 0062) покрывают весь пакет `pdf2fb2`: каждый модуль
верхнего уровня стоит в слое, а весь пакет целиком не импортирует лабораторию `pdf2fb2_lab`.
Сам контракт проверяет `lint-imports` (хук pre-commit, значит и `./check`); этот тест ловит
другое — новый модуль, который забыли вписать в `[tool.importlinter]`: модуль вне списка
слоёв линтер не проверяет вовсе. Лаборатория — отдельный пакет workspace (этап 24i), вне слоёв:
она над всем `pdf2fb2`."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages" / "pdf2fb2" / "src" / "pdf2fb2"


def _top_modules() -> set[str]:
    names = {p.stem for p in PKG.glob("*.py") if p.stem != "__init__"}
    names |= {p.parent.name for p in PKG.glob("*/__init__.py")}
    return {f"pdf2fb2.{n}" for n in names}


def _conf() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "importlinter"
    ]


def _contracts() -> dict[str, dict]:
    return {c["id"]: c for c in _conf()["contracts"]}


def test_both_packages_are_linted():
    assert _conf()["root_packages"] == ["pdf2fb2", "pdf2fb2_lab"]


def test_every_module_is_in_a_layer():
    layers = {m.strip() for row in _contracts()["layers"]["layers"] for m in row.split("|")}
    assert layers == _top_modules()


def test_pdf2fb2_never_imports_lab():
    no_lab = _contracts()["no-lab"]
    assert no_lab["source_modules"] == ["pdf2fb2"]
    assert no_lab["forbidden_modules"] == ["pdf2fb2_lab"]
    assert "ignored_imports" not in no_lab
