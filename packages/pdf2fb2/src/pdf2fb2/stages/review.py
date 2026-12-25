"""Этап 18: модель-рецензент. Замечания читателя к готовой книге; книгу не меняет.

Проверки кода видят только то, что им заранее велели: «структура» сверяет заголовки с
выбранным оглавлением и даёт ✅, даже если в главе на 184 тыс. знаков нет ни одного
подзаголовка. Рецензент смотрит на книгу как читатель — один вызов модели на книгу.

Вход модели компактный, его собирает код:

- скелет книги (`outline`) и откуда взяты главы;
- начала и концы глав;
- сводка проверок отчёта;
- выборка страниц, где вероятны беды (низкое покрытие, таблицы, много коротких или
  оборванных абзацев, строки с оформлением заголовка, ставшие абзацами, длинные главы без
  подзаголовков): текст книги с этих страниц, у первых нескольких — и картинка страницы PDF.

Выход — замечания по фиксированной схеме (страница, вид из списка, текст, цитата,
уверенность). Код проверяет каждое: страница есть в PDF, цитата (если дана) есть в тексте
PDF на этой или соседней странице. Непроверяемое отбрасывается и считается. Это мнение
модели, а не проверка: замечание может оказаться ложным, а его отсутствие ничего не
гарантирует.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pdf2fb2.checks.report import OK, WARN, Check
from pdf2fb2.model.book import Book, Cite, EmptyLine, Image, Para, Poem, Section, Table, inline_text
from pdf2fb2.model.ir import BODY, Doc, Line
from pdf2fb2.text import squash

# виды замечаний: фиксированный список, модель выбирает из него
KINDS = [
    "пропущен раздел",
    "нет подзаголовков",
    "список стал заголовками",
    "таблица разорвана",
    "текст не на месте",
    "подозрительно короткий раздел",
    "подозрительно длинный раздел",
    "врезка или заметка на полях не выделена",
    "прочее",
]

TEXT_PAGES = 10  # страниц выборки текстом
IMAGE_PAGES = 4  # из них — ещё и картинкой
# приметы страниц выборки — по важности: по кругу в этом порядке
KIND_ORDER = ["coverage", "table", "styled", "long", "titles", "short", "broken"]
VISUAL = {"coverage", "table", "styled", "titles"}
PAGE_CHARS = 1500  # текста книги на страницу выборки
EDGE_CHARS = 140  # начало и конец главы
EDGES = 40  # глав с началами и концами
SKELETON_LINES = 150
IMAGE_WIDTH = 760  # пикселей по ширине картинки страницы
MIN_CONFIDENCE = 0.4  # ниже — замечание не показывается (считается)
MAX_NOTES = 20

STYLED_LIST = 40  # строк с оформлением заголовка в сводке
LONG_LEAF = 40_000  # знаков в разделе без подзаголовков — «длинный»

_SRC = re.compile(r"p(\d{4})l")

SYSTEM = """Ты — внимательный редактор электронных книг. Книгу собрала программа из PDF.
Тебе показывают её скелет, начала и концы глав, итоги автоматических проверок и несколько
страниц: текст, как он попал в книгу, и для части — картинку страницы PDF.
Найди то, что читатель заметит как дефект структуры или вёрстки книги. Не пересказывай
книгу, не оценивай содержание, не придирайся к стилю. Замечание — только о том, что видно
в данных. Если всё в порядке — пустой список."""

PROMPT = """Виды замечаний (поле "kind" — строго одно из):
{kinds}

Пояснения к видам:
- "пропущен раздел": в PDF есть раздел (например, «Сведения об авторах», «Литература»,
  «Предисловие»), а в скелете книги его нет — он стал обычными абзацами внутри другой главы.
  Сверь со скелетом сводку строк с оформлением заголовка: строка, похожая на название
  раздела, которого в скелете нет, — это замечание;
- "нет подзаголовков": длинная глава без подзаголовков, хотя в тексте видны свои рубрики
  (нумерованные «1.», «3.1.», выделенные строки);
- "список стал заголовками": пункты перечня, подписи или строки таблицы стали заголовками;
- "таблица разорвана": таблица в книге превратилась в отдельные короткие абзацы или
  строки перемешаны;
- "текст не на месте": абзац явно не там (колонтитул, подпись, кусок другой колонки);
- "врезка или заметка на полях не выделена": упражнение, пример, врезка, заметка на полях
  слиты с основным текстом. Примета — повторяющаяся шапка в сводке выделенных строк (×N,
  например «Упражнение N.N», «Пример N»): на картинке у такого блока своя рамка, шрифт или
  отступ, а в книге он идёт обычными абзацами — одно замечание на весь вид блока.

Верни JSON:
{{"notes": [{{"page": номер страницы PDF (целое),
  "kind": "вид из списка",
  "text": "замечание по-русски, одно-два предложения: что не так и как должно быть",
  "quote": "дословная короткая цитата (3–10 слов) из одной строки текста этой страницы,
            по которой видно место, или null",
  "confidence": уверенность от 0 до 1}}]}}
Не больше {max_notes} замечаний, самые важные первыми. Номер страницы — как в данных
(«стр. N»).

Книга: {title}. Страниц в PDF: {pages}. Язык: {lang}.
Главы взяты: {source}.

## Итоги проверок
{checks}

## Скелет книги
Отступ — вложенность; в скобках — страница PDF начала и объём раздела.
{skeleton}

## Начала и концы глав
{edges}

## Строки с оформлением заголовка (жирные или крупные), ставшие обычными абзацами
Это могут быть пропущенные заголовки и подзаголовки, шапки врезок и упражнений — или просто
выделения в тексте (имена авторов, термины).
{styled}

## Выборка страниц
Для каждой — почему выбрана и текст, как он вышел в книге: «# » — заголовок (число решёток —
уровень), «### » — подзаголовок, «| » — строка таблицы, «> » — цитата или врезка.
{samples}
"""


@dataclass
class Note:
    page: int  # страница PDF с единицы
    kind: str
    text: str
    quote: str = ""
    confidence: float = 0.5


@dataclass
class Sample:
    page: int  # с единицы
    reasons: list[str] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)
    score: float = 0.0


@dataclass
class Review:
    notes: list[Note] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)  # непроверяемое, с причиной
    low: int = 0  # отброшено по уверенности
    samples: list[Sample] = field(default_factory=list)
    images: int = 0
    prompt_chars: int = 0
    cost: float = 0.0
    usage: dict = field(default_factory=dict)
    error: str = ""

    def check(self) -> Check:
        if self.error:
            return Check("рецензент", WARN, f"не выполнен: {self.error}", numbers={"error": 1})
        parts = [
            f"{len(self.notes)} замечаний"
            + (" — в разделе «Замечания рецензента»" if self.notes else ""),
            f"выборка {len(self.samples)} стр. (картинкой {self.images})",
        ]
        if self.dropped:
            parts.append(f"отброшено непроверяемых {len(self.dropped)}")
        if self.low:
            parts.append(f"с низкой уверенностью {self.low}")
        parts.append(f"${self.cost:.4f}")
        numbers = {
            "notes": len(self.notes),
            "dropped": len(self.dropped),
            "low": self.low,
            "kinds": dict(Counter(n.kind for n in self.notes)),
            "pages": len(self.samples),
            "images": self.images,
            "prompt_tokens": self.usage.get("prompt_tokens"),
            "cost": round(self.cost, 6),
        }
        return Check(
            "рецензент",
            WARN if self.notes else OK,
            "; ".join(parts),
            self.dropped[:5],
            numbers,
        )

    def lines(self) -> list[str]:
        out = []
        for n in self.notes:
            q = f" «{n.quote[:80]}»" if n.quote else ""
            out.append(
                f"стр. {n.page} · **{n.kind}** — {n.text}{q} (уверенность {n.confidence:.0%})"
            )
        return out

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        for s in d["samples"]:
            s["kinds"] = sorted(s["kinds"])
        path.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


# --- книга в строках ---------------------------------------------------------------------


@dataclass
class Item:
    kind: str  # title, subtitle, para, row, cite, image
    text: str
    sources: list[str]
    depth: int = 0


def _page0(sources: list[str]) -> int | None:
    for s in sources:
        m = _SRC.match(s)
        if m:
            return int(m.group(1))
    return None


def item_pages0(sources: list[str]) -> set[int]:
    return {int(m.group(1)) for s in sources if (m := _SRC.match(s))}


def _text(p: Para) -> str:
    return " ".join(inline_text(p.inlines).split())


def _items(sec: Section, depth: int) -> list[Item]:
    out = []
    if sec.title:  # «Глава 1» / «Название» — один заголовок, как в скелете
        out.append(
            Item(
                "title",
                " / ".join(_text(p) for p in sec.title),
                [s for p in sec.title for s in p.sources],
                depth,
            )
        )
    for ep in sec.epigraphs:
        out += [Item("cite", _text(p), p.sources, depth) for p in ep.paras + ep.author]
    for b in sec.content:
        match b:
            case Section():
                out += _items(b, depth + (1 if sec.title else 0))
            case Para():
                out.append(Item("subtitle" if b.subtitle else "para", _text(b), b.sources))
            case Table():
                for row in b.rows:
                    cells = [" ".join(inline_text(c.inlines).split()) for c in row]
                    out.append(Item("row", " | ".join(cells), b.sources))
            case Image():
                what = "формула" if b.formula else "рисунок"
                out.append(Item("image", f"[{what}{': ' + b.title if b.title else ''}]", b.sources))
            case Cite():
                out += [Item("cite", _text(p), p.sources) for p in b.paras + b.author]
            case Poem():
                out += [
                    Item("cite", _text(p), p.sources)
                    for p in b.title + [p for st in b.stanzas for p in st]
                ]
            case EmptyLine():
                pass
    return out


def book_items(book: Book) -> list[Item]:
    out: list[Item] = []
    for s in book.sections:
        out += _items(s, 1)
    return out


def show_item(it: Item) -> str:
    match it.kind:
        case "title":
            return "#" * min(it.depth, 4) + " " + it.text
        case "subtitle":
            return "### " + it.text
        case "row":
            return "| " + it.text
        case "cite":
            return "> " + it.text
    return it.text


# --- разделы: начала, концы, длинные без подзаголовков -------------------------------------


@dataclass
class Part:
    level: int
    title: str
    text: str  # весь текст раздела с подразделами
    head: str  # текст до первого подраздела
    pages: list[int]  # страницы (с нуля) по происхождению
    children: int


def _parts(book: Book) -> list[Part]:
    out: list[Part] = []

    def walk(sec: Section, level: int) -> tuple[list[str], list[int]]:
        texts: list[str] = []
        pages: list[int] = []
        part = None
        if sec.title:
            part = Part(level, " / ".join(_text(p) for p in sec.title), "", "", [], 0)
            out.append(part)
        head: list[str] = []
        sub = False
        for b in sec.content:
            if isinstance(b, Section):
                if part is not None and b.title:
                    part.children += 1
                sub = True
                t, p = walk(b, level + (1 if part is not None else 0))
                texts += t
                pages += p
            else:
                its = _items(Section(content=[b]), level)
                t = [i.text for i in its if i.kind != "image"]
                texts += t
                if not sub:
                    head += t
                for i in its:
                    pages += sorted(item_pages0(i.sources))
        if part is not None:
            part.text = " ".join(texts)
            part.head = " ".join(head)
            part.pages = pages
        return texts, pages

    for s in book.sections:
        walk(s, 1)
    return out


def _edges(parts: list[Part]) -> str:
    top = [p for p in parts if p.level <= 2]
    if len(top) > EDGES:
        top = [p for p in parts if p.level == 1][:EDGES]
    lines = []
    for p in top:
        page = f"стр. {min(p.pages) + 1}" if p.pages else "стр. ?"
        head = (p.head or p.text)[:EDGE_CHARS]
        tail = p.text[-EDGE_CHARS:] if len(p.text) > 2 * EDGE_CHARS else ""
        lines.append(f"- {p.title[:100]} ({page}, {len(p.text) / 1000:.1f} тыс. зн.)")
        lines.append(f"  начало: {head}" + ("…" if len(p.head or p.text) > EDGE_CHARS else ""))
        if tail:
            lines.append(f"  конец: …{tail}")
    return "\n".join(lines) or "нет глав"


# --- выборка страниц ------------------------------------------------------------------


def _ends_mid(t: str) -> bool:
    t = t.rstrip()
    return len(t) >= 40 and (t[-1].isalpha() or t[-1] in ",-(")


def _styled_head(ln: Line, body: float) -> bool:
    sp = [s for s in ln.spans if s.text.strip()]
    if not sp:
        return False
    bold = all(s.bold for s in sp)
    big = body > 0 and ln.size >= 1.15 * body
    return bold or big


def pick_pages(doc: Doc, book: Book, report_checks: list[Check]) -> list[Sample]:
    """Страницы, где вероятны беды, по приметам кода; самые подозрительные первыми."""
    samples: dict[int, Sample] = {}
    scores: dict[tuple[int, str], tuple[float, str]] = {}

    def add(page0: int | None, kind: str, reason: str, score: float) -> None:
        if page0 is None or not 0 <= page0 < len(doc.pages):
            return
        s = samples.setdefault(page0 + 1, Sample(page0 + 1))
        old = scores.get((s.page, kind))
        if old is not None and old[0] >= score:
            return
        if old is not None:  # на странице есть примета сильнее того же вида — она и в счёт
            s.reasons[s.reasons.index(old[1])] = reason
            s.score -= old[0]
        else:
            s.reasons.append(reason)
        s.kinds.add(kind)
        s.score += score
        scores[(s.page, kind)] = (score, reason)

    for c in report_checks:
        if c.name == "покрытие слов":
            for d in c.details:
                m = re.match(r"стр\. (\d+): ([\d.]+)%", d)
                if m:
                    r = float(m.group(2))
                    add(int(m.group(1)) - 1, "coverage", f"покрытие слов {r}%", 3 + (100 - r) / 10)

    items = book_items(book)
    by_page: dict[int, list[Item]] = defaultdict(list)
    for it in items:
        p = _page0(it.sources)
        if p is not None:
            by_page[p].append(it)
    for p, its in by_page.items():
        rows = sum(i.kind == "row" for i in its)
        titles = [i for i in its if i.kind == "title"]
        paras = [i for i in its if i.kind == "para"]
        short = [i for i in paras if 0 < len(i.text) < 60]
        broken = [i for i in paras if _ends_mid(i.text)]
        if rows:
            cells = [c.strip() for i in its if i.kind == "row" for c in i.text.split("|")]
            # строка вёрстки вместо строки таблицы: ячейка пустая, кончается переносом или
            # продолжает ячейку выше (со строчной буквы)
            odd = sum(not c or c.endswith("-") or c[:1].islower() for c in cells)
            if cells and odd >= 0.3 * len(cells):
                add(
                    p,
                    "table",
                    f"таблица в книге ({rows} строк), много пустых ячеек и"
                    " ячеек-продолжений: строки вёрстки вместо строк таблицы?",
                    3 + rows / 10,
                )
            else:
                add(p, "table", f"таблица в книге ({rows} строк)", 2)
        elif doc.pages[p].tables:
            add(p, "table", "в PDF найдена сетка таблицы, в книге таблицы нет", 2.5)
        if len(short) >= 6 and len(short) >= 0.5 * len(paras):
            add(p, "short", f"много коротких абзацев ({len(short)}): таблица или список?", 2)
        if len(titles) >= 3:
            add(p, "titles", f"{len(titles)} заголовков на странице: не список ли?", 2)
        if len(broken) >= 3:
            add(p, "broken", f"{len(broken)} абзацев оборваны посреди предложения", 1.5)

    styled = styled_paras(doc, book)
    shapes = Counter(_shape(t) for _, t in styled)
    for page0, text in styled:
        # повторяющаяся шапка («Упражнение N.N …») — вероятный свой вид блока книги
        n = shapes[_shape(text)]
        rep = min(1.5, math.log10(n)) if n >= 3 and not _heading_like(text) else 0
        add(
            page0,
            "styled",
            f"строка с оформлением заголовка стала абзацем: «{text[:60]}»",
            (1.5 if _heading_like(text) else 1) + rep,
        )

    for part in _parts(book):
        if part.children == 0 and len(part.text) > LONG_LEAF and part.pages:
            mid = sorted(part.pages)[len(part.pages) // 2]
            add(
                mid,
                "long",
                f"раздел «{part.title[:50]}» — {len(part.text) / 1000:.0f} тыс. зн."
                " без подзаголовков (середина)",
                2 + len(part.text) / 50_000,
            )

    # по кругу между приметами, в каждой — самые подозрительные: одна частая примета
    # (короткие абзацы, выделенные строки) не займёт всю выборку
    by_kind: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for (page, kind), (score, _) in scores.items():
        # выделенные строки — по своей примете (повторяющаяся шапка важнее), прочие —
        # с поправкой на остальные приметы страницы
        by_kind[kind].append((score + (0 if kind == "styled" else 0.3 * samples[page].score), page))
    queues = {
        k: sorted(by_kind[k], key=lambda x: (-x[0], x[1])) for k in KIND_ORDER if by_kind.get(k)
    }
    chosen: list[Sample] = []
    while len(chosen) < TEXT_PAGES and any(queues.values()):
        for k in list(queues):
            q = queues[k]
            while q:
                _, page = q.pop(0)
                if all(abs(c.page - page) > 1 for c in chosen):
                    chosen.append(samples[page])
                    break
            if len(chosen) >= TEXT_PAGES:
                break
    # картинкой — первые IMAGE_PAGES: там, где важен вид страницы (таблица, рамка врезки,
    # потерянный текст), а не только объём раздела или обрывы абзацев
    return sorted(chosen, key=lambda s: not (s.kinds & VISUAL))


def styled_paras(doc: Doc, book: Book) -> list[tuple[int, str]]:
    """Абзацы книги из 1–2 коротких строк, оформленных как заголовок (жирный или крупный
    кегль, без точки в конце): пропущенный раздел, подзаголовок или шапка врезки."""
    body = float(doc.stats.get("body_size") or 0)
    lines = {ln.id: ln for ln in doc.lines if ln.role == BODY}
    out = []
    for it in book_items(book):
        if it.kind != "para" or not 3 <= len(it.text) <= 90 or len(it.sources) > 2:
            continue
        lns = [lines[s] for s in it.sources if s in lines]
        if lns and all(_styled_head(ln, body) for ln in lns) and not it.text.endswith("."):
            p = _page0(it.sources)
            if p is not None:
                out.append((p, it.text))
    return out


def _shape(t: str) -> str:
    """Шаблон строки: первые три слова, цифры — N («Упражнение N.N (решение»)."""
    return re.sub(r"\d+", "N", " ".join(t.split()[:3])).lower()


def _heading_like(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    caps = len(letters) >= 4 and all(c.isupper() for c in letters)
    return caps or bool(re.match(r"\d+(\.\s?\d+)*\.?\s+\w", t))


def _even(xs: list, n: int) -> list:
    if n <= 0:
        return []
    if len(xs) <= n:
        return list(xs)
    step = len(xs) / n
    return [xs[int(i * step)] for i in range(n)]


def _styled_digest(found: list[tuple[int, str]]) -> str:
    """Те же строки сводкой на всю книгу: повторяющиеся шаблоны («Упражнение N.N …») —
    одной строкой с числом и страницами, остальные — по одной (равномерная выборка)."""
    if not found:
        return "нет"
    groups: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for p, t in found:
        groups[_shape(t)].append((p, t))
    out = []
    single = []
    for _key, g in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(g) >= 3:
            pages = ", ".join(str(p + 1) for p, _ in g[:8]) + (" …" if len(g) > 8 else "")
            out.append(f"- ×{len(g)} «{g[0][1][:70]}», «{g[1][1][:70]}»… — стр. {pages}")
        else:
            single += g
    single.sort()
    if len(single) > STYLED_LIST:
        # капс и нумерация («3.1. …») — вероятнее заголовки, чем выделенные имена; конец
        # книги — там служебные разделы, которых нет в оглавлении, — целиком
        last = max(p for p, _ in single) * 0.95
        tail = [x for x in single if x[0] >= last][-8:]
        strong = [x for x in single if x not in tail and _heading_like(x[1])]
        rest = [x for x in single if x not in tail and x not in strong]
        room = STYLED_LIST - len(tail)
        pick = _even(strong, room)
        pick += _even(rest, room - len(pick))
        single = sorted(tail + pick)
    out += [f"- стр. {p + 1}: «{t[:80]}»" for p, t in single]
    return f"всего {len(found)}\n" + "\n".join(out[: STYLED_LIST + 15])


def page_text(items_by_page: dict[int, list[Item]], page0: int) -> str:
    out: list[str] = []
    n = 0
    for it in items_by_page.get(page0, []):
        t = show_item(it)
        if len(t) > 400:
            t = t[:300] + " … " + t[-80:]
        out.append(t)
        n += len(t)
        if n > PAGE_CHARS:
            out.append("…")
            break
    return "\n".join(out) or "(в книге с этой страницы ничего нет)"


def render_page(pdf: Path, page0: int) -> bytes:
    import pymupdf

    with pymupdf.open(pdf) as d:
        pg = d[page0]
        dpi = int(max(40, min(150, IMAGE_WIDTH * 72 / max(pg.rect.width, 1))))
        return pg.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png")


# --- запрос и проверка ответа ----------------------------------------------------------


# что в сводке проверок зависит от кэша моделей, а не от книги: цена этапа ($0 из кэша) и
# число новых вызовов. Иначе повторный прогон той же книги меняет запрос рецензента, и он
# вызывается заново за деньги (holdout7: $0.02–0.06 на повтор)
_VOLATILE = re.compile(r"[;,]?\s*\$\d+(?:\.\d+)?|,?\s*llm_calls: \d+|\s*\(из кэша \d+\)")


def stable(text: str) -> str:
    """Текст проверки без того, что меняется от прогона к прогону (`_VOLATILE`)."""
    return _VOLATILE.sub("", text)


def build_prompt(
    doc: Doc,
    book: Book,
    report_checks: list[Check],
    structure: dict | None,
    samples: list[Sample],
    images: int,
) -> str:
    from pdf2fb2.checks.outline import from_book, render

    skeleton = render(from_book(book), max_level=3, limit=SKELETON_LINES) or "заголовков нет"
    checks_txt = []
    for c in report_checks:
        if c.name in ("рецензент", "правила сборки"):
            continue
        checks_txt.append(f"- {c.status}: {c.name} — {stable(c.summary)}")
        checks_txt += [f"  - {stable(d)[:120]}" for d in c.details[:4]]
    by_page: dict[int, list[Item]] = defaultdict(list)
    for it in book_items(book):
        for p in item_pages0(it.sources):
            by_page[p].append(it)
    smp = []
    for i, s in enumerate(samples):
        pic = f" — картинка {i + 1}" if i < images else ""
        smp.append(
            f"### стр. {s.page}{pic}\nпочему: {'; '.join(s.reasons)}\n"
            + page_text(by_page, s.page - 1)
        )
    why = (structure or {}).get("why") or "по оформлению"
    return PROMPT.format(
        kinds="\n".join(f"- {k}" for k in KINDS),
        max_notes=MAX_NOTES,
        title=book.title,
        pages=len(doc.pages),
        lang=doc.stats.get("lang") or book.lang,
        source=why,
        checks="\n".join(checks_txt),
        skeleton=skeleton,
        edges=_edges(_parts(book)),
        styled=_styled_digest(styled_paras(doc, book)),
        samples="\n\n".join(smp) or "нет",
    )


def _kind(k: object) -> str | None:
    if not isinstance(k, str):
        return None
    k = " ".join(k.lower().replace("ё", "е").split())
    for x in KINDS:
        if k == x.replace("ё", "е"):
            return x
    for x in KINDS:  # «врезка не выделена», «подозрительно длинный» — по началу
        if x.startswith(k) or k.startswith(x.split(" или ")[0]):
            return x
    return None


def verify(raw: object, doc: Doc) -> tuple[list[Note], list[str], int]:
    """Замечания модели → проверенные; непроверяемые — с причиной; число с низкой
    уверенностью."""
    if not isinstance(raw, dict) or not isinstance(raw.get("notes"), list):
        return [], ["ответ не по схеме: нет списка notes"], 0
    page_text_cache: dict[int, str] = {}
    lines_by_page = doc.page_lines()

    def ptext(p0: int) -> str:
        if p0 not in page_text_cache:
            page_text_cache[p0] = squash(" ".join(ln.text for ln in lines_by_page.get(p0, [])))
        return page_text_cache[p0]

    notes: list[Note] = []
    dropped: list[str] = []
    low = 0
    seen: set[tuple[int, str]] = set()
    for x in raw["notes"]:
        if not isinstance(x, dict):
            dropped.append("замечание не объект")
            continue
        text = " ".join(str(x.get("text") or "").split())
        try:
            page = int(x.get("page"))
        except (TypeError, ValueError):
            dropped.append(f"нет страницы: «{text[:60]}»")
            continue
        if not 1 <= page <= len(doc.pages):
            dropped.append(f"страницы {page} нет в PDF: «{text[:60]}»")
            continue
        kind = _kind(x.get("kind"))
        if kind is None:
            dropped.append(f"вид не из списка ({x.get('kind')!r}): стр. {page}")
            continue
        if not text:
            dropped.append(f"пустое замечание: стр. {page}")
            continue
        quote = str(x.get("quote") or "").strip()
        if quote.lower() in ("null", "none"):
            quote = ""
        quote = " ".join(quote.split())
        if quote:
            # цитата из таблицы или нескольких строк: каждый кусок ищется отдельно — порядок
            # ячеек в текстовом слое PDF не тот, что в книге
            frags = [q for f in re.split(r"\s*\|\s*", quote) if len(q := squash(f)) >= 4]
            if not frags:
                quote = ""
            else:

                def has(p0: int, frags: list[str] = frags) -> bool:
                    return all(f in ptext(p0) for f in frags)

                near = [p for p in (page - 1, page - 2, page) if 0 <= p < len(doc.pages)]
                if not any(has(p) for p in near):
                    found = [p for p in range(len(doc.pages)) if has(p)]
                    if not found:
                        dropped.append(f"цитаты нет в PDF: стр. {page} «{quote[:60]}»")
                        continue
                    page = min(found, key=lambda p: abs(p + 1 - page)) + 1  # место — по цитате
        try:
            conf = max(0.0, min(1.0, float(x.get("confidence", 0.5))))
        except (TypeError, ValueError):
            conf = 0.5
        if conf < MIN_CONFIDENCE:
            low += 1
            continue
        if (page, kind) in seen:
            continue
        seen.add((page, kind))
        notes.append(Note(page, kind, text, quote, conf))
    return notes[:MAX_NOTES], dropped, low


def review(
    doc: Doc,
    book: Book,
    report_checks: list[Check],
    pdf: Path,
    client,
    structure: dict | None = None,
) -> Review:
    """Один вызов модели на книгу. `BudgetExceeded` пробрасывается: этап помечает конвейер."""
    from pdf2fb2.llm.client import BudgetExceeded, LLMError

    rv = Review()
    rv.samples = pick_pages(doc, book, report_checks)
    images: list[bytes] = []
    for s in rv.samples[:IMAGE_PAGES]:
        try:
            images.append(render_page(pdf, s.page - 1))
        except Exception as e:  # noqa: BLE001 — без картинок рецензия всё равно возможна
            rv.dropped.append(f"картинка стр. {s.page} не сделана: {e}")
            break
    rv.images = len(images)
    prompt = build_prompt(doc, book, report_checks, structure, rv.samples, rv.images)
    rv.prompt_chars = len(prompt)
    try:
        r = client.chat("review", prompt, system=SYSTEM, images=images or None)
        rv.cost = r.cost
        rv.usage = r.usage
        data = r.json()
    except BudgetExceeded:
        raise
    except (LLMError, ValueError) as e:
        rv.error = str(e)[:200]
        return rv
    rv.notes, rv.dropped, rv.low = verify(data, doc)
    return rv
