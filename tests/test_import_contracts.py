"""Контракты import-linter (решение 0061) покрывают весь пакет: каждый модуль верхнего уровня
`pdf2fb2` стоит в слое, и каждый, кроме самой лаборатории, — среди тех, кому запрещён `lab`.
Сам контракт проверяет `lint-imports` (хук pre-commit, значит и `./check`); этот тест ловит
другое — новый модуль, который забыли вписать в `[tool.importlinter]`: модуль вне списка
линтер не проверяет вовсе. Страж `test_lab_imports.py` (решение 0060) заменён контрактом
`no-lab`: тот тоже видит импорты внутри функций."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "src" / "pdf2fb2"
OUTSIDE_LAYERS = {"pdf2fb2.lab"}  # лаборатория — вне слоёв, до отдельного пакета (24i)


def _top_modules() -> set[str]:
    names = {p.stem for p in PKG.glob("*.py") if p.stem != "__init__"}
    names |= {p.parent.name for p in PKG.glob("*/__init__.py")}
    return {f"pdf2fb2.{n}" for n in names}


def _contracts() -> dict[str, dict]:
    conf = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return {c["id"]: c for c in conf["tool"]["importlinter"]["contracts"]}


def test_every_module_is_in_a_layer():
    layers = {m.strip() for row in _contracts()["layers"]["layers"] for m in row.split("|")}
    assert layers == _top_modules() - OUTSIDE_LAYERS


def test_everything_but_lab_is_forbidden_lab():
    no_lab = _contracts()["no-lab"]
    assert no_lab["forbidden_modules"] == ["pdf2fb2.lab"]
    assert set(no_lab["source_modules"]) == _top_modules() - {"pdf2fb2.lab"}
