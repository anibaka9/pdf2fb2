"""Этап 17, заголовки: модель смотрит на скелет книги целиком и правит его.

Правила (`headings.py`) строят структуру по одному источнику — закладкам, печатному
оглавлению или оформлению. Чего в источнике нет (подразделы главы, «Сведения об авторах»,
«References» статьи), того нет и в книге, а проверка «структура» сверяет с тем же
источником и даёт ✅. Здесь:

1. **Код** даёт скелет (заголовки со страницей и объёмом) и кандидатов — выделенные строки,
   которые правила заголовками не сделали: нумерация «3.1.», жирный, капс, крупнее
   основного кегля, отдельная короткая строка с номером; не ячейка таблицы, не подпись,
   не пункт списка.
2. **Модель** (один вызов, `[stages.structure]`) возвращает правки по схеме: добавить
   заголовок (id строки, её текст, уровень), снять заголовок, сменить уровень.
3. **Код** применяет только проверяемое: строка есть среди кандидатов, текст совпадает,
   уровень не прыгает через ступень, заголовок не режет абзац. Остальное — с причиной
   в отчёт. Текст книги не меняется: правка лишь решает, абзац это или заголовок.

Проверка «структура» после правок сверяет книгу с источником **плюс** добавленные модель
заголовки, минус снятые (они перечислены в отчёте).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from pdf2fb2.build import _NOTES_TITLE
from pdf2fb2.extract import BODY, Doc, Line
from pdf2fb2.headings import (
    Ctx,
    Entry,
    Found,
    Heading,
    _bold,
    _caps,
    _in_region,
    _number,
    _rows,
    norm,
    styled_groups,
)
from pdf2fb2.llm import BudgetExceeded, Client, LLMError

STAGE = "structure"
MAX_CANDIDATES = 400  # кандидатов в одном запросе (по приоритету)
MAX_NODES = 700  # заголовков скелета в запросе
REPEAT = 8  # строка одного вида (без цифр) встречается чаще — показываем 2 образца
MAX_LEVEL = 6

# пункт списка: «1)», «а)», маркер; «1.» — если следом идёт «2.» (см. `_list_items`)
_LIST = re.compile(r"^\s*(?:\d{1,2}\)|[a-zа-я]\)|[•▪◦●■–—\-*])\s", re.I)
_NUM_DOT = re.compile(r"^\s*(\d{1,2})\.\s")


@dataclass
class Candidate:
    id: str  # id первой строки
    lines: list[Line]
    text: str
    marks: list[str]
    after: str  # начало следующей строки — видно, заголовок это или начало абзаца
    score: int
    similar: int = 0  # похожих строк в книге (если много — показаны только образцы)
    # непоказанные похожие строки: решение по образцу применяется и к ним
    members: list[Candidate] = field(default_factory=list)

    @property
    def page(self) -> int:
        return self.lines[0].page


@dataclass
class Node:
    """Заголовок скелета."""

    key: str  # h1, h2… — так модель на него ссылается
    heading: Heading
    chars: int = 0  # знаков текста до следующего заголовка

    @property
    def title(self) -> str:
        if self.heading.lines:
            return " ".join(ln.text.strip() for ln in self.heading.lines)
        return self.heading.title

    @property
    def page(self) -> int:
        return self.heading.lines[0].page if self.heading.lines else self.heading.page


@dataclass
class Result:
    called: bool = False
    candidates: int = 0  # всего кандидатов
    shown: int = 0  # показано модели
    added: list[str] = field(default_factory=list)
    added_count: int = 0  # с похожими строками
    removed: list[str] = field(default_factory=list)
    joined: list[str] = field(default_factory=list)  # склеен со следующим
    # заголовок получил настоящую строку: пункт источника нашёлся в тексте или переехал
    matched: list[str] = field(default_factory=list)
    relevelled: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    cost: float = 0.0
    error: str = ""

    def summary(self) -> str:
        if not self.called:
            return self.error or f"без модели: кандидатов в заголовки {self.candidates}"
        found = f", перенесено на настоящую строку {len(self.matched)}" if self.matched else ""
        return (
            f"кандидатов {self.candidates} (модели показано {self.shown}); добавлено"
            f" {self.added_count}, снято {len(self.removed)}, склеено {len(self.joined)},"
            f" уровень изменён у"
            f" {len(self.relevelled)}{found}, отклонено {len(self.rejected)}; ${self.cost:.4f}"
        )


# --- положение в потоке ---------------------------------------------------------------


def _pos(h: Heading) -> tuple[int, float]:
    if h.lines:
        return (h.lines[0].page, h.lines[0].bbox[1])
    return (h.page, h.y)


def _headings(found: Found) -> list[Heading]:
    hs = {id(h): h for h in found.by_line.values()}
    for lst in found.synthetic.values():
        for h in lst:
            hs[id(h)] = h
    return list(hs.values())


def skeleton(doc: Doc, by_page: dict[int, list[Line]], found: Found) -> list[Node]:
    """Заголовки в порядке книги и объём текста под каждым (до следующего заголовка).
    Порядок — как в сборке: по строкам страницы, заголовки без строк — по высоте."""
    nodes: list[Node] = []
    seen: dict[int, Node] = {}
    cur: Node | None = None

    def enter(h: Heading) -> None:
        nonlocal cur
        if id(h) not in seen:
            seen[id(h)] = Node(f"h{len(nodes) + 1}", h)
            nodes.append(seen[id(h)])
        cur = seen[id(h)]

    for p in range(len(doc.pages)):
        synth = sorted(found.synthetic.get(p, []), key=lambda h: h.y)
        for ln in by_page.get(p, []):
            if ln.role != BODY or ln.id in found.dropped:
                continue
            while synth and synth[0].y <= ln.bbox[1]:
                enter(synth.pop(0))
            h = found.by_line.get(ln.id)
            if h is not None:
                enter(h)
            elif cur is not None:
                cur.chars += len(ln.text.strip())
        for h in synth:
            enter(h)
    return nodes


# --- кандидаты ------------------------------------------------------------------------


def _shape(t: str) -> str:
    """Вид строки без цифр: «Упражнение 1.1 (решение…)» и «Упражнение 2.3 (…)» — одно."""
    return re.sub(r"[\divxlcdm]+(?:\.\d+)*", "#", norm(t)) if t else ""


def candidates(
    doc: Doc, by_page: dict[int, list[Line]], found: Found, body_size: float
) -> list[Candidate]:
    """Строки, похожие на заголовок, которых правила заголовком не сделали."""
    ctx = Ctx(doc, by_page, body_size, skip_pages=set(found.toc_pages))
    skip = set(found.by_line) | set(found.dropped)
    groups = [[ln for r in g for ln in r.lines] for g in styled_groups(ctx, skip, True)]
    styled_ids = {ln.id for g in groups for ln in g}
    groups += _plain_lines(ctx, skip | styled_ids)
    flow: dict[int, list[Line]] = {}
    for p, lines in by_page.items():
        flow[p] = [ln for ln in lines if ln.role == BODY and ln.id not in found.dropped]
    index = {ln.id: (p, i) for p, lines in flow.items() for i, ln in enumerate(lines)}
    listed = _list_items(flow)
    taken: set[str] = set()
    out: list[Candidate] = []
    for g in sorted(groups, key=lambda g: (g[0].page, index.get(g[0].id, (0, 0))[1])):
        if g[0].id in taken or g[0].id not in index:
            continue
        p, i0 = index[g[0].id]
        i = index[g[-1].id][1]
        # заголовок в две-три строки, вторая — со строчной или другим начертанием
        # («2. Общая характеристика … раннего» + «государства»): той же гарнитуры, вплотную
        while len(g) < 4 and i + 1 < len(flow[p]):
            nx = flow[p][i + 1]
            if nx.id in skip or not _continues(g[-1], nx):
                break
            g = [*g, nx]
            i += 1
        text = " ".join(ln.text.strip() for ln in g).replace("\u00ad", "")
        if len(text) > 160 or not re.search(r"[^\W\d_]{2}", text):
            continue
        if _LIST.match(text) or g[0].id in listed or _NOTES_TITLE.match(text.strip()):
            continue  # пункт списка; «Примечания» — блок концевых сносок, его собирает сборка
        nxt = flow[p][i + 1] if i + 1 < len(flow[p]) else None
        after = nxt.text.strip() if nxt is not None else ""
        # жирное начало абзаца, которое продолжается строчной («…, а с» / «очень разных»)
        if after[:1].islower() and not re.search(r"[.!?:…»\"”)]$", text):
            continue
        prev = flow[p][i0 - 1] if i0 > 0 else None
        if prev is not None and prev.text.rstrip().endswith(("-", ",", ";")):
            continue  # середина абзаца
        # хвост жирного абзаца: строка выше того же начертания, вплотную, а сама строка —
        # без номера и не капсом
        if prev is not None and _continues(prev, g[0]) and not _number(text) and not _caps(text):
            continue
        taken.update(ln.id for ln in g)
        marks: list[str] = []
        score = 0
        size = max(ln.size for ln in g)
        d = _number(text)
        if d:
            marks.append("номер " + text.split()[0])
            score += 2
        if size >= body_size + 0.4:
            marks.append(f"кегль {size:g} (текст {body_size:g})")
            score += 2
        if all(_bold(ln) for ln in g):
            marks.append("жирный")
            score += 1
        if _caps(text):
            marks.append("капс")
            score += 1
        if _in_region(g[0], doc.pages[g[0].page].layout, ("section-header", "title")):
            marks.append("разметка: заголовок")
            score += 1
        if not marks:
            marks.append("отдельная строка")
        out.append(Candidate(g[0].id, g, text, marks, after[:60], score))
    # частые строки одного вида (шапки упражнений, «Решение») — два образца и счёт, если
    # иначе кандидаты не помещаются в запрос (образец решает за всех, а в контексте
    # каждый случай модель видит лучше)
    shapes = Counter(_shape(c.text) for c in out)
    kept: list[Candidate] = []
    first: dict[str, Candidate] = {}
    shown: Counter[str] = Counter()
    for c in out:
        s = _shape(c.text)
        if shapes[s] > REPEAT and len(out) > MAX_CANDIDATES:
            c.similar = shapes[s]
            first.setdefault(s, c)
            shown[s] += 1
            if shown[s] > 2:
                first[s].members.append(c)
                continue
        kept.append(c)
    return kept


def _continues(a: Line, b: Line) -> bool:
    """Строка `b` продолжает `a` тем же оформлением: кегль, жирный или капс, вплотную ниже."""
    if abs(a.size - b.size) > 0.3 or b.bbox[1] < a.bbox[1]:
        return False
    if b.bbox[1] - a.bbox[3] > 0.8 * max(a.size, b.size):
        return False
    # тот же левый край или та же середина (заголовок по центру)
    left = abs(a.bbox[0] - b.bbox[0]) < 3
    mid = abs((a.bbox[0] + a.bbox[2]) - (b.bbox[0] + b.bbox[2])) < 6
    if not (left or mid):
        return False
    same_bold = _bold(a) and _bold(b)
    same_caps = _caps(a.text) and _caps(b.text)
    return (same_bold or same_caps) and not _NUM_DOT.match(b.text) and not _number(b.text)


def _list_items(flow: dict[int, list[Line]]) -> set[str]:
    """Строки «N. …», за которыми на той же или следующей странице, без строки другого
    номера между, идёт «N+1. …» с тем же отступом в пределах 12 строк — нумерованный список,
    а не разделы (у разделов между номерами — текст длиной в страницы)."""
    out: set[str] = set()
    seq = [ln for p in sorted(flow) for ln in flow[p]]
    for i, ln in enumerate(seq):
        m = _NUM_DOT.match(ln.text)
        if not m:
            continue
        n = int(m.group(1))
        for ln2 in seq[i + 1 : i + 13]:
            m2 = _NUM_DOT.match(ln2.text)
            if m2 and int(m2.group(1)) == n + 1 and abs(ln2.bbox[0] - ln.bbox[0]) < 3:
                out.add(ln.id)
                out.add(ln2.id)
                break
    return out


def _plain_lines(ctx: Ctx, skip: set[str]) -> list[list[Line]]:
    """Строки, которые `styled_groups` не берёт:
    - невыделенная короткая строка с номером раздела («3.1. Основная классификация»): одна
      в своём ряду, без точки или запятой в конце, следующая строка — с заглавной;
    - короткая жирная строка капсом мельче основного кегля («ЛИТЕРАТУРА», «ПРИМЕЧАНИЯ»
      к статье, набранные кеглем примечаний)."""
    out: list[list[Line]] = []
    for p in range(len(ctx.doc.pages)):
        if p in ctx.skip_pages or ctx.doc.pages[p].ocr:
            continue
        lines = [ln for ln in ctx.by_page.get(p, []) if ln.role == BODY]
        rows = _rows(lines)
        for k, r in enumerate(rows):
            t = r.text.strip()
            if any(ln.id in skip for ln in r.lines) or len(r.lines) > 1:
                continue
            layout = ctx.doc.pages[p].layout
            if _in_region(r.lines[0], layout, ("table", "picture", "caption", "formula")):
                continue
            nxt = rows[k + 1].text.strip() if k + 1 < len(rows) else ""
            small_caps = (
                _caps(t)
                and _bold(r.lines[0])
                and len(t) <= 60
                and ctx.body_size - 3 <= r.size < ctx.body_size
            )
            numbered = (
                bool(re.match(r"^\s*\d+(?:\.\d+)+\.?\s+[A-ZА-ЯЁ]", t))
                and len(t) <= 100
                and not re.search(r"[.,;:]$", t)
                and abs(r.size - ctx.body_size) <= 2
                and not nxt[:1].islower()
            )
            if small_caps or numbered:
                out.append(list(r.lines))
    return out


def _pick(cands: list[Candidate]) -> list[Candidate]:
    """Не больше MAX_CANDIDATES: самые «заголовочные», порядок книги сохраняется."""
    if len(cands) <= MAX_CANDIDATES:
        return cands
    ranked = sorted(range(len(cands)), key=lambda i: -cands[i].score)[:MAX_CANDIDATES]
    return [cands[i] for i in sorted(ranked)]


# --- запрос ---------------------------------------------------------------------------

SYSTEM = """Ты — редактор структуры книги для FB2. Текст книги извлечён кодом из PDF;
заголовки расставлены правилами по одному источнику (закладки PDF, печатное оглавление или
оформление) и бывают неполны. Ты видишь скелет книги (заголовки с уровнем, страницей PDF
и объёмом текста под ними) и кандидатов — выделенные строки, которые правила заголовками
не сделали. Твоя задача — поправить скелет так, как его сделал бы внимательный редактор."""

PROMPT = """Книга: {title}
Язык: {lang}. Страниц PDF: {pages}.
Источник глав: {why}.

СКЕЛЕТ (ключ | уровень | страница | знаков текста под заголовком | заголовок).
«нет в тексте» — заголовок взят из текста источника, строки в PDF не нашлось.
{skeleton}

КАНДИДАТЫ (id строки | страница | приметы | текст ⟶ начало следующей строки):
{candidates}

Что сделать:
1. add — кандидаты, которые на самом деле заголовки разделов или подразделов:
   нумерованные подразделы глав («3.1. …», «Раздел первый»), ненумерованные разделы внутри
   главы или статьи (короткая строка капсом или жирным над абзацем текста, таких несколько
   на главу), «Введение», «Заключение», «Выводы», «Литература», служебные разделы книги
   («Сведения об авторах», «List of contributors», «References», «Abstract»). Добавляй все
   такие разделы во всех главах, а не только в одной. Уровень — относительно скелета:
   подраздел на 1 глубже раздела, в котором стоит; «3.1» глубже «3»; заголовки одного вида —
   одного уровня; уровень не больше, чем у предыдущего заголовка книги + 1. «Похожих строк в
   книге N» — показаны два образца частой строки; решение по образцу код применит ко всем
   похожим строкам (на столько же глубже предыдущего заголовка).
   НЕ заголовки: пункты нумерованных списков, жирные начала абзацев («Во-первых…»,
   «1) Неполные аналоги», «Вариант классификации А.»), подписи рисунков и таблиц,
   «Таблица», «Примечания» к статье (если это концевые сноски), шапки упражнений, врезок
   и примеров, имена авторов и их места работы, название самой книги или статьи (оно уже
   в описании книги), колонтитулы, строки формул и кода. Повторяющиеся в каждой главе
   служебные шапки блоков («LEARNING OBJECTIVES», «Упражнение 2.3», «Пример») — тоже не
   заголовки.
2. join — заголовок скелета, разрезанный на два подряд (вторая строка того же
   заголовка стала отдельным заголовком: «ГЛАВА VIII. НЕЗВАНЫЙ» + «ГОСТЬ.»): укажи первый,
   код склеит его со следующим. Обрывки заголовка не снимай — склеивай.
3. remove — заголовки скелета, которые явно не заголовки (строка основного текста,
   пункт списка, подпись, дубль из оглавления). Снимай только при полной уверенности.
   Пункты закладок и печатного оглавления код не снимает: если такой заголовок стоит
   не на той строке, укажи в add настоящую строку с тем же текстом — код перенесёт его.
4. level — заголовки скелета с явно неверным уровнем.
Если править нечего — пустые списки.

Ответ — JSON:
{{"add": [{{"id": "p0086l020", "text": "начало текста кандидата", "level": 3}}],
 "join": [{{"heading": "h3"}}],
 "remove": [{{"heading": "h12", "why": "кратко"}}],
 "level": [{{"heading": "h7", "level": 2, "why": "кратко"}}]}}"""


def _k(n: int) -> str:
    return f"{n / 1000:.1f} тыс." if n >= 1000 else str(n)


def render_skeleton(nodes: list[Node]) -> str:
    out = []
    for n in nodes[:MAX_NODES]:
        lv = n.heading.level
        miss = " | нет в тексте" if not n.heading.lines else ""
        pad = "  " * (lv - 1)
        out.append(f"{n.key} | {lv} | {n.page + 1} | {_k(n.chars)}{miss} | {pad}{n.title[:120]}")
    if len(nodes) > MAX_NODES:
        out.append(f"… и ещё {len(nodes) - MAX_NODES} заголовков")
    return "\n".join(out) or "(заголовков нет)"


def render_candidates(cands: list[Candidate]) -> str:
    out = []
    for c in cands:
        rep = f", похожих строк в книге {c.similar}" if c.similar else ""
        out.append(
            f"{c.id} | {c.page + 1} | {', '.join(c.marks)}{rep} | {c.text[:140]} ⟶ {c.after}"
        )
    return "\n".join(out)


def ask(
    client: Client, doc: Doc, found: Found, nodes: list[Node], cands: list[Candidate], title: str
) -> tuple[dict, float]:
    prompt = PROMPT.format(
        title=title,
        lang=doc.stats.get("lang", "?"),
        pages=len(doc.pages),
        why=found.why or found.source or "нет",
        skeleton=render_skeleton(nodes),
        candidates=render_candidates(cands),
    )
    r = client.chat(STAGE, prompt, system=SYSTEM)
    try:
        data = r.json()
    except ValueError as e:
        raise LLMError(f"ответ не JSON: {r.text[:200]}") from e
    if not isinstance(data, dict):
        raise LLMError(f"ответ не объект: {r.text[:200]}")
    return data, r.cost


# --- применение -----------------------------------------------------------------------


def _same(a: str, b: str) -> bool:
    """Текст от модели совпадает с текстом строки (модель может обрезать или чуть
    исказить хвост — сверяем начало)."""
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    if y.startswith(x) or x.startswith(y):
        return True
    n = min(len(x), len(y), 60)
    return SequenceMatcher(None, x[:n], y[:n]).ratio() > 0.9


def _twin(a: str, b: str) -> bool:
    """Тот же заголовок, а не соседний того же раздела: «3.1 Language Modeling, Cloze…»
    и «3.1.1 Language Modeling» — разные."""
    x, y = norm(a), norm(b)
    return bool(x) and bool(y) and SequenceMatcher(None, x, y).ratio() > 0.9


def _items(data: dict, key: str) -> list[dict]:
    v = data.get(key) or []
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _level(v) -> int | None:
    try:
        lv = int(v)
    except (TypeError, ValueError):
        return None
    return lv if 1 <= lv <= MAX_LEVEL else None


def apply(
    found: Found,
    data: dict,
    nodes: list[Node],
    cands: list[Candidate],
    res: Result,
    title: str = "",
) -> None:
    """Применить проверяемые правки к `found` (заголовки по строкам) и пересчитать
    `found.expected` — то, с чем сверяет проверка «структура»."""
    by_key = {n.key: n for n in nodes}
    by_id = {c.id: c for c in cands}
    removed: set[int] = set()  # id(Heading)
    joined: dict[int, Heading] = {}  # второй из склеенных -> первый
    sourced = {id(h) for h in found.entry_heading.values()} if found.expected else set()

    # склеить заголовок со следующим: заголовок в две строки, разрезанный правилами
    # («ГЛАВА VIII. НЕЗВАНЫЙ» + «ГОСТЬ.»). Только если между ними нет текста и они на
    # одной странице или соседних
    order = {n.key: i for i, n in enumerate(nodes)}
    for x in _items(data, "join"):
        k = str(x.get("heading", ""))
        n = by_key.get(k)
        nxt = nodes[order[k] + 1] if k in order and order[k] + 1 < len(nodes) else None
        if n is None or nxt is None or id(n.heading) in removed or id(nxt.heading) in removed:
            res.rejected.append(f"склеить {k!r}: нет такого заголовка или следующего за ним")
            continue
        a, b = n.heading, nxt.heading
        if not a.lines or not b.lines or n.chars > 0 or abs(nxt.page - n.page) > 1:
            res.rejected.append(
                f"склеить «{n.title[:50]}» и «{nxt.title[:50]}»: между ними текст или они не рядом"
            )
            continue
        a.lines = a.lines + b.lines
        for ln in b.lines:
            found.by_line[ln.id] = a
        removed.add(id(b))
        joined[id(b)] = a
        n.chars = nxt.chars
        res.joined.append(f"«{n.title[:70]}» (стр. {n.page + 1})")

    for x in _items(data, "remove"):
        n = by_key.get(str(x.get("heading", "")))
        if n is None:
            res.rejected.append(f"снять {x.get('heading')!r}: такого заголовка нет")
            continue
        h = n.heading
        if id(h) in removed:
            continue
        if id(h) in sourced:
            # навигация автора (закладки, печатное оглавление) — не догадка кода: её
            # модель может перенести на настоящую строку (add), но не снять
            res.rejected.append(
                f"снять «{n.title[:60]}» (стр. {n.page + 1}): пункт источника ({found.source})"
                " не снимается"
            )
            continue
        removed.add(id(h))
        for ln in h.lines:
            found.by_line.pop(ln.id, None)
        for lst in found.synthetic.values():
            if h in lst:
                lst.remove(h)
        why = str(x.get("why") or "").strip()
        res.removed.append(f"«{n.title[:70]}» (стр. {n.page + 1})" + (f": {why}" if why else ""))

    for x in _items(data, "level"):
        n = by_key.get(str(x.get("heading", "")))
        lv = _level(x.get("level"))
        if n is None or id(n.heading) in removed:
            res.rejected.append(f"уровень {x.get('heading')!r}: такого заголовка нет")
            continue
        if lv is None:
            res.rejected.append(f"уровень «{n.title[:60]}»: неверный уровень {x.get('level')!r}")
            continue
        if lv != n.heading.level:
            res.relevelled.append(f"«{n.title[:60]}» (стр. {n.page + 1}): {n.heading.level} → {lv}")
            n.heading.level = lv

    adds: list[tuple[Candidate, int]] = []
    seen: set[str] = set()
    for x in _items(data, "add"):
        cid = str(x.get("id", "")).strip()
        c = by_id.get(cid)
        lv = _level(x.get("level"))
        if c is None:
            res.rejected.append(f"добавить {cid!r}: такой строки нет среди кандидатов")
            continue
        if cid in seen:
            continue
        if not _same(str(x.get("text") or ""), c.text):
            res.rejected.append(
                f"добавить «{c.text[:60]}» (стр. {c.page + 1}): текст модели"
                f" «{str(x.get('text'))[:40]}» не совпадает со строкой"
            )
            continue
        if lv is None:
            res.rejected.append(
                f"добавить «{c.text[:60]}» (стр. {c.page + 1}): неверный уровень {x.get('level')!r}"
            )
            continue
        if (
            title
            and c.page <= 2
            and SequenceMatcher(None, norm(c.text), norm(title)).ratio() > 0.85
        ):
            res.rejected.append(
                f"добавить «{c.text[:60]}» (стр. {c.page + 1}): это название книги — оно в"
                " описании FB2, не раздел"
            )
            continue
        seen.add(cid)
        # тот же заголовок уже есть рядом: без строки (пункт источника не нашёлся в тексте)
        # или на другой строке (правила взяли строку мини-оглавления главы, а не заголовок).
        # Заголовок переезжает на строку кандидата, уровень — прежний, нового нет
        twin = next(
            (
                n
                for n in nodes
                if id(n.heading) not in removed
                and abs(n.page - c.page) <= 2
                and _twin(n.title, c.text)
            ),
            None,
        )
        if twin is not None:
            h = twin.heading
            for lst in found.synthetic.values():
                if h in lst:
                    lst.remove(h)
            for ln in h.lines:
                found.by_line.pop(ln.id, None)
            where = f"стр. {twin.page + 1} → {c.page + 1}" if h.lines else f"стр. {c.page + 1}"
            h.lines, h.page, h.y = c.lines, c.page, -1.0
            for ln in c.lines:
                found.by_line[ln.id] = h
            res.matched.append(f"«{c.text[:70]}» ({where})")
            continue
        adds.append((c, lv))

    # порядок: уровень не больше предыдущего заголовка + 1 (идём по книге с новыми).
    # Непоказанные похожие строки (`members`) — по решению об образце того же вида: уровень
    # на столько же глубже предыдущего заголовка, как у образца
    new: dict[int, Heading] = {}
    for c, lv in adds:
        new[id(c)] = Heading(lv, c.lines, page=c.page)
    added_shapes = {_shape(c.text) for c, _ in adds}
    seq: list[tuple[tuple, int, object]] = []
    for n in nodes:
        if id(n.heading) not in removed:
            seq.append((_pos(n.heading), 0, n.heading))
    for c, _lv in adds:
        seq.append((_pos(new[id(c)]), 1, c))
    for c in cands:
        if _shape(c.text) in added_shapes:
            for m in c.members:
                if m.id not in by_id:
                    new[id(m)] = Heading(1, m.lines, page=m.page)
                    seq.append((_pos(new[id(m)]), 2, m))
    seq.sort(key=lambda x: (x[0], x[1]))
    prev = 0
    offset: dict[str, int] = {}
    added: list[Heading] = []
    similar = 0
    for _p, kind, obj in seq:
        if kind == 0:
            prev = obj.level
            continue
        c = obj
        h = new[id(c)]
        if kind == 2:
            if _shape(c.text) not in offset:
                continue
            h.level = min(MAX_LEVEL, max(1, prev + offset[_shape(c.text)]))
            similar += 1
        else:
            if h.level > prev + 1:
                # модель считала уровни от старого скелета (или сама сменила уровень
                # раздела): ступень вниз за раз, относительная глубина сохраняется
                res.relevelled.append(
                    f"«{c.text[:60]}» (стр. {c.page + 1}): уровень {h.level} → {prev + 1},"
                    f" сразу после уровня {prev}"
                )
                h.level = prev + 1
            offset.setdefault(_shape(c.text), h.level - prev)
            res.added.append(f"«{c.text[:70]}» (стр. {c.page + 1}, уровень {h.level})")
        for ln in c.lines:
            found.by_line[ln.id] = h
        added.append(h)
        prev = h.level
    if similar:
        res.added.append(f"и ещё {similar} похожих строк по образцу")
    res.added_count = len(added)

    # что сверяет проверка «структура»: пункты источника, кроме снятых, и добавленные
    expected: list[Entry] = []
    added.sort(key=_pos)
    ai = 0
    for idx, e in enumerate(found.expected):
        h = found.entry_heading.get(idx)
        if h is not None:
            while ai < len(added) and _pos(added[ai]) < _pos(h):
                expected.append(_entry(added[ai]))
                ai += 1
            if id(h) in removed:
                continue
            if any(j is h for j in joined.values()):
                e = Entry(e.level, _entry(h).title, e.page)  # склеенный — целиком
        expected.append(e)
    expected += [_entry(h) for h in added[ai:]]
    found.expected = expected
    found.revised = bool(added or removed or res.relevelled or res.matched or res.joined)
    found.entry_heading = {}  # индексы больше не те; после правок не нужны


def _entry(h: Heading) -> Entry:
    return Entry(h.level, " ".join(ln.text.strip() for ln in h.lines), h.page)


# --- этап целиком ---------------------------------------------------------------------


def revise(
    doc: Doc,
    by_page: dict[int, list[Line]],
    found: Found,
    body_size: float,
    client: Client | None,
    title: str = "",
) -> Result:
    """Скелет и кандидаты → модель → проверяемые правки в `found`. Без модели (или если
    модель отказала) `found` не меняется, причина — в `Result.error`."""
    res = Result()
    all_cands = candidates(doc, by_page, found, body_size)
    res.candidates = len(all_cands)
    if client is None:
        return res
    if not all_cands and not found.by_line and not found.synthetic:
        res.error = "нет ни заголовков, ни кандидатов — модель не вызывалась"
        return res
    cands = _pick(all_cands)
    res.shown = len(cands)
    nodes = skeleton(doc, by_page, found)
    try:
        data, res.cost = ask(client, doc, found, nodes, cands, title)
    except (BudgetExceeded, LLMError) as e:
        res.error = f"не выполнен: {e}"
        return res
    res.called = True
    apply(found, data, nodes, cands, res, title)
    return res


CHECK = "заголовки: модель"


def check(res: Result):
    """Строка отчёта: что модель поправила в скелете, что отклонено и почему."""
    from pdf2fb2.checks import OK, WARN, Check

    numbers = {
        "candidates": res.candidates,
        "shown": res.shown,
        "added": res.added_count,
        "removed": len(res.removed),
        "joined": len(res.joined),
        "relevelled": len(res.relevelled),
        "matched": len(res.matched),
        "rejected": len(res.rejected),
        "called": res.called,
    }
    if not res.called:
        status = WARN if res.candidates and res.error.startswith("не выполнен") else OK
        if not res.error and res.candidates:
            status = WARN
        return Check(CHECK, status, res.summary(), [], numbers)
    details = (
        [f"снят: {x}" for x in res.removed]
        + [f"склеен со следующим: {x}" for x in res.joined]
        + [f"отклонено: {x}" for x in res.rejected]
        + [f"уровень: {x}" for x in res.relevelled]
        + [f"заголовок перенесён на строку: {x}" for x in res.matched]
        + [f"добавлен: {x}" for x in res.added]
    )
    return Check(CHECK, OK, res.summary(), details, numbers)
