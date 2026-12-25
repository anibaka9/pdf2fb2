"""Модули пакета не берут друг у друга приватные `_имена` (решение 0058): что нужно другому
модулю, объявляется публичным в своём. ruff `PLC2701` такого не ловит — импорты внутри
одного пакета он пропускает, а обращения `модуль._имя` не видит вовсе."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "pdf2fb2"


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def foreign_private_names() -> list[str]:
    files = sorted(SRC.rglob("*.py"))
    modules = {p.stem for p in files}
    out = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases: dict[str, str] = {}  # имя в модуле → модуль пакета
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module != "__future__":
                mod = (node.module or "").rsplit(".", 1)[-1]
                for a in node.names:
                    if a.name in modules:  # from pdf2fb2 import checks
                        aliases[a.asname or a.name] = a.name
                    elif mod in modules and mod != path.stem and _private(a.name):
                        out.append(f"{path.name}:{node.lineno}: from {mod} import {a.name}")
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("pdf2fb2."):
                        aliases[a.asname or a.name] = a.name.rsplit(".", 1)[-1]
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in aliases
                and aliases[node.value.id] != path.stem
                and _private(node.attr)
            ):
                out.append(f"{path.name}:{node.lineno}: {aliases[node.value.id]}.{node.attr}")
    return out


def test_no_foreign_private_names():
    assert foreign_private_names() == []
