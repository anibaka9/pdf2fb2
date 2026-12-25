"""Этап 8: вычитка. Модель не переписывает текст — она отвечает на узкие вопросы, а правки
применяет код. Сейчас два вида вопросов:

- абзац оборван посреди предложения: склеить со следующим? Если следующий начинается со
  строчной — склеиваем без модели; спрашиваем только спорные (заглавная, цифра, кавычка);
- перенос склеен наугад (слитного слова нет в документе): «альтер-нативы» → «альтернативы»
  или «мир-системы» → дефис оставить? Решение одно на пару частей, применяется ко всем
  её вхождениям (раз слитной формы в документе нет, все её вхождения — от таких переносов).

Текст при этом не меняется (кроме дефиса), поэтому проверки полноты остаются в силе.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from pdf2fb2.llm.client import BudgetExceeded, Client, LLMError
from pdf2fb2.model.book import (
    Book,
    Cite,
    Image,
    Inline,
    Para,
    Section,
    Styled,
    Table,
    Text,
    inline_text,
)
from pdf2fb2.model.ir import Tick

BATCH = 60  # вопросов в одном вызове
CONTEXT = 160  # знаков контекста с каждой стороны


@dataclass
class Result:
    stats: Counter[str] = field(default_factory=Counter)
    cost: float = 0.0
    errors: list[str] = field(default_factory=list)


# --- склейка абзацев ---------------------------------------------------------------


def _is_code(p: Para) -> bool:
    return len(p.inlines) == 1 and isinstance(p.inlines[0], Styled) and p.inlines[0].style == "code"


def _broken(p: Para) -> bool:
    t = inline_text(p.inlines).rstrip()
    return bool(t) and (t[-1].isalpha() or t[-1] in ",-–(") and not p.subtitle and not _is_code(p)


def _is_header(p: Para) -> bool:
    """Шапка врезки — абзац жирным целиком («The Aztec Predict the Coming of the Spanish»)."""
    return (
        len(p.inlines) == 1 and isinstance(p.inlines[0], Styled) and p.inlines[0].style == "strong"
    )


def _pairs(book: Book) -> list[tuple[list, int]]:
    """(список содержимого секции, индекс абзаца A), где A оборван, а следующий B — абзац."""
    out: list[tuple[list, int]] = []

    def walk(s: Section | Cite) -> None:
        c = s.content if isinstance(s, Section) else s.paras
        for i, b in enumerate(c):
            if isinstance(b, Section | Cite):
                # врезка (этап 17): её строки рвёт «короткая строка» так же, как в потоке
                walk(b)
            elif (
                isinstance(b, Para)
                and i + 1 < len(c)
                and isinstance(c[i + 1], Para)
                and _broken(b)
                and not (isinstance(s, Cite) and i == 0 and _is_header(b))
                and not c[i + 1].subtitle
                and not _is_code(c[i + 1])
            ):
                out.append((c, i))

    for s in book.sections:
        walk(s)
    return out


def _lift_images(book: Book) -> int:
    """Рисунок или таблица, вставшие посреди абзаца (абзац перешёл на страницу или в колонку,
    где вверху рисунок, или обтекает его), — за конец абзаца: A «…пре-» [рис.] B «образовании…»
    → A B [рис.].
    Формулу переносим, только если она разрезала слово: «получаем [формула] где…» — так и надо."""
    moved = 0

    def walk(s: Section) -> None:
        nonlocal moved
        c = s.content
        i = 0
        while i < len(c):
            b = c[i]
            if isinstance(b, Section):
                walk(b)
            elif isinstance(b, Para) and _broken(b):
                j = i + 1
                while j < len(c) and isinstance(c[j], (Image, Table)):
                    j += 1
                nxt = c[j] if j < len(c) else None
                if (
                    j > i + 1
                    and isinstance(nxt, Para)
                    and not nxt.subtitle
                    and not _is_code(nxt)
                    and inline_text(nxt.inlines).lstrip()[:1].islower()
                ):
                    imgs = c[i + 1 : j]
                    cut_word = inline_text(b.inlines).rstrip().endswith("-")
                    if cut_word or not any(getattr(x, "formula", False) for x in imgs):
                        c[i + 1 : j + 1] = [nxt, *imgs]
                        moved += len(imgs)
            i += 1

    for sec in book.sections:
        walk(sec)
    return moved


def _merge_paras(a: Para, b: Para) -> Para:
    ta, tb = inline_text(a.inlines).rstrip(), inline_text(b.inlines).lstrip()
    joiner = "" if ta.endswith("-") and tb[:1].islower() else " "
    inl: list[Inline] = list(a.inlines)
    # хвостовые пробелы A и головные B — внутри Text
    _strip_edge(inl, last=True)
    head = list(b.inlines)
    _strip_edge(head, last=False)
    if joiner == "" and ta.endswith("-"):
        _drop_trailing_hyphen(inl)
    return Para(inl + ([Text(joiner)] if joiner else []) + head, a.sources + b.sources)


def _strip_edge(inl: list[Inline], last: bool) -> None:
    for x in reversed(inl) if last else inl:
        if isinstance(x, Text):
            x.text = x.text.rstrip() if last else x.text.lstrip()
            return
        if isinstance(x, Styled):
            _strip_edge(x.children, last)
            return
        return


def _drop_trailing_hyphen(inl: list[Inline]) -> None:
    for x in reversed(inl):
        if isinstance(x, Text):
            x.text = x.text[:-1] if x.text.endswith("-") else x.text
            return
        if isinstance(x, Styled):
            _drop_trailing_hyphen(x.children)
            return
        return


# --- переносы -------------------------------------------------------------------------


def _replace_word(book: Book, old: str, new: str) -> int:
    pat = re.compile(rf"(?<![^\W\d_]){re.escape(old)}(?![^\W\d_])")
    n = 0

    def inl(xs: list[Inline]) -> None:
        nonlocal n
        for x in xs:
            if isinstance(x, Text):
                x.text, k = pat.subn(new, x.text)
                n += k
            elif isinstance(x, Styled):
                inl(x.children)

    def walk(s: Section) -> None:
        for p in s.title:
            inl(p.inlines)
        for b in s.content:
            if isinstance(b, Section):
                walk(b)
            elif isinstance(b, Para):
                inl(b.inlines)
            elif isinstance(b, Cite):
                for p in b.paras + b.author:
                    inl(p.inlines)

    for s in book.sections:
        walk(s)
    for note in book.notes:
        for b in note.content:
            if isinstance(b, Para):
                inl(b.inlines)
    return n


# --- модель ---------------------------------------------------------------------------

SYSTEM = (
    "Ты — корректор вёрстки книги, извлечённой из PDF. Ты не переписываешь текст, а отвечаешь "
    "на вопросы. Отвечай только JSON."
)

PROMPT_MERGE = """Текст книги разбит на абзацы автоматически, и иногда одно предложение
разорвано на два абзаца (граница страницы или колонки, сноска, рисунок между ними).
Для каждого вопроса дан конец абзаца A и начало следующего абзаца B. Ответь, продолжает
ли B то же предложение/абзац, что A (merge=true), или B — новый абзац, заголовок,
пункт списка, подпись, элемент таблицы (merge=false).

Верни JSON: {{"answers": [{{"id": <номер>, "merge": true|false}}, ...]}} — по ответу на каждый
вопрос.

{items}"""

PROMPT_HYPHEN = """При вёрстке слово было перенесено: «{{до}}-» в конце строки, «{{после}}» в
начале следующей. Нужно решить, это перенос внутри обычного слова (дефис убрать: «альтер-» +
«нативы» → «альтернативы») или настоящий дефис составного слова (оставить: «мир-» +
«системы» → «мир-системы», «из-» + «за», «well-» + «known»). Язык книги: {lang}.

Верни JSON: {{"answers": [{{"id": <номер>, "hyphen": true|false}}, ...]}}, где hyphen=true —
дефис настоящий, оставить.

{items}"""


def _ask(client: Client, prompt: str, res: Result, key: str) -> dict[int, bool]:
    try:
        r = client.chat("proofread", prompt, system=SYSTEM)
        res.cost += r.cost
        res.stats["llm_calls"] += 0 if r.cached else 1
        data = r.json()
        out: dict[int, bool] = {}
        for a in data.get("answers", []):  # type: ignore[union-attr]
            if isinstance(a, dict) and "id" in a and key in a:
                out[int(a["id"])] = bool(a[key])
        return out
    except BudgetExceeded:
        raise
    except (LLMError, ValueError, TypeError) as e:
        res.errors.append(f"{key}: {e}")
        return {}


def proofread(
    book: Book, hyphen_guesses: Counter, client: Client | None, progress: Tick | None = None
) -> Result:
    res = Result()
    res.stats["images_lifted"] += _lift_images(book)
    # 1) склейка абзацев: справа налево, чтобы индексы не съезжали
    pairs = _pairs(book)
    ask: list[tuple[list, int]] = []
    for c, i in pairs:
        tb = inline_text(c[i + 1].inlines).lstrip()
        if tb[:1].islower():
            res.stats["merge_auto"] += 1
        else:
            ask.append((c, i))
    pairs_h = sorted(hyphen_guesses)
    # прогресс — по вызовам модели: пачки вопросов о склейке, затем о переносах
    calls = 0
    total = (-(-len(ask) // BATCH) + -(-len(pairs_h) // (BATCH * 2))) if client else 0

    def tick() -> None:
        nonlocal calls
        calls += 1
        if progress:
            progress(calls, total)

    decide: dict[int, bool] = {}
    if client is not None and ask:
        for start in range(0, len(ask), BATCH):
            chunk = ask[start : start + BATCH]
            items = "\n\n".join(
                f"Вопрос {start + k}:\nA: …{inline_text(c[i].inlines).strip()[-CONTEXT:]}\n"
                f"B: {inline_text(c[i + 1].inlines).strip()[:CONTEXT]}…"
                for k, (c, i) in enumerate(chunk)
            )
            decide.update(_ask(client, PROMPT_MERGE.format(items=items), res, "merge"))
            tick()
    todo = [(c, i) for c, i in pairs if inline_text(c[i + 1].inlines).lstrip()[:1].islower()]
    for k, (c, i) in enumerate(ask):
        if decide.get(k):
            todo.append((c, i))
            res.stats["merge_llm"] += 1
        elif k in decide:
            res.stats["merge_llm_no"] += 1
        else:
            res.stats["merge_unanswered"] += 1
    # применяем: в каждом списке — по убыванию индекса; цепочки A+B+C склеиваются по очереди
    by_list: dict[int, tuple[list, list[int]]] = {}
    for c, i in todo:
        by_list.setdefault(id(c), (c, []))[1].append(i)
    for c, idx in by_list.values():
        for i in sorted(idx, reverse=True):
            c[i : i + 2] = [_merge_paras(c[i], c[i + 1])]

    # 2) переносы наугад
    if client is not None and pairs_h:
        lang = book.lang
        for start in range(0, len(pairs_h), BATCH * 2):
            chunk = pairs_h[start : start + BATCH * 2]
            items = "\n".join(f"{start + k}: «{a}-» + «{b}»" for k, (a, b) in enumerate(chunk))
            ans = _ask(client, PROMPT_HYPHEN.format(lang=lang, items=items), res, "hyphen")
            tick()
            for k, (a, b) in enumerate(chunk):
                if ans.get(start + k):
                    n = _replace_word(book, a + b, f"{a}-{b}")
                    res.stats["hyphen_restored"] += 1
                    res.stats["hyphen_restored_places"] += n
                elif start + k in ans:
                    res.stats["hyphen_confirmed_join"] += 1
    return res
