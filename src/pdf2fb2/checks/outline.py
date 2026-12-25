"""Скелет книги: дерево заголовков FB2 со страницей и объёмом каждой секции.

Абзацы свёрнуты — остаётся структура, которую можно проверить глазами («стройная ли») и
сравнить с эталоном (`compare`): так меряются правки поиска заголовков на образцах.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from lxml import etree

FB = "{http://www.gribuser.ru/xml/fictionbook/2.0}"


@dataclass
class Entry:
    level: int  # 1 — верхний уровень
    title: str
    page: int  # страница PDF с единицы (по якорям page-N), 0 — неизвестна
    chars: int  # знаков текста в секции вместе с подсекциями
    children: int  # подсекций с заголовком


def _text(el) -> str:
    return " ".join("".join(el.itertext()).split())


def read(fb2: Path) -> list[Entry]:
    """Заголовки основного тела FB2 по порядку. Секции без заголовка (FB2 заворачивает в них
    текст перед первой подсекцией) в скелет не попадают — их текст считается у родителя."""
    root = etree.parse(str(fb2)).getroot()
    body = root.find(f"{FB}body")
    out: list[Entry] = []
    if body is None:
        return out
    page = 0

    def walk(sec, level: int) -> None:
        nonlocal page
        title = sec.find(f"{FB}title")
        entry = None
        if title is not None:
            t = " / ".join(_text(p) for p in title.findall(f"{FB}p") if _text(p))
            entry = Entry(level, t, page, 0, 0)
            out.append(entry)
        for el in sec.iter():
            m = re.match(r"page-(\d+)$", el.get("id") or "")
            if m:
                page = int(m.group(1))
                if entry is not None and entry.page == 0:
                    entry.page = page
                break
        start = len(out)
        for c in sec:
            if c.tag == f"{FB}section":
                walk(c, level + (1 if title is not None else 0))
        if entry is not None:
            entry.chars = sum(len(_text(p)) for p in sec.iter(f"{FB}p"))
            entry.children = sum(1 for e in out[start:] if e.level == level + 1)
        # страница для следующих секций — последний якорь этой
        for el in sec.iter():
            m = re.match(r"page-(\d+)$", el.get("id") or "")
            if m:
                page = int(m.group(1))

    for s in body.findall(f"{FB}section"):
        walk(s, 1)
    return out


def from_book(book) -> list[Entry]:
    """То же, что `read`, но по модели книги (до записи FB2): страница — по происхождению
    первого абзаца секции (id строки `pNNNN…`), объём — текст абзацев без заголовков."""
    from pdf2fb2.checks.report import section_pieces
    from pdf2fb2.model.book import Section, inline_text

    out: list[Entry] = []

    def walk(sec: Section, level: int) -> None:
        entry = None
        if sec.title:
            t = " / ".join(" ".join(inline_text(p.inlines).split()) for p in sec.title)
            ps = [p for p in section_pieces(sec) if p.sources]
            m = re.match(r"p(\d+)", ps[0].sources[0]) if ps else None
            size = sum(len(p.text.strip()) for p in section_pieces(sec) if p.kind != "title")
            entry = Entry(level, t, int(m.group(1)) + 1 if m else 0, size, 0)
            out.append(entry)
        start = len(out)
        for b in sec.content:
            if isinstance(b, Section):
                walk(b, level + (1 if entry is not None else 0))
        if entry is not None:
            entry.children = sum(1 for e in out[start:] if e.level == level + 1)

    for s in book.sections:
        walk(s, 1)
    return out


def render(entries: list[Entry], max_level: int = 9, limit: int = 0) -> str:
    """Скелет текстом: отступ — уровень, в скобках — страница и объём."""
    lines = []
    for e in entries:
        if e.level > max_level:
            continue
        size = f"{e.chars / 1000:.1f} тыс. зн." if e.chars >= 1000 else f"{e.chars} зн."
        page = f"стр. {e.page}, " if e.page else ""
        lines.append(f"{'  ' * (e.level - 1)}- {e.title[:120] or '…'} ({page}{size})")
    if limit and len(lines) > limit:
        lines = lines[:limit] + [f"- … ещё {len(lines) - limit}"]
    return "\n".join(lines)


# --- сравнение с эталоном ---------------------------------------------------------------


def load_expected(path: Path) -> list[tuple[int, str]]:
    """Эталон: строка — заголовок, уровень — отступ по 2 пробела; `#` — комментарий."""
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        out.append((indent // 2 + 1, raw.strip().lstrip("- ").strip()))
    return out


def _norm(s: str) -> str:
    s = s.lower().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", s))


def same_title(a: str, b: str) -> bool:
    """Заголовок книги `a` — это пункт `b` (эталона, закладки, оглавления): так же, как их
    ищет `headings` — с номером или без, с авторами в оглавлении или без."""
    from pdf2fb2.build.headings import title_variants

    return any(_same1(a, v) for v in [b, *title_variants(b)[1:]])


@functools.lru_cache(maxsize=65536)
def _same1(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    if a == b:
        return True
    # заголовок книги длиннее эталона: «Chapter I» ~ «CHAPTER I. TO DELIVER YOU…»
    ta, tb = a.split(), b.split()
    if len(ta) > len(tb) and ta[: len(tb)] == tb:
        return True
    if (a in b or b in a) and min(len(a), len(b)) >= 0.6 * max(len(a), len(b)):
        return True
    sm = SequenceMatcher(None, a, b)  # дешёвые верхние оценки сначала: сравнений много
    return sm.real_quick_ratio() >= 0.85 and sm.quick_ratio() >= 0.85 and sm.ratio() >= 0.85


@dataclass
class Score:
    expected: int
    found: int
    matched: int
    level_ok: int
    missing: list[str]
    extra: list[str]

    @property
    def recall(self) -> float:
        return self.matched / self.expected if self.expected else 1.0

    @property
    def precision(self) -> float:
        return self.matched / self.found if self.found else 1.0

    @property
    def levels(self) -> float:
        return self.level_ok / self.matched if self.matched else 1.0

    def line(self) -> str:
        return (
            f"полнота {self.recall:.0%} ({self.matched}/{self.expected}),"
            f" точность {self.precision:.0%} ({self.matched}/{self.found}),"
            f" уровни {self.levels:.0%}"
        )


def compare(got: list[Entry], want: list[tuple[int, str]]) -> Score:
    """Сопоставить по порядку (наибольшая общая подпоследовательность по похожести
    заголовков). Уровень верен, если совпадает уровень родителя-сопоставленного: сравниваем
    глубину относительно эталона, а не абсолютные номера."""
    n, m = len(got), len(want)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if same_title(got[i].title, want[j][1]):
                dp[i][j] = dp[i + 1][j + 1] + 1
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
    pairs = []
    i = j = 0
    while i < n and j < m:
        if same_title(got[i].title, want[j][1]) and dp[i][j] == dp[i + 1][j + 1] + 1:
            pairs.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    # уровень: самый частый сдвиг (got − want) считаем нормой — эталон может начинаться
    # с другого уровня, чем книга (обёртка-название и т. п.)
    from collections import Counter

    shift = Counter(got[a].level - want[b][0] for a, b in pairs).most_common(1)
    d = shift[0][0] if shift else 0
    level_ok = sum(1 for a, b in pairs if got[a].level - want[b][0] == d)
    gi = {a for a, _ in pairs}
    wi = {b for _, b in pairs}
    return Score(
        m,
        n,
        len(pairs),
        level_ok,
        [want[b][1] for b in range(m) if b not in wi],
        [got[a].title for a in range(n) if a not in gi],
    )
