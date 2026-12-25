"""Этап 19: точечная переделка плохих мест (по образцу ParseFixer,
`docs/research/2026-12-23-landscape.md` разд. 2E).

Детектор → переделка только отмеченного → проверка кандидата кодом → откат, если хуже.

Сейчас переделываются таблицы. Сборка (`build._tables`) раскладывает строки PDF по сетке
`find_tables`; когда сетка ошибается (ряд делится по строкам вёрстки, ячейка рвёт слово),
таблица в книге читается как набор обрывков: «несколь- | ких десятков».

- **Детектор** (код): в таблице книги много «разрывов» — ячейка кончается переносом слова
  или продолжает ячейку выше (со строчной после незаконченной фразы). Плюс замечание
  рецензента «таблица разорвана» на той же странице: тогда хватает одного разрыва.
- **Переделка** (VLM): картинка области таблицы и её строки текстового слоя с короткими id
  и координатами (document anchoring, как у olmOCR). Модель отвечает по схеме: ряды ×
  ячейки, ячейка — список id строк. Текста модель не пишет.
- **Проверка** (код): кандидат использует ровно строки этой таблицы, каждую один раз;
  ряды идут сверху вниз, ячейки ряда — слева направо и не налезают друг на друга; склеивать
  соседние ряды прежней таблицы можно только там, где между ними код видит разрыв.
- **Лучше ли**: разрывов стало меньше, пустых рядов не больше. Иначе — откат: таблица
  остаётся как была. Текст ячейки собирает код из строк PDF (переносы — как в абзацах),
  поэтому происхождение и покрытие не меняются.

Лимиты на книгу — число вызовов и сумма (`[stages.repair]`: `max_calls`, `max_usd`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pdf2fb2.checks.report import OK, WARN, Check
from pdf2fb2.model.book import Book, Cell, Inline, Section, Table, inline_text
from pdf2fb2.model.ir import Doc, Line

MAX_CALLS = 20  # переделок на книгу, если в конфиге не сказано иное
MAX_USD = 0.05  # потолок трат этапа на книгу
MIN_BREAKS = 2  # разрывов в таблице, чтобы детектор её отметил сам
MIN_SHARE = 0.15  # и доля разрывов от непустых ячеек
MAX_LINES = 400  # строк в области: больше — не отправляем (дорого, модель путается)
REGION_PAD = 6.0  # поля вокруг области, pt
IMAGE_SIDE = 1100  # пикселей по длинной стороне картинки области
REVIEW_KIND = "таблица разорвана"

_HYPHEN = re.compile(r"[^\W\d_][-\u2010\u00ad]$")
_END = re.compile(r"[.!?:;…)»\"]$")
_SRC = re.compile(r"p(\d{4})l")

SYSTEM = """Ты восстанавливаешь таблицу из книги по картинке её области и строкам \
текстового слоя PDF. Текст ты не пишешь и не исправляешь: отвечаешь только id строк.

Ответ — JSON по схеме:
{"table": true, "header_rows": 1, "rows": [[["L1"], ["L2", "L3"]], [["L4"], []]]}

- rows — ряды таблицы сверху вниз, как их видит читатель; ряд — ячейки слева направо;
  ячейка — id строк, из которых она состоит, в порядке чтения; пустая ячейка — [];
- одна ячейка может состоять из нескольких строк вёрстки: если текст ячейки перенесён на
  следующую строку (в том числе с переносом слова), это одна ячейка, а не новый ряд;
- каждую строку используй ровно один раз; строки, которых нет в списке, не придумывай;
- header_rows — сколько верхних рядов составляют шапку;
- если на картинке не таблица (код, текст в рамке), ответь {"table": false, "rows": []}."""


# --- таблица как текст и её «разрывы» ------------------------------------------------------


def cell_text(c: Cell) -> str:
    return " ".join(inline_text(c.inlines).split())


@dataclass
class Metric:
    rows: int
    cells: int  # непустых
    breaks: int  # ячеек, рвущих слово или фразу
    empty_rows: int
    broken: set[int] = field(default_factory=set)  # i: между рядами i и i+1 — разрыв

    def __str__(self) -> str:
        return f"{self.rows} рядов, разрывов {self.breaks} из {self.cells} ячеек"


def measure(rows: list[list[str]]) -> Metric:
    """Разрывы таблицы, где каждая ячейка — текст. Разрыв — ячейка кончается переносом слова
    («несколь-») или продолжает ячейку выше: начинается со строчной, а выше — незаконченная
    фраза. Второе считается только в столбцах, где ячейки обычно начинаются с прописной или
    цифры: столбец «да / нет» или имён регистров продолжением не считается. Между рядами,
    где есть разрыв или где один из рядов заполнен меньше чем наполовину, — «граница с
    разрывом»: только такие ряды кандидат может склеить."""
    m = Metric(len(rows), sum(1 for r in rows for c in r if c), 0, 0)
    width = max((len(r) for r in rows), default=0)
    capital: list[bool] = []
    for ci in range(width):
        col = [r[ci] for r in rows if ci < len(r) and r[ci]]
        cap = sum(1 for t in col if t[:1].isupper() or t[:1].isdigit())
        capital.append(bool(col) and cap >= 0.5 * len(col))
    for ri, r in enumerate(rows):
        filled = sum(1 for c in r if c)
        if not filled:
            m.empty_rows += 1
        for ci, c in enumerate(r):
            if not c:
                continue
            if _HYPHEN.search(c):
                m.breaks += 1
                m.broken.add(ri)
                continue
            if ri and ci < len(rows[ri - 1]):
                up = rows[ri - 1][ci]
                if (
                    up
                    and capital[ci]
                    and c[:1].islower()
                    and not _END.search(up)
                    and not _HYPHEN.search(up)  # перенос выше уже посчитан
                ):
                    m.breaks += 1
                    m.broken.add(ri - 1)
        if ri and len(r) >= 2:
            prev = rows[ri - 1]
            if 2 * filled < len(r) or 2 * sum(1 for c in prev if c) < len(prev):
                m.broken.add(ri - 1)
    return m


def table_texts(t: Table) -> list[list[str]]:
    return [[cell_text(c) for c in r] for r in t.rows]


# --- детектор ------------------------------------------------------------------------------


@dataclass
class Target:
    page: int  # с единицы
    kind: str  # table
    reasons: list[str]
    score: float
    table: Table = field(repr=False, compare=False, default=None)  # type: ignore[assignment]
    metric: Metric | None = field(repr=False, default=None)


def _tables(blocks) -> Iterator[Table]:
    for b in blocks:
        if isinstance(b, Section):
            yield from _tables(b.content)
        elif isinstance(b, Table):
            yield b


def page0(sources: list[str]) -> int | None:
    for s in sources:
        m = _SRC.match(s)
        if m:
            return int(m.group(1))
    return None


def find_targets(book: Book, review_notes: list | None = None) -> list[Target]:
    """Таблицы, которые стоит переделать: самые разорванные первыми. `review_notes` —
    замечания рецензента (`review.Note`: page, kind)."""
    flagged = {n.page for n in review_notes or [] if n.kind == REVIEW_KIND}
    out: list[Target] = []
    for t in _tables(s for s in book.sections):
        if not t.sources or not all(c.sources or not c.inlines for r in t.rows for c in r):
            continue  # таблица без адресов ячеек: не с чем сверять кандидата
        p = page0(t.sources)
        if p is None:
            continue
        m = measure(table_texts(t))
        reasons = []
        own = m.breaks >= MIN_BREAKS and m.breaks >= MIN_SHARE * max(m.cells, 1)
        if own:
            reasons.append(f"код: {m}")
        near = flagged & {p, p + 1, p + 2}
        if near and m.breaks >= 1:
            reasons.append(f"рецензент: «{REVIEW_KIND}» (стр. {min(near)})")
        if reasons:
            out.append(Target(p + 1, "table", reasons, m.breaks + 5 * bool(near), t, m))
    return sorted(out, key=lambda x: (-x.score, x.page))


# --- запрос --------------------------------------------------------------------------------


def region(lines: list[Line]) -> tuple[float, float, float, float]:
    return (
        min(ln.bbox[0] for ln in lines) - REGION_PAD,
        min(ln.bbox[1] for ln in lines) - REGION_PAD,
        max(ln.bbox[2] for ln in lines) + REGION_PAD,
        max(ln.bbox[3] for ln in lines) + REGION_PAD,
    )


def build_prompt(lines: list[Line], box: tuple[float, float, float, float], lang: str) -> str:
    """Строки области: короткий id, координаты от левого верхнего угла области (pt), текст."""
    x0, y0 = box[0], box[1]
    rows = [
        f"L{i + 1} [{ln.bbox[0] - x0:.0f},{ln.bbox[1] - y0:.0f},"
        f"{ln.bbox[2] - x0:.0f},{ln.bbox[3] - y0:.0f}] {ln.text.strip()}"
        for i, ln in enumerate(lines)
    ]
    return (
        f"Язык книги: {lang}. Область {box[2] - x0:.0f}×{box[3] - y0:.0f} pt, на картинке —"
        " она же. Строки текстового слоя PDF этой области (id [x0,y0,x1,y1] текст):\n\n"
        + "\n".join(rows)
        + "\n\nРазложи эти строки по рядам и ячейкам таблицы. Ответ — только JSON."
    )


def render_region(pdf: Path, page0: int, box: tuple[float, float, float, float]) -> bytes:
    import pymupdf

    with pymupdf.open(pdf) as d:
        pg = d[page0]
        clip = pymupdf.Rect(box) & pg.rect
        side = max(clip.width, clip.height, 1)
        dpi = int(max(72, min(220, IMAGE_SIDE * 72 / side)))
        return pg.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csGRAY).tobytes("png")


# --- проверка кандидата --------------------------------------------------------------------


class Rejected(ValueError):
    pass


def parse(raw: object, ids: dict[str, str]) -> tuple[list[list[list[str]]], int]:
    """Ответ модели → ряды × ячейки × id строк PDF и число рядов шапки. Схема не та —
    `Rejected`."""
    if not isinstance(raw, dict):
        raise Rejected("ответ не объект")
    if raw.get("table") is False:
        raise Rejected("модель: это не таблица")
    rows = raw.get("rows")
    if not isinstance(rows, list) or not rows:
        raise Rejected("нет рядов")
    out = []
    for r in rows:
        if not isinstance(r, list):
            raise Rejected("ряд не список")
        cr = []
        for c in r:
            c = [c] if isinstance(c, str) else c
            if not isinstance(c, list) or not all(isinstance(x, str) for x in c):
                raise Rejected("ячейка не список id")
            bad = [x for x in c if x.strip() not in ids]
            if bad:
                raise Rejected(f"строки не из этой области: {', '.join(bad[:3])}")
            cr.append([ids[x.strip()] for x in c])
        out.append(cr)
    h = raw.get("header_rows", 1)
    head = h if isinstance(h, int) and 0 <= h < len(out) else 1
    return out, head


def _box(lines: list[Line]) -> tuple[float, float, float, float]:
    return (
        min(ln.bbox[0] for ln in lines),
        min(ln.bbox[1] for ln in lines),
        max(ln.bbox[2] for ln in lines),
        max(ln.bbox[3] for ln in lines),
    )


def grid_rows(doc: Doc, table: Table, by_id: dict[str, Line]) -> list[tuple[float, float]]:
    """Ряды сетки PDF (`find_tables`), из которой собрана таблица: (верх, низ). Сборка
    делит ряд сетки на несколько, если у ячеек по нескольку строк (`build._split_row`), —
    это и рвёт таблицы с многострочными ячейками."""
    lines = [by_id[i] for i in table.sources if i in by_id]
    if not lines:
        return []
    p = lines[0].page
    for t in doc.pages[p].tables if p < len(doc.pages) else []:
        x0, y0, x1, y1 = t["bbox"]
        if all(x0 - 2 <= ln.bbox[0] and ln.bbox[2] <= x1 + 2 for ln in lines) and all(
            y0 - 2 <= ln.bbox[1] and ln.bbox[3] <= y1 + 2 for ln in lines
        ):
            out = []
            for row in t["rows"]:
                cells = [c for c in row if c]
                if cells:
                    out.append((min(c[1] for c in cells), max(c[3] for c in cells)))
            return out
    return []


def _grid_row(ln: Line, grid: list[tuple[float, float]]) -> int | None:
    cy = (ln.bbox[1] + ln.bbox[3]) / 2
    return next((i for i, (y0, y1) in enumerate(grid) if y0 <= cy <= y1), None)


def verify(
    cand: list[list[list[str]]],
    table: Table,
    by_id: dict[str, Line],
    grid: list[tuple[float, float]] | None = None,
) -> None:
    """Кандидат честен и правдоподобен; иначе `Rejected` с причиной. `grid` — ряды сетки
    PDF (`grid_rows`): внутри одного ряда сетки прежние ряды склеивать можно."""
    used = [i for r in cand for c in r for i in c]
    want = set(table.sources)
    if len(used) != len(set(used)):
        raise Rejected("строка использована дважды")
    if set(used) != want:
        lost = len(want - set(used))
        raise Rejected(f"использованы не все строки таблицы (нет {lost})")
    rows = [r for r in cand if any(r)]
    if len(rows) < 2 or max(len(r) for r in rows) < 2:
        raise Rejected("меньше двух рядов или столбцов")
    # геометрия: ячейки не налезают друг на друга, ряды сверху вниз, ячейки слева направо
    boxes = []
    for r in rows:
        rb = [_box([by_id[i] for i in c]) for c in r if c]
        for a, b in zip(rb, rb[1:], strict=False):
            if b[0] < a[2] - 2 and b[1] < a[3] - 2 and a[1] < b[3] - 2:
                raise Rejected("ячейки ряда не слева направо")
        boxes.append(rb)
    tops = [min(b[1] for b in rb) for rb in boxes]
    if any(b < a - 2 for a, b in zip(tops, tops[1:], strict=False)):
        raise Rejected("ряды не сверху вниз")
    cells = [(_box([by_id[i] for i in c]), set(c)) for r in rows for c in r if c]
    for b, own in cells:
        for i in want - own:
            ln = by_id[i]
            cx, cy = (ln.bbox[0] + ln.bbox[2]) / 2, (ln.bbox[1] + ln.bbox[3]) / 2
            if b[0] < cx < b[2] and b[1] < cy < b[3]:
                raise Rejected(f"в ячейке чужая строка «{ln.text.strip()[:30]}»")
    # склеивать прежние ряды — только внутри ряда сетки PDF или там, где между ними разрыв
    old_row = {i: ri for ri, r in enumerate(table.rows) for c in r for i in c.sources}
    old_grid: dict[int, set] = {}
    for i, ri in old_row.items():
        old_grid.setdefault(ri, set()).add(_grid_row(by_id[i], grid or []))
    m = measure(table_texts(table))
    for r in rows:
        got = sorted({old_row[i] for c in r for i in c})
        for a in range(got[0], got[-1]):
            same = old_grid.get(a, set()) | old_grid.get(a + 1, set())
            if a not in m.broken and not (len(same) == 1 and None not in same):
                raise Rejected(f"склеены целые ряды {a + 1} и {a + 2}")


def _reading(ids: list[str], by_id: dict[str, Line]) -> list[str]:
    """Строки ячейки в порядке чтения — как их склеивает `build` (сверху вниз, слева направо)."""
    return sorted(ids, key=lambda i: (round(by_id[i].bbox[1]), by_id[i].bbox[0]))


def better(before: Metric, after: Metric) -> bool:
    return after.breaks < before.breaks and after.empty_rows <= before.empty_rows


# --- этап ----------------------------------------------------------------------------------


@dataclass
class Outcome:
    page: int
    kind: str
    status: str  # переделано, откат, пропущено
    reason: str
    before: str = ""
    after: str = ""


@dataclass
class Result:
    targets: int = 0
    outcomes: list[Outcome] = field(default_factory=list)
    calls: int = 0
    cached: int = 0  # из них ответов из кэша
    cost: float = 0.0
    error: str = ""
    skipped: str = ""  # почему этап не шёл
    # для отката: таблица и её прежние ряды и строки (в repair.json не пишется)
    undo_log: list = field(default_factory=list, repr=False)

    def undo(self, why: str) -> None:
        """Вернуть все переделанные таблицы как были (проверки книги стали хуже)."""
        for table, rows, sources in self.undo_log:
            table.rows, table.sources = rows, sources
        self.undo_log = []
        for o in self.outcomes:
            if o.status == "переделано":
                o.status, o.reason = "откат", why

    @property
    def changed(self) -> int:
        return sum(o.status == "переделано" for o in self.outcomes)

    def check(self) -> Check:
        if self.skipped:
            return Check("переделка", OK, f"пропущена: {self.skipped}", numbers={"skipped": 1})
        rolled = [o for o in self.outcomes if o.status == "откат"]
        left = self.targets - len(self.outcomes)
        parts = [f"отмечено таблиц {self.targets}", f"переделано {self.changed}"]
        if rolled:
            parts.append(f"откат {len(rolled)}")
        if left:
            parts.append(f"не дошли руки {left} (лимит вызовов или бюджета)")
        parts.append(
            f"вызовов {self.calls}"
            + (f" (из кэша {self.cached})" if self.cached else "")
            + f", ${self.cost:.4f}"
        )
        if self.error:
            parts.append(f"ошибка: {self.error}")
        details = [
            f"стр. {o.page}: {o.status} — {o.reason}"
            + (f" ({o.before} → {o.after})" if o.after else f" ({o.before})" if o.before else "")
            for o in self.outcomes
        ]
        numbers = {
            "targets": self.targets,
            "changed": self.changed,
            "rolled_back": len(rolled),
            "left": left,
            "calls": self.calls,
            "cost": round(self.cost, 6),
        }
        st = WARN if self.error else OK
        return Check("переделка", st, "; ".join(parts), details, numbers)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        d.pop("undo_log")
        path.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def repair(
    doc: Doc,
    book: Book,
    pdf: Path,
    client,
    make_cell: Callable[[list[str]], list[Inline]],
    review_notes: list | None = None,
) -> Result:
    """Переделать отмеченные таблицы книги на месте. `BudgetExceeded` общего бюджета
    останавливает этап, сделанное остаётся."""
    from pdf2fb2.llm.client import BudgetExceeded, LLMError

    res = Result()
    targets = find_targets(book, review_notes)
    res.targets = len(targets)
    st = client.stage("repair") if client is not None else {}
    max_calls = int(st.get("max_calls", MAX_CALLS))
    max_usd = float(st.get("max_usd", MAX_USD))
    by_id = {ln.id: ln for ln in doc.lines}
    lang = doc.stats.get("lang", "?")
    for t in targets:
        if res.calls >= max_calls or res.cost >= max_usd:
            break
        table, before = t.table, t.metric
        assert before is not None
        lines = sorted(
            (by_id[i] for i in table.sources if i in by_id), key=lambda x: (x.bbox[1], x.bbox[0])
        )
        if len(lines) != len(table.sources) or len(lines) > MAX_LINES:
            res.outcomes.append(
                Outcome(t.page, t.kind, "пропущено", f"строк {len(lines)}: велика", str(before))
            )
            continue
        if len({ln.page for ln in lines}) != 1:
            res.outcomes.append(
                Outcome(t.page, t.kind, "пропущено", "таблица на двух страницах", str(before))
            )
            continue
        box = region(lines)
        ids = {f"L{i + 1}": ln.id for i, ln in enumerate(lines)}
        prompt = build_prompt(lines, box, lang)
        try:
            img = render_region(pdf, lines[0].page, box)
        except Exception as e:  # noqa: BLE001 — без картинки переделку не делаем
            res.outcomes.append(Outcome(t.page, t.kind, "пропущено", f"картинка: {e}"))
            continue
        try:
            r = client.chat("repair", prompt, system=SYSTEM, images=[img])
            res.calls += 1  # из кэша — тоже: лимит одинаков у свежего прогона и повтора
            res.cached += r.cached
            res.cost += r.cost
            raw = r.json()
        except BudgetExceeded as e:
            res.error = str(e)[:200]
            break
        except (LLMError, ValueError) as e:
            res.outcomes.append(Outcome(t.page, t.kind, "откат", f"модель: {str(e)[:120]}"))
            continue
        try:
            cand, head = parse(raw, ids)
            verify(cand, table, by_id, grid_rows(doc, table, by_id))
        except Rejected as e:
            res.outcomes.append(Outcome(t.page, t.kind, "откат", str(e), str(before)))
            continue
        cand = [r for r in cand if any(r)]
        width = max(len(r) for r in cand)
        new_rows = [
            [Cell(make_cell(c), header=ri < head, sources=_reading(c, by_id)) for c in r]
            + [Cell([], header=ri < head) for _ in range(width - len(r))]
            for ri, r in enumerate(cand)
        ]
        after = measure([[cell_text(c) for c in r] for r in new_rows])
        if not better(before, after):
            res.outcomes.append(
                Outcome(t.page, t.kind, "откат", "не лучше", str(before), str(after))
            )
            continue
        res.undo_log.append((table, table.rows, table.sources))
        table.rows = new_rows
        # строки — в порядке ячеек: по нему «покрытие» склеивает переносы внутри ячейки
        table.sources = [i for r in new_rows for c in r for i in c.sources]
        reason = "; ".join(t.reasons)
        res.outcomes.append(Outcome(t.page, t.kind, "переделано", reason, str(before), str(after)))
    return res
