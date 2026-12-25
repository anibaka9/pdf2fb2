"""Относительные ссылки Markdown во всём репозитории ведут на существующие файлы и якоря.

Внешние ссылки (`http…`, `mailto:`) не проверяются. Якорь — как его строит GitHub из
заголовка: нижний регистр, без знаков препинания, пробелы — дефисы, повтор — `-1`, `-2`…
Ссылки и заголовки внутри блоков кода (```) и `кода в строке` не считаются."""

import re
from functools import cache
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", ".venv", "node_modules", "worktrees", "__pycache__", ".pytest_cache"}

_FENCE = re.compile(r"^\s*(```|~~~)")
_CODE = re.compile(r"`[^`\n]*`")
_LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$")
_ANCHOR = re.compile(r"<a\s+(?:name|id)=\"([^\"]+)\"")


def md_files() -> list[Path]:
    return sorted(p for p in ROOT.rglob("*.md") if not SKIP & set(p.relative_to(ROOT).parts))


def _prose(text: str) -> list[str]:
    """Строки вне блоков кода."""
    out, fence = [], False
    for line in text.splitlines():
        if _FENCE.match(line):
            fence = not fence
            continue
        if not fence:
            out.append(line)
    return out


def slug(heading: str) -> str:
    """Якорь заголовка по правилам GitHub."""
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # ссылка в заголовке — её текст
    s = re.sub(r"<[^>]+>", "", s).replace("`", "").strip().lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


@cache
def anchors(path: Path) -> frozenset[str]:
    seen: dict[str, int] = {}
    out = set()
    for line in _prose(path.read_text(encoding="utf-8")):
        out.update(_ANCHOR.findall(line))
        m = _HEADING.match(line)
        if not m:
            continue
        base = slug(m.group(1))
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.add(base if n == 0 else f"{base}-{n}")
    return frozenset(out)


def broken(path: Path, root: Path = ROOT) -> list[str]:
    bad = []
    for line in _prose(path.read_text(encoding="utf-8")):
        for target in _LINK.findall(_CODE.sub("", line)):
            if re.match(r"[a-z][a-z0-9+.-]*:", target, re.I) or target == "…":  # http:, заглушка
                continue
            file, _, frag = target.partition("#")
            dest = (path.parent / unquote(file)).resolve() if file else path
            where = f"{path.relative_to(root)}: {target}"
            if not dest.exists():
                bad.append(f"{where} — нет файла")
            elif frag and dest.suffix == ".md" and unquote(frag) not in anchors(dest):
                bad.append(f"{where} — нет якоря")
    return bad


def test_slug():
    assert (
        slug("5.2 Компоненты конвейера (C4, уровень 3)") == "52-компоненты-конвейера-c4-уровень-3"
    )
    assert slug("`pdf2fb2-lab`: команды") == "pdf2fb2-lab-команды"


def test_broken_found(tmp_path):
    (tmp_path / "b.md").write_text("# Раз, два\n## Раз, два\n", encoding="utf-8")
    a = tmp_path / "a.md"
    a.write_text(
        "[ок](b.md#раз-два) [ок](b.md#раз-два-1) [ок](#x) [нет](c.md) [нет](b.md#три)\n"
        "`[в коде](c.md)` [внешняя](https://example.org/x)\n```\n[в блоке](c.md)\n```\n# x\n",
        encoding="utf-8",
    )
    assert broken(a, tmp_path) == ["a.md: c.md — нет файла", "a.md: b.md#три — нет якоря"]


def test_relative_links_resolve():
    files = md_files()
    assert ROOT / "docs" / "README.md" in files
    assert [b for p in files for b in broken(p)] == []
