"""Модули не берут друг у друга приватные `_имена` (решение 0058): что нужно другому
модулю, объявляется публичным в своём. ruff `PLC2701` такого не ловит — импорты внутри
одного пакета он пропускает, а обращения `модуль._имя` не видит вовсе. Смотрит оба пакета
workspace: лаборатория тоже не берёт приватное у `pdf2fb2` (этап 24i)."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRCS = [ROOT / "packages" / "pdf2fb2" / "src", ROOT / "packages" / "pdf2fb2-lab" / "src"]


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _dotted(path: Path, src: Path) -> str:
    """`src/pdf2fb2/checks/report.py` → `pdf2fb2.checks.report` (у `__init__` — пакет)."""
    parts = path.relative_to(src).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def foreign_private_names() -> list[str]:
    files = {p: src for src in SRCS for p in sorted(src.rglob("*.py"))}
    modules = {_dotted(p, src) for p, src in files.items()}
    out = []
    for path, src in files.items():
        me = _dotted(path, src)
        where = path.relative_to(src)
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
    pkg = tmp_path / "core" / "pdf2fb2"
    (pkg / "a").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "a" / "__init__.py").write_text("")
    (pkg / "a" / "m.py").write_text("def _x(): ...\n")
    (pkg / "b.py").write_text(
        "from pdf2fb2.a.m import _x\nfrom pdf2fb2.a import m as mm\nmm._x()\n"
    )
    lab = tmp_path / "lab" / "pdf2fb2_lab"
    lab.mkdir(parents=True)
    (lab / "__init__.py").write_text("")
    (lab / "c.py").write_text("from pdf2fb2.a.m import _x\n")
    monkeypatch.setattr(__import__(__name__), "SRCS", [tmp_path / "core", tmp_path / "lab"])
    assert foreign_private_names() == [
        "pdf2fb2/b.py:1: from pdf2fb2.a.m import _x",
        "pdf2fb2/b.py:3: pdf2fb2.a.m._x",
        "pdf2fb2_lab/c.py:1: from pdf2fb2.a.m import _x",
    ]
