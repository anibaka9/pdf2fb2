"""Конвейер и сервис не импортируют лабораторию (решение 0060): ни один модуль вне `lab/` не
берёт `pdf2fb2.lab` — ни в начале модуля, ни внутри функции. Исключение — `cli.py`: команды
лаборатории (`bench`, `judge`, `review-notes`…) пока живут в общем CLI, до отдельного пакета
лаборатории (этап 24i). Потом страж заменит контракт import-linter (24h)."""

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "src" / "pdf2fb2"
ALLOWED = {"cli.py"}


def _lab_imports(tree: ast.AST) -> list[tuple[int, str]]:
    out = []
    for node in ast.walk(tree):  # walk видит и импорты внутри функций
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        else:
            continue
        hits = [n for n in names if n == "pdf2fb2.lab" or n.startswith("pdf2fb2.lab.")]
        if hits:  # самое точное имя: `from pdf2fb2.lab import notes` → pdf2fb2.lab.notes
            out.append((node.lineno, max(hits, key=len)))
    return sorted(out)


def lab_imports_outside_lab(pkg: Path = PKG) -> list[str]:
    out = []
    for path in sorted(pkg.rglob("*.py")):
        rel = path.relative_to(pkg)
        if rel.parts[0] == "lab" or rel.as_posix() in ALLOWED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        out += [f"{rel}:{n}: {name}" for n, name in _lab_imports(tree)]
    return out


def test_no_lab_imports_outside_lab():
    assert lab_imports_outside_lab() == []


def test_guard_sees_imports_inside_functions(tmp_path):
    pkg = tmp_path / "pdf2fb2"
    (pkg / "service").mkdir(parents=True)
    (pkg / "lab").mkdir()
    (pkg / "service" / "a.py").write_text(
        "def f():\n    from pdf2fb2.lab import notes\n\n\nimport pdf2fb2.lab.judge\n", "utf-8"
    )
    (pkg / "service" / "b.py").write_text("from pdf2fb2 import lab\n", "utf-8")
    (pkg / "lab" / "c.py").write_text("from pdf2fb2.lab import judge\n", "utf-8")
    (pkg / "cli.py").write_text("def g():\n    from pdf2fb2.lab import bench\n", "utf-8")
    assert lab_imports_outside_lab(pkg) == [
        "service/a.py:2: pdf2fb2.lab.notes",
        "service/a.py:5: pdf2fb2.lab.judge",
        "service/b.py:1: pdf2fb2.lab",
    ]
