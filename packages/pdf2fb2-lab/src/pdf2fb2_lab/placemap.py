"""Карта мест для инструментов оценки (`docs/reports/`:
visual-judge, judge-calibration, placemap-check от 2026-12-24): какие элементы
FB2 показывают страницу PDF N и какая часть элемента — с соседней страницы; и проверка
самого показа.

Раньше место книги резалось по якорям `page-N` («от якоря до следующего плюс блок перед
ним»): якорь стоит на первом элементе, *начатом* на странице, поэтому место могло начаться
целым абзацем прошлой страницы и не всегда кончалось там, где страница (замер —
`docs/reports/2026-12-24-placemap-check.md`).

**Карта.** Слова книги (основные тела, по элементам) выравниваются с текстом PDF
(`refeval.align`: уникальные 4-граммы как опоры, промежутки — `SequenceMatcher`). Слово,
совпавшее со словом страницы N, — со страницы N; несовпавшее берёт страницу соседа внутри
своего элемента. Элемент принадлежит странице N, если на ней не меньше двух его совпавших
слов (или все, когда элемент короче трёх). Место страницы N — непрерывный ряд элементов от
первого до последнего, принадлежащих N, плюс соседние элементы без совпавших слов (рисунок,
вставленный мутацией текст), стоящие между ними и элементами соседних страниц. Внутри
элемента, начатого на N−1 или продолженного на N+1, отмечено, с какого знака начинается
страница N и с какого — N+1: это показывают приглушённо, с меткой.

Карта строится по тексту, а не по `source_map` (`pdfview`): у FB2 лаборатории (мутанты,
копии `bench`) карты нет, мутации меняют элементы, а для отметки части абзаца нужна
граница внутри элемента — её `source_map` (прямоугольники строк) не даёт.

**Проверка показа** (`check_place`) — по тому, что *показано* (текст из браузера), а не по
карте: независимо от того, как место выбиралось. Смещение места даёт целые абзацы не на
своём месте, беда конвертера — выпавшие слова или чужой текст, которого нет на соседних
страницах. Поэтому:
- *чужой блок*: блок места (без приглушённых частей), у которого меньше 30% биграмм есть
  на странице N и не меньше 50% — на соседних;
- *ушедшие строки*: строки страницы N (от 4 слов), у которых меньше 30% биграмм есть в месте,
  но не меньше 60% — в соседних с местом блоках книги (по 3 с каждой стороны): текст в
  книге есть, но показан не здесь.
Пара не проходит, если есть чужой блок от 8 слов или ушедших строк ≥ 3.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

FB = "{http://www.gribuser.ru/xml/fictionbook/2.0}"
_BLOCKS = {"p", "subtitle", "v", "text-author", "table", "image"}
_LINE_HYPH = re.compile(r"(\w)[-\u00ad¬\u2010]\s*\n\s*(?=\w)")

# пороги проверки показа (подобраны на 194 парах замера судьи,
# docs/reports/2026-12-24-placemap-check.md)
FOREIGN_HERE = 0.3
FOREIGN_NEAR = 0.5
FOREIGN_MIN_WORDS = 8
MISSING_IN_PLACE = 0.3
MISSING_IN_BOOK = 0.6
MISSING_MIN_LINES = 3
EDGE_WORDS = 2  # несовпавших слов в начале (конце) соседнего блока, чтобы показать его
NEAR_UNITS = 3  # блоков книги по обе стороны места, где ищутся ушедшие строки
LINE_MIN_WORDS = 4


def _tag(el) -> str:
    return el.tag[len(FB) :] if isinstance(el.tag, str) and el.tag.startswith(FB) else ""


def toks(s: str) -> list[str]:
    from pdf2fb2_lab.refeval import toks as t

    return t(s)


def page_lines(text: str) -> list[list[str]]:
    """Текст страницы PDF → строки словами; перенос в конце строки склеивается."""
    text = _LINE_HYPH.sub(r"\1", text)
    return [t for ln in text.splitlines() if (t := toks(ln))]


@dataclass
class Unit:
    """Элемент FB2, который просмотр показывает блоком (номер = `data-s` в HTML)."""

    el: object
    notes: bool  # в теле сносок
    title: bool  # заголовок целиком (первый <p> заголовка — его представитель)
    tokens: list[str] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)  # начало слова в тексте элемента
    length: int = 0
    pages: list[int | None] = field(default_factory=list)  # страница слова (с единицы)
    matched: Counter = field(default_factory=Counter)  # совпавших слов по страницам


def units(tree: etree._ElementTree) -> list[Unit]:
    """Блоки книги в порядке документа — тот же порядок, в котором `reader.render` раздаёт
    `data-s` по карте из `reader_map`."""
    out: list[Unit] = []
    for el in tree.getroot().iter(f"{FB}*"):
        t = _tag(el)
        body = next((a for a in el.iterancestors(f"{FB}body")), None)
        if body is None:
            continue
        parent = _tag(el.getparent())
        if t == "p" and parent == "title":
            if any(_tag(x) == "p" for x in el.itersiblings(preceding=True)):
                continue  # заголовок — один блок: представитель — первый <p>
            unit = Unit(el, body.get("name") == "notes", True)
            text = " ".join("".join(p.itertext()) for p in el.getparent() if _tag(p) == "p")
        elif t in _BLOCKS and parent not in ("p", "td", "th", "title", "subtitle", "v"):
            if t == "image" and parent == "coverpage":
                continue
            unit = Unit(el, body.get("name") == "notes", False)
            text = "".join(el.itertext())
        else:
            continue
        for m in re.finditer(r"\S+", text):
            for w in toks(m[0]):
                unit.tokens.append(w)
                unit.offsets.append(m.start())
        unit.length = len(text)
        out.append(unit)
    return out


@dataclass
class PageMap:
    units: list[Unit]
    n_pages: int
    tree: etree._ElementTree | None = None

    def reader_map(self) -> dict:
        """Карта для `reader.render(pages=…)`: каждому блоку — `data-s` = его номер."""
        assert self.tree is not None
        return {"pages": [], "els": [[self.tree.getpath(u.el), [[0]]] for u in self.units]}

    def near_bigrams(self, idx: list[int], window: int = NEAR_UNITS) -> set:
        """Биграммы книги вокруг места (`window` блоков в обе стороны от показанных) — для
        `check_place`: смещённое место уводит текст страницы к соседним блокам, а не на
        другой конец книги (там он — беда конвертера или повтор, не ошибка показа)."""
        main = [i for i, u in enumerate(self.units) if not u.notes]
        pos = {i: k for k, i in enumerate(main)}
        ks = [pos[i] for i in idx if i in pos]
        out: set = set()
        if not ks:
            return out
        for k in range(max(0, min(ks) - window), min(len(main), max(ks) + window + 1)):
            out |= _bigrams(self.units[main[k]].tokens)
        return out

    def owner(self, page: int) -> list[int]:
        return [i for i, u in enumerate(self.units) if page in self.pages_of(i)]

    def pages_of(self, i: int) -> set[int]:
        u = self.units[i]
        if not u.matched:
            return set()
        total = sum(u.matched.values())
        need = 1 if total < 3 else 2
        return {p for p, c in u.matched.items() if c >= need}

    def place(self, page: int) -> list[int]:
        """Номера блоков места страницы `page` (с единицы), по порядку; [] — места нет."""
        main = [i for i, u in enumerate(self.units) if not u.notes]
        own = [i for i in main if page in self.pages_of(i)]
        if own:
            lo, hi = main.index(own[0]), main.index(own[-1])
        else:  # своих слов нет (страница-рисунок): блоки без слов между соседями
            before = [k for k, i in enumerate(main) if (ps := self.pages_of(i)) and max(ps) < page]
            after = [k for k, i in enumerate(main) if (ps := self.pages_of(i)) and min(ps) > page]
            lo = before[-1] + 1 if before else 0
            hi = after[0] - 1 if after else len(main) - 1
            if lo > hi or any(self.pages_of(main[k]) for k in range(lo, hi + 1)):
                return []
            return [main[k] for k in range(lo, hi + 1)]
        while lo > 0 and not self.pages_of(main[lo - 1]):
            lo -= 1
        while hi + 1 < len(main) and not self.pages_of(main[hi + 1]):
            hi += 1
        # несовпавшее на стыке страниц (колонтитул в тексте, вставка) — показывается с обеих
        # сторон: блок соседней страницы, начатый (кончающийся) такими словами, — в место
        if hi + 1 < len(main) and self._edge(main[hi + 1], first=True):
            hi += 1
        if lo > 0 and self._edge(main[lo - 1], first=False):
            lo -= 1
        return [main[k] for k in range(lo, hi + 1)]

    def _edge(self, i: int, first: bool) -> bool:
        ps = self.units[i].pages
        ps = ps[:EDGE_WORDS] if first else ps[-EDGE_WORDS:]
        return len(ps) == EDGE_WORDS and all(p is None for p in ps)

    def split(self, i: int, page: int) -> tuple[int, int | None]:
        """Граница страницы внутри блока: (знак, с которого начинается `page`; знак, с
        которого начинается следующая страница, или None). (0, None) — весь блок с `page`.
        Несовпавшие слова на стыке страниц — свои для обеих (их показывают, а не прячут)."""
        u = self.units[i]
        if u.title or not u.tokens or _tag(u.el) in ("table", "image"):
            # заголовок — несколько <p>, таблица — с пробелами между ячейками в FB2: знаки
            # текста не совпали бы со знаками HTML; такие блоки не делятся
            return 0, None
        ps = u.pages
        last_prev = max((k for k, p in enumerate(ps) if p is not None and p < page), default=-1)
        k0 = last_prev + 1
        start = 0 if k0 == 0 else (u.offsets[k0] if k0 < len(ps) else u.length)
        nxt = next((k for k in range(k0, len(ps)) if ps[k] is not None and ps[k] > page), None)
        end = None if nxt is None else max(u.offsets[nxt], start)
        return start, end


def build(fb2: Path, page_texts: list[str]) -> PageMap:
    """Карта мест книги `fb2` по тексту страниц PDF `page_texts`."""
    from pdf2fb2_lab.refeval import align

    tree = etree.parse(str(fb2), etree.XMLParser(huge_tree=True))
    us = units(tree)
    pdf: list[str] = []
    pdf_page: list[int] = []
    for n, text in enumerate(page_texts, 1):
        for ln in page_lines(text):
            pdf += ln
            pdf_page += [n] * len(ln)
    book: list[str] = []
    where: list[tuple[int, int]] = []
    for i, u in enumerate(us):
        u.pages = [None] * len(u.tokens)
        if u.notes:
            continue
        book += u.tokens
        where += [(i, k) for k in range(len(u.tokens))]
    for bi, pj in align(book, pdf):
        i, k = where[bi]
        us[i].pages[k] = pdf_page[pj]
        us[i].matched[pdf_page[pj]] += 1
    m = PageMap(us, len(page_texts), tree)
    for i, u in enumerate(us):
        own = m.pages_of(i)
        # случайное совпадение одного слова с чужой страницей границу не двигает
        u.pages = [p if p in own else None for p in u.pages]
        known = [k for k, p in enumerate(u.pages) if p is not None]
        # несовпавшее слово между словами одной страницы — с этой страницы; на стыке двух
        # страниц, в начале и в конце блока — остаётся без страницы
        for a, b in zip(known, known[1:], strict=False):
            if u.pages[a] == u.pages[b]:
                for k in range(a + 1, b):
                    u.pages[k] = u.pages[a]
    return m


# --- проверка показа --------------------------------------------------------------------------


def _bigrams(tokens: list[str]) -> set[tuple[str, str]]:
    return set(zip(tokens, tokens[1:], strict=False))


def _share(tokens: list[str], pool: set) -> float:
    bg = list(zip(tokens, tokens[1:], strict=False))
    return sum(b in pool for b in bg) / len(bg) if bg else 0.0


@dataclass
class PlaceCheck:
    ok: bool
    reason: str = ""
    page_recall: float | None = None  # доля слов страницы, которые есть в месте
    place_extra: float | None = None  # доля слов места, которых нет на странице
    foreign: list[str] = field(default_factory=list)  # чужие блоки (начало)
    missing: list[str] = field(default_factory=list)  # ушедшие строки (начало)
    checked: bool = True

    def to_json(self) -> dict:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "page_recall": self.page_recall,
            "place_extra": self.place_extra,
            "foreign": self.foreign,
            "missing": self.missing,
            "checked": self.checked,
        }


def check_place(
    page_text: str,
    near_texts: list[str],
    own_blocks: list[str],
    notes: list[str],
    near_book: set,
) -> PlaceCheck:
    """Показано ли место страницы, а не соседнее. `own_blocks` — текст блоков места без
    приглушённых частей с соседних страниц, `notes` — сноски под местом, `near_texts` —
    текст соседних страниц PDF, `near_book` — биграммы книги вокруг места
    (`PageMap.near_bigrams`), чтобы отличить «показано не здесь» от «в книге этого нет»:
    второе — беда конвертера, показ её не прячет."""
    lines = page_lines(page_text)
    page_tokens = [w for ln in lines for w in ln]
    if len(page_tokens) < 10:
        return PlaceCheck(True, "мало текста на странице — не проверялось", checked=False)
    page_bg = _bigrams(page_tokens)
    near_bg: set = set()
    for t in near_texts:
        near_bg |= _bigrams([w for ln in page_lines(t) for w in ln])
    near_bg -= page_bg
    blocks = [toks(b) for b in own_blocks]
    place_tokens = [w for b in blocks for w in b] + [w for n in notes for w in toks(n)]
    place_bg = set()
    for b in [*blocks, *(toks(n) for n in notes)]:
        place_bg |= _bigrams(b)
    cp, cb = Counter(page_tokens), Counter(place_tokens)
    common = sum((cp & cb).values())
    out = PlaceCheck(True)
    out.page_recall = round(common / len(page_tokens), 3)
    out.place_extra = round(1 - common / len(place_tokens), 3) if place_tokens else None
    foreign_words = 0
    for raw, b in zip(own_blocks, blocks, strict=True):
        if len(b) < 3:
            continue
        if _share(b, page_bg) < FOREIGN_HERE and _share(b, near_bg) >= FOREIGN_NEAR:
            out.foreign.append(" ".join(raw.split())[:80])
            if len(b) >= FOREIGN_MIN_WORDS:
                foreign_words += len(b)
    book_bg = near_book
    for ln in lines:
        if len(ln) < LINE_MIN_WORDS:
            continue
        if _share(ln, place_bg) < MISSING_IN_PLACE and _share(ln, book_bg) >= MISSING_IN_BOOK:
            out.missing.append(" ".join(ln)[:80])
    why = []
    if foreign_words:
        why.append(f"в месте блоки с соседних страниц ({len(out.foreign)}, {foreign_words} слов)")
    if len(out.missing) >= MISSING_MIN_LINES:
        why.append(f"строк страницы нет в месте, а в книге есть: {len(out.missing)}")
    if why:
        out.ok = False
        out.reason = "; ".join(why)
    return out
