"""Модули пакета не берут друг у друга приватные `_имена` (решение 0058): что нужно другому
модулю, объявляется публичным в своём. ruff `PLC2701` такого не ловит — импорты внутри
одного пакета он пропускает, а обращения `модуль._имя` не видит вовсе."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _dotted(path: Path) -> str:
    """`src/pdf2fb2/checks/report.py` → `pdf2fb2.checks.report` (у `__init__` — пакет)."""
    parts = path.relative_to(SRC).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def foreign_private_names() -> list[str]:
    files = sorted((SRC / "pdf2fb2").rglob("*.py"))
    modules = {_dotted(p) for p in files}
    out = []
    for path in files:
        me = _dotted(path)
        where = path.relative_to(SRC / "pdf2fb2")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases: dict[str, str] = {}  # имя в модуле → модуль пакета
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module != "__future__":
                for a in node.names:
                    sub = f"{node.module}.{a.name}"
                    if sub in modules:  # from pdf2fb2.checks import report
                        aliases[a.asname or a.name] = sub
                    elif node.module in modules and node.module != me and _private(a.name):
                        out.append(f"{where}:{node.lineno}: from {node.module} import {a.name}")
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name in modules and a.asname:  # import pdf2fb2.x as y
                        aliases[a.asname] = a.name
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in aliases
                and aliases[node.value.id] != me
                and _private(node.attr)
            ):
                out.append(f"{where}:{node.lineno}: {aliases[node.value.id]}.{node.attr}")
    return out


def test_no_foreign_private_names():
    assert foreign_private_names() == []


def test_guard_sees_subpackages(tmp_path, monkeypatch):
    """Страж видит модули подпакетов: чужое `_имя` через `from pdf2fb2.x.y import` ловится."""
    pkg = tmp_path / "pdf2fb2"
    (pkg / "a").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "a" / "__init__.py").write_text("")
    (pkg / "a" / "m.py").write_text("def _x(): ...\n")
    (pkg / "b.py").write_text(
        "from pdf2fb2.a.m import _x\nfrom pdf2fb2.a import m as mm\nmm._x()\n"
    )
    monkeypatch.setattr(__import__(__name__), "SRC", tmp_path)
    assert foreign_private_names() == [
        "b.py:1: from pdf2fb2.a.m import _x",
        "b.py:3: pdf2fb2.a.m._x",
    ]
