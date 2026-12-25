"""Мутационное тестирование проверок отчёта (этап 20, шаг 3;
`docs/research/2026-12-24-evals.md`, разд. 5.4).

Берём книгу рабочего набора из кэша конвейера, вносим дефект одного класса каталога
(`pdf2fb2_lab/defects.toml`) в известном числе мест и пересчитываем FB2 и проверки так же, как
`convert`. Поймал ли отчёт дефект — видно по проверкам: какая стала хуже и насколько.
Полнота класса = доля пойманных мутаций.

Мутация вносится туда, где беда рождается в жизни:
- **в модель книги** (`Book`) после сборки и вычитки — ошибки сборки: разрыв абзаца,
  склейка чужого текста, снятый заголовок, таблица абзацами;
- **в IR** (`Doc`) до сборки — ошибки извлечения: чужой OCR-слой, служебные символы вместо
  цифр, колонтитул, который извлечение не узнало. Проверки сверяют книгу с тем же IR —
  такие беды они видеть и не должны, мутация это измеряет.

Книга собирается без моделей (`assemble` без клиента): шаг бесплатный и повторяемый;
проверки отчёта — код, модели в них не участвуют. Рецензент (модель) здесь не меряется.

«Поймал» засчитывается, только если отчёт указывает на беду: у проверки статус стал хуже
исходного, или она уже была ⚠️/❌ и её цифра выросла хотя бы на половину ожидаемого от
мутации. Просто изменившаяся цифра при ✅ — не поимка. Для каждой мутации записано, какие
проверки «свои» для класса (по каталогу); поимка чужой проверкой отмечается отдельно.

Мутант можно сохранить (`--save`): FB2 и список внесённых дефектов (класс, страница,
место) — для визуального судьи (шаг 6).
"""

from __future__ import annotations

import copy
import json
import random
import re
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from pdf2fb2.checks import report as checks
from pdf2fb2.model.book import (
    Book,
    Cell,
    Cite,
    Image,
    Inline,
    InlineImage,
    Link,
    NoteRef,
    Para,
    Section,
    Styled,
    Table,
    Text,
    inline_text,
    plain,
)
from pdf2fb2.model.ir import BODY, HEADER, Doc, Line, Span
from pdf2fb2.text import norm_key

SHARES = (0.01, 0.05, 0.2)
RUNS = Path("~/books/bench-runs/mutations").expanduser()
RANK = {checks.OK: 0, checks.WARN: 1, checks.FAIL: 2}
DETECTOR = "переделка (детектор)"
# книги рабочего набора разного среза (docs/research/2026-12-24-evals.md, разд. 5.4)
DEFAULT_BOOKS = [
    "auto/arxiv-1706.03762",
    "auto/gut-33283-calculus-made-easy",
    "auto/openstax-intro-philosophy",
    "auto/ru-mccme-mathematica",
    "auto/ia-kiselev-1882-scan",
    "user/Brayant_Kompyuternye-sistemy-arhitektura-i-programmirovanie.684264",
]


# --- база: книга без мутаций ---------------------------------------------------------------


@dataclass
class Base:
    """Книга как её собирает конвейер (без моделей) и отчёт проверок по ней."""

    pdf: Path
    doc: Doc  # IR после распознавания — то, с чем сверяют проверки
    asm: object  # pipeline.Assembled
    pre: list[checks.Check]  # проверки до сборки (распознавание)
    report: checks.Report | None = None
    cache: Path | None = None  # кэш свидетелей задания: картинки страниц мутация не меняет

    @property
    def book(self) -> Book:
        return self.asm.built.book  # type: ignore[attr-defined]


def load_base(pdf: Path, work: Path) -> Base:
    """IR из кэша конвейера (разметка, распознавание tesseract) и сборка без моделей."""
    from pdf2fb2.extract.ocr import pages_to_ocr
    from pdf2fb2.pipeline import Job, assemble

    job = Job(pdf, work)
    doc = job.extract()
    pre: list[checks.Check] = []
    if pages_to_ocr(doc):
        doc, ocr_check = job.ocr(doc, None)
        pre.append(ocr_check)
    base = Base(pdf, doc, assemble(doc, pdf), pre, cache=job.dir / "witness")  # IR не меняется
    base.report = report_for(base, base.doc, base.asm, base.book)
    return base


def detector(book: Book) -> checks.Check:
    """Детектор переделки таблиц (этап 19) — код: в живом конвейере отмеченные таблицы
    уходят на переделку, в отчёте — «отмечено таблиц N»."""
    from pdf2fb2.stages.repair import find_targets

    n = len(find_targets(book))
    st = checks.WARN if n else checks.OK
    return checks.Check(DETECTOR, st, f"отмечено таблиц {n}", numbers={"targets": n})


def report_for(
    base: Base, doc: Doc, asm, book: Book, dropped: dict[str, str] | None = None, fb2=None
) -> checks.Report:
    """Отчёт проверок кода, как в `convert` (без рецензента и переделки моделью)."""
    from pdf2fb2.output.fb2 import write

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(fb2) if fb2 else Path(tmp) / "book.fb2"
        out.parent.mkdir(parents=True, exist_ok=True)
        write(book, out)
        return checks.run(
            doc,
            book,
            fb2_path=out,
            extra_dropped=asm.built.dropped if dropped is None else dropped,
            extra_checks=[asm.rules_check(), *base.pre, *asm.checks, detector(book)],
            structure=asm.built.structure,
            pdf=base.pdf,
            witness_cache=base.cache,
        )


# --- мутант -----------------------------------------------------------------------------------


@dataclass
class Site:
    """Место внесённого дефекта: класс каталога, страница PDF (с 1), что именно."""

    cls: str
    page: int
    where: str


@dataclass
class Mutant:
    cls: str
    name: str
    level: str  # "book" — в модель книги, "ir" — в IR до сборки
    share: float
    sites: list[Site] = field(default_factory=list)
    # ожидаемый рост цифр проверок: {проверка: {ключ: насколько хуже}}
    expect: dict[str, dict[str, float]] = field(default_factory=dict)
    book: Book | None = None
    doc: Doc | None = None
    dropped: dict[str, str] | None = None
    # правка книги после сборки из испорченного IR (то, что сборка делает с таким слоем)
    after: Callable[[Book, Doc], None] | None = None
    skipped: str = ""


@dataclass
class Mutation:
    cls: str
    name: str
    level: str
    own: tuple[str, ...]  # проверки, которые по каталогу отвечают за класс
    fn: Callable[[Base, random.Random, float], Mutant]
    note: str = ""  # как устроена мутация, в итог
    # контрольная: не бывает в жизни так, а показывает, что проверка в принципе видит класс
    # (T3 после извлечения); в полноту класса не идёт
    control: bool = False


# --- обход книги ------------------------------------------------------------------------------

_PAGE = re.compile(r"p(\d{4})l")
_WORD = re.compile(r"[^\W_]+")


def page_of(sources: list[str]) -> int:
    """Страница (с 1) по первой строке-источнику; 0 — не знаем."""
    for s in sources:
        m = _PAGE.match(s)
        if m:
            return int(m.group(1)) + 1
    return 0


def content_lists(book: Book) -> Iterator[tuple[Section, list]]:
    """Все списки содержимого секций тела книги (без сносок)."""

    def walk(s: Section) -> Iterator[tuple[Section, list]]:
        yield s, s.content
        for b in s.content:
            if isinstance(b, Section):
                yield from walk(b)

    for s in book.sections:
        yield from walk(s)


def body_paras(book: Book) -> list[Para]:
    """Абзацы основного текста по порядку: не подзаголовки, не код, без ссылок на сноски
    и картинок внутри (их мутации ломали бы сноски — чужая причина)."""
    out = []
    for _, lst in content_lists(book):
        for b in lst:
            if isinstance(b, Para) and not b.subtitle and b.sources and _plain_para(b):
                out.append(b)
    return out


def _plain_para(p: Para) -> bool:
    if len(p.inlines) == 1 and isinstance(p.inlines[0], Styled) and p.inlines[0].style == "code":
        return False
    return not any(isinstance(x, NoteRef | InlineImage) for x in _flat(p.inlines))


def _flat(xs: list[Inline]) -> Iterator[Inline]:
    for x in xs:
        yield x
        if isinstance(x, Styled | Link):
            yield from _flat(x.children)


def replace_blocks(book: Book, repl: dict[int, list]) -> None:
    """Заменить блоки тела книги: id(блока) → список блоков на его место (пустой — убрать)."""
    if not repl:
        return
    for _, lst in content_lists(book):
        if any(id(b) in repl for b in lst):
            lst[:] = [y for b in lst for y in repl.get(id(b), [b])]


def pick(rng: random.Random, items: list, share: float) -> list:
    """Доля `share` мест (не меньше одного), в исходном порядке."""
    if not items:
        return []
    n = max(1, round(share * len(items)))
    idx = sorted(rng.sample(range(len(items)), min(n, len(items))))
    return [items[i] for i in idx]


# --- строчные элементы ---------------------------------------------------------------------


def split_inlines(xs: list[Inline], pos: int) -> tuple[list[Inline], list[Inline]]:
    """Разрезать строчные элементы по позиции в `plain`-тексте."""
    left: list[Inline] = []
    right: list[Inline] = []
    for x in xs:
        n = len(plain([x]))
        if pos <= 0:
            right.append(x)
            continue
        if n <= pos:
            left.append(x)
            pos -= n
            continue
        match x:
            case Text(text=t):
                left.append(Text(t[:pos]))
                right.append(Text(t[pos:]))
            case Styled(style=st, children=c):
                a, b = split_inlines(c, pos)
                left.append(Styled(st, a))
                right.append(Styled(st, b))
            case Link(href=h, children=c):
                a, b = split_inlines(c, pos)
                left.append(Link(h, a))
                right.append(Link(h, b))
            case _:
                left.append(x)
        pos = 0
    return left, right


def _edge(xs: list[Inline], last: bool) -> Text | None:
    for x in reversed(xs) if last else xs:
        if isinstance(x, Text) and x.text:
            return x
        if isinstance(x, Styled | Link):
            t = _edge(x.children, last)
            if t is not None:
                return t
    return None


def _strip(xs: list[Inline]) -> list[Inline]:
    a, b = _edge(xs, False), _edge(xs, True)
    if a is not None:
        a.text = a.text.lstrip()
    if b is not None:
        b.text = b.text.rstrip()
    return xs


_HYPH_END = re.compile(r"[^\W\d_][-\u2010\u00ad]$")


def line_breaks(p: Para, lines: dict[str, Line], mid: bool = True) -> list[tuple[int, int]]:
    """Переходы строк PDF внутри абзаца, по которым его можно разрезать так, как режет
    сборка: (сколько строк-источников слева, позиция в тексте абзаца). Переход с переносом
    слова не годится (слово одно на две строки); `mid` — только посреди фразы (слева
    буква). Позиция ищется по словам строк, сверяется с первым словом следующей строки."""
    text = plain(p.inlines)
    starts = [m.start() for m in _WORD.finditer(text)]
    words = [m.group().lower() for m in _WORD.finditer(text)]
    out: list[tuple[int, int]] = []
    count = 0
    for k in range(1, len(p.sources)):
        prev, cur = lines.get(p.sources[k - 1]), lines.get(p.sources[k])
        if prev is None or cur is None:
            break
        count += len(_WORD.findall(prev.text))
        if _HYPH_END.search(prev.text.rstrip()):
            count -= 1  # «вооб-» + «ще» — одно слово книги
            continue
        first = [w.lower() for w in _WORD.findall(cur.text)]
        if not first:
            continue
        at = next((i for i in (count, count + 1, count - 1) if 0 <= i < len(words)
                   and words[i] == first[0]), None)  # fmt: skip
        if at is None:
            continue
        count = at
        pos = starts[at]
        if mid and not text[:pos].rstrip()[-1:].isalpha():
            continue
        out.append((k, pos))
    return out


def split_at(p: Para, k: int, pos: int) -> tuple[Para, Para]:
    """Абзац надвое на переходе строк: k строк-источников и текст до `pos` — слева."""
    a, b = split_inlines(copy.deepcopy(p.inlines), pos)
    return Para(_strip(a), p.sources[:k]), Para(_strip(b), p.sources[k:])


def _lines(doc: Doc) -> dict[str, Line]:
    return {ln.id: ln for ln in doc.lines}


def _mutant(m: Mutation, share: float, **kw) -> Mutant:
    return Mutant(m.cls, m.name, m.level, share, **kw)


# --- мутации: абзацы ---------------------------------------------------------------------------


def m_p1(base: Base, rng: random.Random, share: float) -> Mutant:
    """P1: абзац разорван посреди фразы (на переходе строки)."""
    book = copy.deepcopy(base.book)
    lines = _lines(base.doc)
    cands = [(p, br) for p in body_paras(book) if (br := line_breaks(p, lines))]
    repl, sites = {}, []
    for p, br in pick(rng, cands, share):
        a, b = split_at(p, *rng.choice(br))
        repl[id(p)] = [a, b]
        sites.append(Site("P1", page_of(b.sources), f"после «…{plain(a.inlines)[-30:]}»"))
    replace_blocks(book, repl)
    exp = {"форма абзацев": {"broken_n": len(sites)}}
    return _mutant(MUTS["P1"], share, sites=sites, expect=exp, book=book)


def m_p2(base: Base, rng: random.Random, share: float) -> Mutant:
    """P2: на доле страниц каждая строка абзаца — отдельный абзац (обрывки)."""
    book = copy.deepcopy(base.book)
    pages = sorted({page_of(p.sources) for p in body_paras(book) if len(p.sources) >= 2})
    n0 = len(body_paras(book))
    sites, broken = fragment(book, _lines(base.doc), set(pick(rng, pages, share)), "P2")
    new = len(body_paras(book)) - n0  # новые абзацы — почти все строки посреди фразы
    exp = {"форма абзацев": {"broken_n": broken}, "обрывки": {"line_paras": new}}
    return _mutant(MUTS["P2"], share, sites=sites, expect=exp, book=book)


def fragment(book: Book, lines: dict[str, Line], pages: set[int], cls: str) -> tuple[list, int]:
    """Абзацы этих страниц — построчно (текст строк IR). Места и сколько новых абзацев
    «форма абзацев» сочтёт оборванными."""
    repl, sites, broken = {}, [], 0
    for p in body_paras(book):
        if len(p.sources) < 2 or page_of(p.sources) not in pages:
            continue
        if not all(s in lines for s in p.sources):
            continue
        parts = [line_para(lines[s]) for s in p.sources]
        repl[id(p)] = parts
        broken += sum(len(plain(x.inlines)) >= 40 and checks.is_broken(_piece(x)) for x in parts)
        sites.append(Site(cls, page_of(p.sources), f"абзац «{plain(p.inlines)[:30]}…» построчно"))
    replace_blocks(book, repl)
    return sites, broken


def line_para(ln: Line) -> Para:
    """Строка PDF отдельным абзацем, как её оформила бы сборка: надстрочное — <sup>."""
    out: list[Inline] = []
    for sp in ln.spans:
        sup = bool(sp.flags & 1) or sp.size < 0.8 * ln.size
        out.append(Styled("sup", [Text(sp.text)]) if sup and sp.text.strip() else Text(sp.text))
    return Para(_strip(out), [ln.id])


def _piece(p: Para) -> checks.Piece:
    return checks.Piece("para", inline_text(p.inlines), p.sources)


def m_p3(base: Base, rng: random.Random, share: float) -> Mutant:
    """P3: следующий короткий абзац (подпись, помета, строка сноски) вклеен посреди фразы."""
    book = copy.deepcopy(base.book)
    lines = _lines(base.doc)
    cands = []
    for _, lst in content_lists(book):
        for a, b in zip(lst, lst[1:], strict=False):
            if (
                isinstance(a, Para)
                and isinstance(b, Para)
                and a.sources
                and b.sources
                and _plain_para(a)
                and _plain_para(b)
                and not a.subtitle
                and 0 < len(plain(b.inlines)) <= 200
                and (br := line_breaks(a, lines))
            ):
                cands.append((a, b, br))
    repl, sites, used = {}, [], set()
    for a, b, br in pick(rng, cands, share):
        if id(a) in used or id(b) in used:
            continue
        x, y = split_at(a, *rng.choice(br))
        merged = Para(
            x.inlines + [Text(" ")] + copy.deepcopy(b.inlines) + [Text(" ")] + y.inlines,
            x.sources + b.sources + y.sources,
        )
        repl[id(a)], repl[id(b)] = [merged], []
        used |= {id(a), id(b)}
        sites.append(Site("P3", page_of(y.sources), f"«{plain(b.inlines)[:40]}» внутри абзаца"))
    replace_blocks(book, repl)
    return _mutant(MUTS["P3"], share, sites=sites, book=book)


def m_p4(base: Base, rng: random.Random, share: float) -> Mutant:
    """P4: перенос в конце строки PDF не склеен: «Batch- Normalized»."""
    book = copy.deepcopy(base.book)
    lines = _lines(base.doc)
    cands = []  # (абзац, склеенное слово, начало, конец)
    for p in body_paras(book):
        for s, t in zip(p.sources, p.sources[1:], strict=False):
            a, b = lines.get(s), lines.get(t)
            if a is None or b is None:
                continue
            m = re.search(r"([^\W\d_]{2,})-$", a.text.rstrip())
            n = re.match(r"\s*([^\W\d_]{2,})", b.text)
            if m and n:
                cands.append((p, m.group(1), n.group(1)))
    sites = []
    for p, head, tail in pick(rng, cands, share):
        # в книге слово склеено («normalized») или с настоящим дефисом («sequence-aligned»)
        word = re.compile(rf"\b{re.escape(head)}-?{re.escape(tail)}\b")
        for x in _flat(p.inlines):
            if isinstance(x, Text) and word.search(x.text):
                x.text = word.sub(f"{head}- {tail}", x.text, count=1)
                sites.append(Site("P4", page_of(p.sources), f"«{head}- {tail}»"))
                break
    return _mutant(MUTS["P4"], share, sites=sites, book=book)


# --- мутации: текст ----------------------------------------------------------------------------


def _cut_tail(p: Para, lines: dict[str, Line]) -> Para | None:
    """Абзац без последней строки PDF (если перед ней нет переноса слова)."""
    br = [x for x in line_breaks(p, lines, mid=False) if x[0] == len(p.sources) - 1]
    if not br or br[0][1] < 20:
        return None
    a, _ = split_at(p, *br[0])
    return a


def _t1(base: Base, rng: random.Random, share: float, how: str) -> Mutant:
    book = copy.deepcopy(base.book)
    lines = _lines(base.doc)
    dropped = dict(base.asm.built.dropped)  # type: ignore[attr-defined]
    images: dict[int, Image] = {}
    if how == "figure":
        for _, lst in content_lists(book):
            for b in lst:
                if isinstance(b, Image) and page_of(b.sources):
                    images.setdefault(page_of(b.sources), b)
    cands = [
        p
        for p in body_paras(book)
        if len(p.sources) >= 2
        and p.sources[-1] in lines
        and (how != "figure" or page_of(p.sources[-1:]) in images)
    ]
    repl, sites, letters = {}, [], 0
    for p in pick(rng, cands, share):
        last = lines[p.sources[-1]]
        q = _cut_tail(p, lines)
        if q is None:
            continue
        repl[id(p)] = [q]
        letters += sum(len(w) for w in _WORD.findall(last.text))
        if how == "rule":
            dropped[last.id] = "метка страницы оригинала"
        elif how == "figure":
            images[page_of([last.id])].sources.append(last.id)
        sites.append(Site("T1", last.page + 1, f"строка «{last.text.strip()[:50]}»"))
    replace_blocks(book, repl)
    total = sum(len(w) for ln in base.doc.lines for w in _WORD.findall(ln.text)) or 1
    exp = {"покрытие слов": {"coverage": letters / total}} if how == "lost" else {}
    m = MUTS[{"lost": "T1", "rule": "T1-rule", "figure": "T1-figure"}[how]]
    return _mutant(m, share, sites=sites, expect=exp, book=book, dropped=dropped)


def m_t1(base, rng, share):
    """T1: последняя строка абзаца потеряна (строки нет в книге)."""
    return _t1(base, rng, share, "lost")


def m_t1_rule(base, rng, share):
    """T1: строка выброшена правилом сборки (как метка страницы) — происхождение знает."""
    return _t1(base, rng, share, "rule")


def m_t1_figure(base, rng, share):
    """T1: строка ушла в рисунок той же страницы (её id — в источниках картинки)."""
    return _t1(base, rng, share, "figure")


def m_t2(base: Base, rng: random.Random, share: float) -> Mutant:
    """T2: абзац задвоен кодом (копия с теми же строками-источниками)."""
    book = copy.deepcopy(base.book)
    repl, sites = {}, []
    for p in pick(rng, body_paras(book), share):
        repl[id(p)] = [p, copy.deepcopy(p)]
        sites.append(Site("T2", page_of(p.sources), f"«{plain(p.inlines)[:40]}…» дважды"))
    replace_blocks(book, repl)
    return _mutant(MUTS["T2"], share, sites=sites, book=book)


def m_t2_model(base: Base, rng: random.Random, share: float) -> Mutant:
    """T2: модель дописала фразу (повтор начала абзаца в его конце, без источника)."""
    book = copy.deepcopy(base.book)
    cands = [p for p in body_paras(book) if len(plain(p.inlines)) >= 80]
    sites, letters = [], 0
    for p in pick(rng, cands, share):
        text = plain(p.inlines)
        add = " " + " ".join(text.split()[:8])
        p.inlines = p.inlines + [Text(add)]
        letters += sum(len(w) for w in _WORD.findall(add))
        sites.append(Site("T2", page_of(p.sources), f"дописано «{add.strip()[:40]}»"))
    total = sum(len(w) for p in checks.pieces(base.book) for w in _WORD.findall(p.text)) or 1
    return _mutant(
        MUTS["T2-model"],
        share,
        sites=sites,
        expect={"лишний текст": {"extra": letters / total}},
        book=book,
    )


def m_t4(base: Base, rng: random.Random, share: float) -> Mutant:
    """T4: соседние абзацы одной страницы переставлены (колонки, врезки не на месте)."""
    book = copy.deepcopy(base.book)
    cands = []
    for _, lst in content_lists(book):
        for a, b in zip(lst, lst[1:], strict=False):
            if (
                isinstance(a, Para)
                and isinstance(b, Para)
                and a.sources
                and b.sources
                and page_of(a.sources) == page_of(b.sources)
                and len(plain(a.inlines)) >= 40
                and len(plain(b.inlines)) >= 40
            ):
                cands.append((a, b))
    repl, sites = {}, []
    for a, b in pick(rng, cands, share):
        if id(a) in repl or id(b) in repl:
            continue
        repl[id(a)], repl[id(b)] = [b], [a]
        sites.append(Site("T4", page_of(a.sources), f"«{plain(b.inlines)[:30]}» раньше"))
    replace_blocks(book, repl)
    return _mutant(MUTS["T4"], share, sites=sites, book=book)


# --- мутации IR: извлечение ---------------------------------------------------------------------

PUA0 = 0xF630  # старинные цифры в символах частного использования (ru-moebius20)
OCR_CONFUSE = dict(
    zip("еишвтаолcenhuaio", "снщзгоопеслbnoal", strict=True)
)  # похожие буквы: ошибки плохого OCR


def _ir_pages(base: Base, rng: random.Random, share: float) -> tuple[Doc, set[int]]:
    doc = copy.deepcopy(base.doc)
    pages = sorted({ln.page for ln in doc.lines if ln.role == BODY and ln.text.strip()})
    return doc, set(pick(rng, pages, share))


def m_t3_pua(base: Base, rng: random.Random, share: float) -> Mutant:
    """T3: в текстовом слое доли страниц цифры — символы частного использования (U+F630…)."""
    doc, chosen = _ir_pages(base, rng, share)
    sites = []
    for ln in doc.lines:
        if ln.page in chosen and ln.role == BODY and re.search(r"\d", ln.text):
            for s in ln.spans:
                s.text = re.sub(r"\d", lambda m: chr(PUA0 + int(m.group())), s.text)
            sites.append(Site("T3", ln.page + 1, f"цифры строки {ln.id}"))
    # не меньше символа на строку, если строка осталась текстом (в формуле-картинке — нет)
    exp = {"символы": {"bad": len(sites)}}
    return _mutant(MUTS["T3-pua"], share, sites=sites, doc=doc, expect=exp)


def _garble(text: str, rng: random.Random, p: float) -> tuple[str, int]:
    n = 0

    def one(m: re.Match) -> str:
        nonlocal n
        w = m.group()
        idx = [i for i, ch in enumerate(w) if ch in OCR_CONFUSE]
        if len(w) < 4 or not idx or rng.random() >= p:
            return w
        i = rng.choice(idx)
        n += 1
        return w[:i] + OCR_CONFUSE[w[i]] + w[i + 1 :]

    return _WORD.sub(one, text), n


def m_t3_ocr(base: Base, rng: random.Random, share: float) -> Mutant:
    """T3: чужой плохой OCR-слой — в 15% слов доли страниц буква заменена похожей."""
    doc, chosen = _ir_pages(base, rng, share)
    sites = []
    for ln in doc.lines:
        if ln.page in chosen and ln.role == BODY:
            k = 0
            for s in ln.spans:
                s.text, n = _garble(s.text, rng, 0.15)
                k += n
            if k:
                sites.append(Site("T3", ln.page + 1, f"{k} слов в строке {ln.id}"))
    return _mutant(MUTS["T3-ocr"], share, sites=sites, doc=doc)


def m_t3_book(base: Base, rng: random.Random, share: float) -> Mutant:
    """T3 (для сравнения): те же символы вместо цифр, но испорчены после извлечения — в
    книге, а не в IR."""
    book = copy.deepcopy(base.book)
    pages = sorted({page_of(p.sources) for p in body_paras(book)})
    chosen = set(pick(rng, pages, share))
    sites = []
    for p in body_paras(book):
        if page_of(p.sources) in chosen and re.search(r"\d", plain(p.inlines)):
            for x in _flat(p.inlines):
                if isinstance(x, Text):
                    x.text = re.sub(r"\d", lambda m: chr(PUA0 + int(m.group())), x.text)
            sites.append(Site("T3", page_of(p.sources), "цифры абзаца"))
    return _mutant(MUTS["T3-book"], share, sites=sites, book=book)


def m_t5_known(base: Base, rng: random.Random, share: float) -> Mutant:
    """T5: колонтитул узнан извлечением на большинстве страниц, но на доле страниц — нет
    (строка осталась текстом)."""
    doc = copy.deepcopy(base.doc)
    heads = [ln for ln in doc.lines if ln.role == HEADER and len(norm_key(ln.text)) > 3]
    pages = sorted({ln.page for ln in heads})
    chosen = set(pick(rng, pages, share))
    sites = []
    for ln in heads:
        if ln.page in chosen:
            ln.role = BODY
            sites.append(Site("T5", ln.page + 1, f"колонтитул «{ln.text.strip()[:40]}»"))
    if not heads:
        return _mutant(MUTS["T5-known"], share, skipped="колонтитулов в IR нет")
    return _mutant(
        MUTS["T5-known"],
        share,
        sites=sites,
        doc=doc,
        expect={"колонтитулы": {"leaked": len(sites)}},
    )


ADDRESS = "Free download at www.example.org/library"


def m_t5_unknown(base: Base, rng: random.Random, share: float) -> Mutant:
    """T5: адрес внизу доли страниц, который извлечение не узнало колонтитулом
    (en-lessig-free-culture: ×166)."""
    doc, chosen = _ir_pages(base, rng, share)
    by_page = doc.page_lines()
    out: list[Line] = []
    sites = []
    for ln in doc.lines:
        out.append(ln)
        body = [x for x in by_page[ln.page] if x.role == BODY]
        if ln.page in chosen and body and ln is by_page[ln.page][-1]:
            pg = doc.pages[ln.page]
            size = min(body[0].size, 9.0)
            y1 = pg.height - 20
            w = 0.5 * size * len(ADDRESS)
            x0 = (pg.width - w) / 2
            span = Span(ADDRESS, body[0].spans[0].font, size, 0, x0, x0 + w, y1)
            new = Line(f"p{ln.page:04d}l9{len(out) % 100:02d}", ln.page, 9999,
                       (x0, y1 - size, x0 + w, y1), [span])  # fmt: skip
            out.append(new)
            sites.append(Site("T5", ln.page + 1, f"«{ADDRESS}» внизу страницы"))
    doc.lines = out
    exp = {"колонтитулы без разметки": {"leaked": len(sites)}}
    return _mutant(MUTS["T5-unknown"], share, sites=sites, doc=doc, expect=exp)


# доля испорченных слов чужого слоя: на настоящих слоях IA рабочего набора свидетель
# «сверка с картинкой» насчитал 18–42% несовпавших слов на странице (Капитанская дочка,
# Положение 1903; замер 2026-12-24); до замера было 10% — мягче любого настоящего
D1_GARBLE = 0.25


def m_d1(base: Base, rng: random.Random, share: float) -> Mutant:
    """D1: взят чужой OCR-слой скана — в четверти слов буква заменена похожей, и строки
    слоя не сложились в абзацы (у невидимого слоя IA каждая строка — свой блок): после
    сборки абзацы этих страниц — построчно."""
    doc, chosen = _ir_pages(base, rng, share)
    sites = []
    for ln in doc.lines:
        if ln.page in chosen and ln.role == BODY:
            for s in ln.spans:
                s.text, _ = _garble(s.text, rng, D1_GARBLE)
    for pno in sorted(chosen):
        sites.append(Site("D1", pno + 1, "чужой слой: буквы и строки"))

    def after(book: Book, doc: Doc) -> None:
        fragment(book, _lines(doc), {p + 1 for p in chosen}, "D1")

    return _mutant(MUTS["D1"], share, sites=sites, doc=doc, after=after)


# --- мутации: сноски --------------------------------------------------------------------------


def _ref_paras(book: Book) -> dict[str, Para]:
    out: dict[str, Para] = {}
    for _, lst in content_lists(book):
        for b in lst:
            if isinstance(b, Para):
                for x in _flat(b.inlines):
                    if isinstance(x, NoteRef):
                        out.setdefault(x.note_id, b)
    return out


def _unlink(xs: list[Inline], nid: str) -> list[Inline]:
    """Ссылку на сноску — обратно в надстрочную метку: «…второй²»."""
    out: list[Inline] = []
    for x in xs:
        if isinstance(x, NoteRef) and x.note_id == nid:
            out.append(Styled("sup", [Text(x.label)]))
        elif isinstance(x, Styled):
            out.append(Styled(x.style, _unlink(x.children, nid)))
        elif isinstance(x, Link):
            out.append(Link(x.href, _unlink(x.children, nid)))
        else:
            out.append(x)
    return out


def _notes(base: Base, rng: random.Random, share: float, end: bool) -> Mutant:
    book = copy.deepcopy(base.book)
    refs = _ref_paras(book)
    m = MUTS["N2" if end else "N1"]
    cands = [n for n in book.notes if n.id in refs]
    if not cands:
        return _mutant(m, share, skipped="сносок со ссылкой из текста нет")
    chosen = pick(rng, cands, share)
    gone = {n.id for n in chosen}
    repl: dict[int, list] = {}
    tail: list = []
    sites = []
    for n in chosen:
        p = refs[n.id]
        p.inlines = _unlink(p.inlines, n.id)
        content = copy.deepcopy(n.content)
        if content and isinstance(content[0], Para):
            content[0].inlines = [Text(f"{n.label} "), *content[0].inlines]
        if end:
            tail += content
        else:
            repl.setdefault(id(p), [p]).extend(content)
        sites.append(Site(m.cls, page_of(p.sources), f"сноска {n.label}"))
    replace_blocks(book, repl)
    book.notes = [n for n in book.notes if n.id not in gone]
    if tail:
        title = "Примечания" if book.lang == "ru" else "Notes"
        book.sections.append(Section(title=[Para([Text(title)])], content=tail))
    marks = sum(1 for n in chosen if re.fullmatch(r"\d{1,3}", n.label))
    return _mutant(m, share, sites=sites, expect={"сноски": {"sup_marks": marks}}, book=book)


def m_n1(base, rng, share):
    """N1: сноска не распознана — метка осталась надстрочной цифрой, текст сноски — абзацем
    сразу после абзаца со ссылкой (как внизу страницы)."""
    return _notes(base, rng, share, end=False)


def m_n2(base, rng, share):
    """N2: концевые примечания не связаны — метки цифрами, тексты — разделом в конце."""
    return _notes(base, rng, share, end=True)


# --- мутации: структура -----------------------------------------------------------------------


def _sections(book: Book) -> list[tuple[list, Section, int]]:
    """(список-родитель, секция, глубина) для всех секций с заголовком."""
    out = []

    def walk(lst: list, depth: int) -> None:
        for b in lst:
            if isinstance(b, Section):
                if b.title:
                    out.append((lst, b, depth))
                walk(b.content, depth + 1)

    walk(book.sections, 1)
    return out


def _title_text(s: Section) -> str:
    return " / ".join(plain(p.inlines) for p in s.title)


def _expected_missing(base: Base, titles: list[str]) -> int:
    """Сколько из этих заголовков — пункты источника (их снятие «структура» может видеть)."""
    from pdf2fb2.checks.outline import same_title

    want = [t for _, t in base.asm.built.structure.get("expected") or []]  # type: ignore[attr-defined]
    return sum(any(same_title(t, w) for w in want) for t in titles)


def _find(lst_owner: list, sec: Section) -> int:
    return next(i for i, b in enumerate(lst_owner) if b is sec)


def m_s1(base: Base, rng: random.Random, share: float) -> Mutant:
    """S1: заголовок не стал заголовком — абзац, содержимое раздела — в родителе."""
    book = copy.deepcopy(base.book)
    secs = [x for x in _sections(book) if x[2] > 1 or _find(x[0], x[1]) > 0]
    sites, titles = [], []
    for lst, sec, _depth in pick(rng, secs, share):
        i = _find(lst, sec)
        paras = [Para(copy.deepcopy(p.inlines), list(p.sources)) for p in sec.title]
        paras += [Para(q.inlines, q.sources) for ep in sec.epigraphs for q in ep.texts()]
        items = paras + sec.content
        if lst is book.sections:
            del lst[i]
            lst[i - 1].content.extend(items)
        else:
            lst[i : i + 1] = items
        titles.append(_title_text(sec))
        sites.append(
            Site("S1", page_of([s for p in sec.title for s in p.sources]), titles[-1][:60])
        )
    n = _expected_missing(base, titles)
    return _mutant(MUTS["S1"], share, sites=sites, book=book, expect={"структура": {"missing": n}})


def m_s2(base: Base, rng: random.Random, share: float) -> Mutant:
    """S2: короткая строка (подпись, формула, автор) стала заголовком подраздела."""
    book = copy.deepcopy(base.book)
    cands = []
    for _, lst in content_lists(book):
        for i, b in enumerate(lst):
            if (
                isinstance(b, Para)
                and b.sources
                and _plain_para(b)
                and 3 <= len(plain(b.inlines).strip()) <= 60
                and i + 1 < len(lst)
                and not isinstance(lst[i + 1], Section)
            ):
                cands.append((lst, b))
    sites = []
    for lst, p in pick(rng, cands, share):
        i = next((k for k, b in enumerate(lst) if b is p), None)
        if i is None:
            continue
        j = next((k for k in range(i + 1, len(lst)) if isinstance(lst[k], Section)), len(lst))
        lst[i:j] = [Section(title=[p], content=lst[i + 1 : j])]
        sites.append(Site("S2", page_of(p.sources), plain(p.inlines)[:60]))
    return _mutant(MUTS["S2"], share, sites=sites, book=book)


def m_s3(base: Base, rng: random.Random, share: float) -> Mutant:
    """S3: раздел вложен в предыдущий раздел своего уровня (уровень на один ниже)."""
    book = copy.deepcopy(base.book)
    cands = [
        (lst, sec) for lst, sec, _ in _sections(book) if _find(lst, sec) > 0
        and isinstance(lst[_find(lst, sec) - 1], Section)
    ]  # fmt: skip
    sites = []
    for lst, sec in pick(rng, cands, share):
        i = _find(lst, sec)
        prev = lst[i - 1]
        if not isinstance(prev, Section):
            continue
        del lst[i]
        prev.content.append(sec)
        sites.append(
            Site("S3", page_of([s for p in sec.title for s in p.sources]), _title_text(sec)[:60])
        )
    return _mutant(MUTS["S3"], share, sites=sites, book=book)


def _last_leaf(sec: Section) -> Section:
    while sec.content and isinstance(sec.content[-1], Section):
        sec = sec.content[-1]
    return sec


def m_s4(base: Base, rng: random.Random, share: float) -> Mutant:
    """S4: заголовок не на месте — начало раздела (1–2 абзаца) осталось в конце предыдущего."""
    book = copy.deepcopy(base.book)
    cands = []
    for lst, sec, _ in _sections(book):
        i = _find(lst, sec)
        lead = [b for b in sec.content[:2] if isinstance(b, Para)]
        if i > 0 and isinstance(lst[i - 1], Section) and lead and lead[0] is sec.content[0]:
            cands.append((lst, sec))
    sites = []
    for lst, sec in pick(rng, cands, share):
        i = _find(lst, sec)
        k = 1
        while k < 2 and k < len(sec.content) and isinstance(sec.content[k], Para):
            k += 1
        moved, sec.content[:k] = sec.content[:k], []
        _last_leaf(lst[i - 1]).content.extend(moved)
        sites.append(Site("S4", page_of(moved[0].sources), _title_text(sec)[:60]))
    return _mutant(MUTS["S4"], share, sites=sites, book=book)


def m_s5(base: Base, rng: random.Random, share: float) -> Mutant:
    """S5: заголовок в две строки обрезан — заголовком стала первая, вторая — абзацем."""
    book = copy.deepcopy(base.book)
    lines = _lines(base.doc)
    cands = [
        sec
        for _, sec, _ in _sections(book)
        if len(sec.title) >= 2 or (len(sec.title) == 1 and line_breaks(sec.title[0], lines, False))
    ]
    sites, titles = [], []
    for sec in pick(rng, cands, share):
        full = _title_text(sec)
        if len(sec.title) >= 2:
            rest = sec.title[1:]
            sec.title = sec.title[:1]
        else:
            a, b = split_at(sec.title[0], *line_breaks(sec.title[0], lines, mid=False)[0])
            sec.title, rest = [a], [b]
        sec.content[:0] = rest
        titles.append(full)
        sites.append(Site("S5", page_of(rest[0].sources), f"«{full[:60]}»"))
    n = _expected_missing(base, titles)
    return _mutant(MUTS["S5"], share, sites=sites, book=book, expect={"структура": {"missing": n}})


# --- мутации: рисунки, таблицы, блоки ---------------------------------------------------------


def _blocks_of(book: Book, kind: type) -> list:
    return [b for _, lst in content_lists(book) for b in lst if isinstance(b, kind)]


def m_f1(base: Base, rng: random.Random, share: float) -> Mutant:
    """F1: векторный рисунок не узнан — картинки нет, его надписи — абзацы по строкам."""
    book = copy.deepcopy(base.book)
    lines = _lines(base.doc)
    cands = [b for b in _blocks_of(book, Image) if sum(s in lines for s in b.sources) >= 2]
    if not cands:
        return _mutant(MUTS["F1"], share, skipped="рисунков с надписями-строками нет")
    repl, sites = {}, []
    for img in pick(rng, cands, share):
        repl[id(img)] = [line_para(lines[s]) for s in img.sources if s in lines]
        sites.append(Site("F1", page_of(img.sources), f"рисунок, строк {len(repl[id(img)])}"))
    replace_blocks(book, repl)
    return _mutant(MUTS["F1"], share, sites=sites, book=book)


def m_f1_raster(base: Base, rng: random.Random, share: float) -> Mutant:
    """F1: рисунок пропал без следа (картинка не вырезана)."""
    book = copy.deepcopy(base.book)
    lines = _lines(base.doc)
    cands = [
        b
        for b in _blocks_of(book, Image)
        if not b.formula and not any(s in lines for s in b.sources)
    ]
    if not cands:
        return _mutant(MUTS["F1-raster"], share, skipped="рисунков-картинок нет")
    repl, sites = {}, []
    for img in pick(rng, cands, share):
        repl[id(img)] = []
        m = re.match(r"img:p(\d+)", img.sources[0]) if img.sources else None
        sites.append(Site("F1", int(m.group(1)) + 1 if m else 0, "рисунок удалён"))
    replace_blocks(book, repl)
    return _mutant(MUTS["F1-raster"], share, sites=sites, book=book)


def m_f2(base: Base, rng: random.Random, share: float) -> Mutant:
    """F2: таблица стала абзацами — ряд в строку через пробел."""
    book = copy.deepcopy(base.book)
    cands = [t for t in _blocks_of(book, Table) if t.rows]
    if not cands:
        return _mutant(MUTS["F2"], share, skipped="таблиц нет")
    repl, sites = {}, []
    for t in pick(rng, cands, share):
        paras = []
        used: set[str] = set()
        for row in t.rows:
            inl: list[Inline] = []
            src: list[str] = []
            for c in row:
                if c.inlines:
                    inl += [*copy.deepcopy(c.inlines), Text(" ")]
                src += c.sources
            if inl:
                paras.append(Para(_strip(inl), src))
                used.update(src)
        rest = [s for s in t.sources if s not in used]
        if not paras:
            continue
        paras[0].sources = rest + paras[0].sources
        repl[id(t)] = paras
        sites.append(Site("F2", page_of(t.sources), f"таблица, рядов {len(t.rows)}"))
    replace_blocks(book, repl)
    return _mutant(MUTS["F2"], share, sites=sites, book=book)


def m_f3(base: Base, rng: random.Random, share: float) -> Mutant:
    """F3: таблица разорвана — ряд с многострочными ячейками разрезан по строкам вёрстки
    (как сетка `find_tables`, поделившая ряд)."""
    book = copy.deepcopy(base.book)
    cell = base.asm.built.cell  # type: ignore[attr-defined]
    cands = [
        t for t in _blocks_of(book, Table) if any(len(c.sources) >= 2 for r in t.rows for c in r)
    ]
    if not cands or cell is None:
        return _mutant(MUTS["F3"], share, skipped="таблиц с многострочными ячейками нет")
    sites = []
    for t in pick(rng, cands, share):
        rows: list[list[Cell]] = []
        n = 0
        for r in t.rows:
            if not any(len(c.sources) >= 2 for c in r):
                rows.append(r)
                continue
            a, b = [], []
            for c in r:
                if len(c.sources) >= 2:
                    k = len(c.sources) // 2
                    a.append(Cell(cell(c.sources[:k]), c.header, c.colspan, 1, c.sources[:k]))
                    b.append(Cell(cell(c.sources[k:]), c.header, c.colspan, 1, c.sources[k:]))
                else:
                    a.append(c)
                    b.append(Cell([], c.header, c.colspan, 1, []))
            rows += [a, b]
            n += 1
        t.rows = rows
        sites.append(Site("F3", page_of(t.sources), f"таблица, разрезано рядов {n}"))
    return _mutant(
        MUTS["F3"], share, sites=sites, book=book, expect={DETECTOR: {"targets": len(sites)}}
    )


def m_b1(base: Base, rng: random.Random, share: float) -> Mutant:
    """B1: обычный текст стал врезкой (1–3 абзаца подряд — cite)."""
    book = copy.deepcopy(base.book)
    cands = []
    for _, lst in content_lists(book):
        for i, b in enumerate(lst):
            if isinstance(b, Para) and b.sources and not b.subtitle:
                run = [b]
                for x in lst[i + 1 : i + 3]:
                    if not isinstance(x, Para) or x.subtitle:
                        break
                    run.append(x)
                cands.append(run)
    repl, sites = {}, []
    for run in pick(rng, cands, share):
        if any(id(p) in repl for p in run):
            continue
        repl[id(run[0])] = [Cite(run, sources=[])]
        for p in run[1:]:
            repl[id(p)] = []
        sites.append(Site("B1", page_of(run[0].sources), f"врезка из {len(run)} абзацев"))
    replace_blocks(book, repl)
    return _mutant(MUTS["B1"], share, sites=sites, book=book)


# --- каталог мутаций ---------------------------------------------------------------------------

_PROV = ("происхождение", "покрытие слов")
# свидетели (этап 20, шаг 4)
_IMG, _FRAG = "сверка с картинкой", "обрывки"
_T3 = ("символы", _IMG)
_T5 = ("колонтитулы", "колонтитулы без разметки")
MUTS: dict[str, Mutation] = {
    m.name: m
    for m in [
        Mutation("P1", "P1", "book", ("форма абзацев",), m_p1, "абзац разорван посреди фразы"),
        Mutation("P2", "P2", "book", ("форма абзацев", _FRAG), m_p2, "абзацы построчно"),
        Mutation("P3", "P3", "book", ("форма абзацев",), m_p3, "короткий абзац вклеен в фразу"),
        Mutation("P4", "P4", "book", ("форма абзацев",), m_p4, "перенос не склеен «ab- cd»"),
        Mutation("T1", "T1", "book", _PROV, m_t1, "последняя строка абзаца потеряна"),
        Mutation("T1", "T1-rule", "book", _PROV, m_t1_rule, "строка выброшена правилом"),
        Mutation("T1", "T1-figure", "book", _PROV, m_t1_figure, "строка ушла в рисунок"),
        Mutation("T2", "T2", "book", (*_PROV, "лишний текст"), m_t2, "абзац задвоен"),
        Mutation("T2", "T2-model", "book", ("лишний текст",), m_t2_model, "дописана фраза"),
        Mutation("T3", "T3-pua", "ir", _T3, m_t3_pua, "цифры → U+F630… в текстовом слое"),
        Mutation("T3", "T3-ocr", "ir", _T3, m_t3_ocr, "буквы плохого OCR в текстовом слое"),
        Mutation(
            "T3",
            "T3-book",
            "book",
            _PROV,
            m_t3_book,
            "контроль: порча после извлечения",
            control=True,
        ),
        Mutation("T4", "T4", "book", (), m_t4, "соседние абзацы переставлены"),
        Mutation("T5", "T5-known", "ir", _T5, m_t5_known, "колонтитул узнан не везде"),
        Mutation("T5", "T5-unknown", "ir", _T5, m_t5_unknown, "адрес не узнан"),
        Mutation("N1", "N1", "book", ("сноски",), m_n1, "сноска — абзац, метка — цифра"),
        Mutation("N2", "N2", "book", ("сноски",), m_n2, "примечания — раздел в конце"),
        Mutation("S1", "S1", "book", ("структура",), m_s1, "заголовок снят"),
        Mutation("S2", "S2", "book", ("структура",), m_s2, "короткая строка — заголовок"),
        Mutation("S3", "S3", "book", ("структура",), m_s3, "раздел вложен в предыдущий"),
        Mutation("S4", "S4", "book", ("структура",), m_s4, "начало раздела — в предыдущем"),
        Mutation("S5", "S5", "book", ("структура",), m_s5, "заголовок обрезан"),
        Mutation("F1", "F1", "book", (_FRAG,), m_f1, "рисунок → надписи абзацами"),
        Mutation("F1", "F1-raster", "book", (), m_f1_raster, "рисунок пропал"),
        Mutation("F2", "F2", "book", (), m_f2, "таблица → абзацы по рядам"),
        Mutation("F3", "F3", "book", (DETECTOR,), m_f3, "ряды таблицы разрезаны"),
        Mutation("B1", "B1", "book", ("виды блоков",), m_b1, "обычный текст — врезка"),
        Mutation(
            "D1", "D1", "ir", ("распознавание", _IMG, _FRAG), m_d1, "чужой OCR-слой: буквы и строки"
        ),
    ]
}


# --- оценка -----------------------------------------------------------------------------------


def _numbers(c: checks.Check) -> dict:
    """Цифры проверки плюс счётчики, которые мутация меняет предсказуемо: доля оборванных
    абзацев зависит и от знаменателя (обрывки добавляют абзацы), их число — нет."""
    n = dict(c.numbers)
    if "expected" in n and "matched" in n:
        n["missing"] = n["expected"] - n["matched"]
    if "broken" in n and "paras" in n:
        n["broken_n"] = round(n["broken"] * n["paras"])
    return n


def judge(base: checks.Report, mut: checks.Report, expect: dict, own: tuple[str, ...]) -> dict:
    """Какие проверки указали на беду: статус хуже исходного или (уже ⚠️/❌) цифра выросла
    хотя бы на половину ожидаемого."""
    before = {c.name: c for c in base.checks}
    reacted = []
    for c in mut.checks:
        if c.name in checks.ADVISORY:
            continue
        b = before.get(c.name)
        if RANK[c.status] > (RANK[b.status] if b else 0):
            reacted.append({"check": c.name, "status": c.status, "how": "статус"})
            continue
        if c.status == checks.OK or b is None:
            continue
        bn, mn = _numbers(b), _numbers(c)
        for key, exp in expect.get(c.name, {}).items():
            if exp <= 0 or bn.get(key) is None or mn.get(key) is None:
                continue
            delta = bn[key] - mn[key] if key == "coverage" else mn[key] - bn[key]
            if delta >= 0.5 * exp:
                reacted.append({"check": c.name, "status": c.status, "how": f"{key} +{delta:g}"})
                break
    names = {r["check"] for r in reacted}
    return {
        "caught": bool(reacted),
        "own": bool(names & set(own)),
        "other": sorted(names - set(own)),
        "reacted": reacted,
    }


def run_mutant(base: Base, m: Mutation, share: float, save: Path | None = None) -> dict:
    from pdf2fb2.pipeline import assemble

    rng = random.Random(f"{base.pdf.stem}:{m.name}:{share}")
    t0 = time.monotonic()
    mut = m.fn(base, rng, share)
    row: dict = {"cls": m.cls, "mutation": m.name, "level": m.level, "share": share}
    if mut.skipped or not mut.sites:
        row["skipped"] = mut.skipped or "мест для мутации нет"
        return row
    fb2 = None
    if save is not None:
        fb2 = save / f"{base.pdf.stem}.{m.name}.{share:g}.fb2"
    if mut.doc is not None:  # ошибка извлечения: книга собирается заново из испорченного IR
        asm = assemble(mut.doc, base.pdf)
        if mut.after is not None:
            mut.after(asm.built.book, mut.doc)  # type: ignore[attr-defined]
        rep = report_for(base, mut.doc, asm, asm.built.book, fb2=fb2)  # type: ignore[attr-defined]
    else:
        assert mut.book is not None
        rep = report_for(base, base.doc, base.asm, mut.book, mut.dropped, fb2=fb2)
    verdict = judge(base.report, rep, mut.expect, m.own)  # type: ignore[arg-type]
    row.update(sites=len(mut.sites), **verdict, seconds=round(time.monotonic() - t0, 1))
    row["expect"] = mut.expect
    before = {c.name: c for c in base.report.checks}  # type: ignore[union-attr]
    row["checks"] = {  # что изменилось: чтобы переоценить без повторного прогона
        c.name: {
            "base": [before[c.name].status, before[c.name].numbers],
            "mut": [c.status, c.numbers],
        }
        for c in rep.checks
        if c.name in before
        and (c.status != before[c.name].status or c.numbers != before[c.name].numbers)
    }
    row["places"] = [asdict(s) for s in mut.sites[:30]]
    if save is not None:
        meta = {
            "book": base.pdf.stem,
            "mutation": m.name,
            "class": m.cls,
            "share": share,
            "note": m.note,
            "sites": [asdict(s) for s in mut.sites],
            "report": rep.markdown(),
            **verdict,
        }
        fb2.with_suffix(".json").write_text(  # type: ignore[union-attr]
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return row


def run_book(
    pdf: Path,
    work: Path,
    names: list[str] | None = None,
    shares: tuple[float, ...] = SHARES,
    save: Path | None = None,
    log: Callable[[str], None] = print,
) -> dict:
    t0 = time.monotonic()
    base = load_base(pdf, work)
    assert base.report is not None
    out: dict = {
        "name": pdf.stem,
        "pdf": str(pdf),
        "base": {c.name: c.status for c in base.report.checks},
        "base_seconds": round(time.monotonic() - t0, 1),
        "mutants": [],
    }
    for name in names or list(MUTS):
        m = MUTS[name]
        for share in shares:
            try:
                row = run_mutant(base, m, share, save)
            except Exception as e:  # noqa: BLE001 — мутация упала, остальные идут дальше
                row = {"cls": m.cls, "mutation": name, "share": share, "error": f"{e!r}"}
            out["mutants"].append(row)
            mark = (
                "пропуск" if "skipped" in row else "ошибка" if "error" in row
                else ("поймано" if row["caught"] else "НЕ поймано")
            )  # fmt: skip
            got = ", ".join(f"{r['check']} ({r['how']})" for r in row.get("reacted", []))
            log(f"  {name} {share:g}: {mark} {got}")
    return out


def summarize(books: list[dict]) -> dict:
    """Полнота по мутациям и классам: доля пойманных (и пойманных своей проверкой)."""
    by_mut: dict[str, dict] = {}
    for b in books:
        for r in b["mutants"]:
            if "caught" not in r:
                continue
            k = r["mutation"]
            s = by_mut.setdefault(
                k,
                {"cls": r["cls"], "runs": 0, "caught": 0, "own": 0, "masked": 0, "by_share": {},
                 "checks": {}},
            )  # fmt: skip
            s["runs"] += 1
            s["caught"] += r["caught"]
            s["own"] += r["own"]
            # поймано только ростом цифры у проверки, которая и так была ⚠️/❌
            s["masked"] += r["caught"] and all(x["how"] != "статус" for x in r["reacted"])
            sh = s["by_share"].setdefault(f"{r['share']:g}", [0, 0])
            sh[0] += r["caught"]
            sh[1] += 1
            for x in r["reacted"]:
                s["checks"][x["check"]] = s["checks"].get(x["check"], 0) + 1
    by_cls: dict[str, dict] = {}
    for k, s in by_mut.items():
        if k in MUTS and MUTS[k].control:
            continue
        c = by_cls.setdefault(s["cls"], {"runs": 0, "caught": 0, "own": 0, "masked": 0})
        for f in ("runs", "caught", "own", "masked"):
            c[f] += s[f]
    for d in (*by_mut.values(), *by_cls.values()):
        d["recall"] = round(d["caught"] / d["runs"], 3) if d["runs"] else None
        d["recall_own"] = round(d["own"] / d["runs"], 3) if d["runs"] else None
    return {"mutations": by_mut, "classes": by_cls}


def table(summary: dict, shares: tuple[float, ...] = SHARES) -> str:
    """Итог по мутациям: доля пойманных на каждой интенсивности, кем."""
    head = " | ".join(f"{s:.0%}" for s in shares)
    out = [
        f"| мутация | класс | {head} | полнота | своей проверкой | на фоне ⚠️ | кто ловит |",
        "|---|---|" + "---|" * len(shares) + "---|---|---|---|",
    ]
    for name, s in summary["mutations"].items():
        cells = []
        for sh in shares:
            c = s["by_share"].get(f"{sh:g}")
            cells.append(f"{c[0]}/{c[1]}" if c else "—")
        who = ", ".join(f"{k} ×{v}" for k, v in sorted(s["checks"].items(), key=lambda x: -x[1]))
        note = MUTS[name].note if name in MUTS else ""
        out.append(
            f"| {name} ({note}) | {s['cls']} | {' | '.join(cells)} | {s['recall']:.0%}"
            f" | {s['recall_own']:.0%} | {s['masked']} | {who or '—'} |"
        )
    return "\n".join(out)


def run(
    pdfs: list[Path],
    work: Path,
    names: list[str] | None = None,
    shares: tuple[float, ...] = SHARES,
    save: Path | None = None,
    log: Callable[[str], None] = print,
    jobs: int = 1,
) -> dict:
    """Книги по очереди или `jobs` процессов сразу (сборка однопоточная; память — до
    нескольких ГБ на большую книгу)."""
    from pdf2fb2_lab.bench import revision

    books: list[dict] = []
    if jobs <= 1:
        for i, pdf in enumerate(pdfs, 1):
            log(f"[{i}/{len(pdfs)}] {pdf.name}")
            books.append(run_book(pdf, work, names, shares, save, log))
    else:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(jobs) as ex:
            futs = [
                ex.submit(run_book, pdf, work, names, shares, save, _Log(pdf.stem[:24]))
                for pdf in pdfs
            ]
            books = [f.result() for f in futs]
    return {
        "time": datetime.now().isoformat(timespec="seconds"),
        "revision": revision(),
        "shares": list(shares),
        "books": books,
        "summary": summarize(books),
    }


class _Log:
    """Журнал дочернего процесса: строки с именем книги."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __call__(self, msg: str) -> None:
        print(f"[{self.name}] {msg.strip()}", flush=True)


def save_result(result: dict, runs: Path = RUNS) -> Path:
    runs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    path = runs / f"{stamp}-{result['revision']}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def _ctl(name: str) -> str:
    return " (контроль)" if name in MUTS and MUTS[name].control else ""


def update_catalog(result: dict, path: Path | None = None) -> int:
    """Записать измеренную полноту в каталог дефектов: строка `measured = {…}` после
    `caught` каждого измеренного класса (прежняя заменяется). Возвращает число классов."""
    from pdf2fb2_lab.defects import CATALOG

    path = path or CATALOG
    by_cls = result["summary"]["classes"]
    muts = result["summary"]["mutations"]
    date, rev = result["time"][:10], result["revision"]
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    cur, n = None, 0
    for ln in lines:
        m = re.match(r'id = "(\w+)"', ln)
        if m:
            cur = m.group(1)
        if ln.startswith("measured = "):
            continue
        out.append(ln)
        if ln.startswith("caught = ") and cur in by_cls and by_cls[cur]["runs"]:
            c = by_cls[cur]
            how = "; ".join(
                f"{k}{_ctl(k)} {s['caught']}/{s['runs']}"
                for k, s in muts.items()
                if s["cls"] == cur
            )
            out.append(
                f"measured = {{ recall = {c['recall']}, own = {c['recall_own']},"
                f' masked = {c["masked"]}, runs = {c["runs"]}, by = "{how}", date = "{date}",'
                f' rev = "{rev}" }}'
            )
            n += 1
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return n


__all__ = ["MUTS", "Mutant", "Mutation", "Site", "judge", "load_base", "run"]
