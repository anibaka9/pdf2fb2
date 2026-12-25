"""Этап 23d: судья в отчёте — честная строка рядом с ✅/⚠️ (решение 0064).

Проверки кода зелёные и там, где абзацы порваны (`docs/explanation/quality.md`). Судья —
визуальная модель — смотрит на картинку страницы PDF и на текст книги с этой страницы и
называет беды. Надёжен он только в части классов; в отчёт идёт одна семья — разрывы абзацев
(P1 «абзац оборван», P2 «обрывки», P6 «абзац разрезан по предложениям»; каталог —
`docs/reference/defects.md`). Итог — «судья видит разрывы абзацев на N стр. из M» в шапке
отчёта. Это мнение модели: на ✅/⚠️/❌ не влияет.

- **Выборка** — `pages` страниц (конфиг `[stages.judge]`, по умолчанию 8), равномерно по
  страницам, где в книге есть хотя бы `MIN_PAGE_CHARS` знаков абзацев. Детерминирована: та
  же книга — те же страницы, а с кэшем ответов модели пересборка не платит заново.
- **Пара**: страница PDF картинкой (серым, ~900 пикселей) и текст книги с этой страницы
  блоками `b1…` — абзац, начатый на прошлой странице или продолженный на следующей, — с
  пометкой. Картинки книги нет: в образе сервиса нет браузера, а для разрывов абзацев
  важны границы блоков, они в тексте. Судья лаборатории (`pdf2fb2_lab.judge`) показывает
  ещё и снимок места книги — и проверяет все видимые классы каталога.
- **Проверка ответа кодом** (`verify`, общая с лабораторией): класс из списка, цитата есть
  в тексте книги этого места или в тексте PDF (страница ±1). Непроверяемое отбрасывается.
- **Без моделей, без ключа, без бюджета** — этап пропускается с замечанием; книга
  собирается. Потолок трат на книгу — `max_usd`.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pdf2fb2.checks.report import OK, WARN, Check
from pdf2fb2.model.book import Book
from pdf2fb2.model.ir import Doc
from pdf2fb2.text import squash

STAGE = "judge"
NAME = "судья"
PDF_WIDTH = 900  # пикселей по ширине страницы PDF
MAX_FINDINGS = 12
MAX_BLOCK_CHARS = 1500  # текста блока в запросе; длиннее — сокращается с «…»
PAGES = 8  # страниц выборки по умолчанию (`[stages.judge].pages`)
MAX_USD = 0.08  # потолок на книгу по умолчанию (`[stages.judge].max_usd`)
MIN_PAGE_CHARS = 400  # знаков абзацев книги со страницы — страница годится в выборку

# Семья «разрывы абзацев» — копия каталога лаборатории (`defects.toml`; совпадение сверяет
# тест). Судье по ней можно верить больше, чем по остальным классам: точность 0.82–0.86
# (n=22 эталон, вычитка Брайанта), «бед нет» верно 7 из 7.
CLASSES = [
    (
        "P1",
        "абзац оборван посреди фразы",
        "Фраза продолжается в следующем абзаце: разрыв на метке страницы, тексте сноски,"
        " строке врезки, помете на полях, переходе страницы.",
    ),
    (
        "P2",
        "обрывки",
        "Слово или строка — отдельный абзац; массово — книгу нельзя читать.",
    ),
    (
        "P6",
        "абзац разрезан по предложениям",
        "Строка PDF разбита широким пробелом после точки (TeX без \\frenchspacing) на две"
        " «строки» извлечения; вторая начинается правее — сборка принимает её за новый абзац"
        " с отступом. Каждое предложение — свой абзац, все кончаются точкой, поэтому «форма"
        " абзацев» их оборванными не считает.",
    ),
]

# классы «в книге лишнее» (лаборатория): цитата обязана быть из книги
IN_BOOK = {"T2", "T5"}

SYSTEM = """Ты — придирчивый корректор электронных книг. Программа сделала из PDF электронную
книгу (FB2). Тебе показывают страницу оригинала (PDF) картинкой и текст книги с этой
страницы по абзацам. Найди, где абзацы книги разорваны по сравнению с оригиналом. Отвечай
только о том, что видно на картинке и в тексте; не придумывай. Если всё в порядке — пустой
список."""

PROMPT = """Картинка — страница PDF (оригинал). Ниже — текст книги с этой страницы, по
блокам: каждый блок — отдельный абзац (или заголовок, строка таблицы) электронной книги.

Абзац, начатый на прошлой странице PDF или продолженный на следующей, показан целиком, с
пометкой ⟨начат на прошлой стр.⟩ или ⟨продолжается на след. стр.⟩: это не разрыв.

НЕ дефекты (так и должно быть в электронной книге):
- другие переносы строк и ширина колонки; слова, разорванные переносом в PDF, в книге целые;
- нет колонтитулов, номеров страниц, полей;
- сноски книги — в конце книги, здесь их нет; текст сносок с картинки в блоках не ищи;
- формулы и рисунки — [рисунок] или [формула] отдельным блоком; подпись рисунка — свой блок;
- заголовки, подзаголовки, строки списков, стихов и таблиц — отдельные блоки, как в
  оригинале.

Дефекты — только классы из списка (поле "class" — id):
{classes}

Текст книги с этой страницы, по блокам (# — заголовок, ### — подзаголовок, > — цитата или
врезка, | — строка таблицы; длинный блок сокращён «…» — по сокращению не суди):
{blocks}

Верни JSON:
{{"defects": [{{"class": "id из списка",
  "where": "дословная цитата 3–8 слов из текста книги выше, по которой видно место разрыва",
  "block": "номер блока книги (b3) или null",
  "note": "одно предложение: что не так"}}]}}
Не больше {max_findings} находок; одна находка на одно место. Если дефектов нет —
{{"defects": []}}."""


@dataclass
class Finding:
    cls: str
    where: str
    note: str
    block: str = ""
    found_in: str = ""  # где нашлась цитата: book, pdf, "" (цитаты нет)


def render_pdf_page(pdf: Path, page: int, width: int = PDF_WIDTH) -> bytes:
    """Страница PDF (с единицы) картинкой PNG серым, `width` пикселей по ширине."""
    import pymupdf

    with pymupdf.open(pdf) as d:
        pg = d[page - 1]
        dpi = int(max(40, min(200, width * 72 / max(pg.rect.width, 1))))
        return pg.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png")


def pdf_page_texts(pdf: Path) -> list[str]:
    """Текстовый слой страниц PDF — для проверки цитат."""
    import pymupdf

    with pymupdf.open(pdf) as d:
        return [p.get_text() for p in d]


def verify(
    raw: object, classes: set[str], book_text: str, pdf_text: str
) -> tuple[list[Finding], list[str]]:
    """Находки модели → проверенные; непроверяемые — с причиной."""
    if isinstance(raw, list):  # голый список вместо {"defects": [...]} — тоже ответ
        raw = {"defects": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("defects"), list):
        return [], ["ответ не по схеме: нет списка defects"]
    book_sq, pdf_sq = squash(book_text), squash(pdf_text)
    out: list[Finding] = []
    dropped: list[str] = []
    seen: set[tuple[str, str]] = set()
    for x in raw["defects"][: MAX_FINDINGS * 2]:
        if not isinstance(x, dict):
            dropped.append("находка не объект")
            continue
        cls = str(x.get("class") or "").strip().upper().split(":")[0].split()[0:1]
        cls = cls[0] if cls else ""
        where = " ".join(str(x.get("where") or "").split())
        note = " ".join(str(x.get("note") or "").split())
        block = str(x.get("block") or "").strip()
        block = "" if block.lower() in ("null", "none") else block
        if cls not in classes:
            dropped.append(f"класс не из списка: {x.get('class')!r}")
            continue
        found = ""
        if where:
            # цитата из нескольких кусков («A … B», «A | B»): каждый ищется отдельно
            frags = [q for f in re.split(r"\s*(?:\||…|\.\.\.)\s*", where) if len(q := squash(f))]
            frags = [f for f in frags if len(f) >= 4] or frags
            if frags and all(f in book_sq for f in frags):
                found = "book"
            elif frags and all(f in pdf_sq for f in frags):
                found = "pdf"
            elif frags:
                dropped.append(f"{cls}: цитаты нет ни в книге, ни в PDF «{where[:60]}»")
                continue
        if cls in IN_BOOK and found == "pdf":
            dropped.append(f"{cls}: лишнее в книге, а цитата только в PDF «{where[:60]}»")
            continue
        key = (cls, block or squash(where)[:30])
        if key in seen:
            continue
        seen.add(key)
        out.append(Finding(cls, where, note, block, found))
    return out[:MAX_FINDINGS], dropped


# --- текст книги по страницам ------------------------------------------------------------


def page_blocks(book: Book) -> dict[int, list[tuple[str, str]]]:
    """Страница PDF (с единицы) → блоки книги с неё: (вид, текст с пометками). Блок с
    нескольких страниц входит в каждую; пометка — с какой стороны он продолжается."""
    from pdf2fb2.stages.review import book_items, item_pages0, show_item

    out: dict[int, list[tuple[str, str]]] = {}
    for it in book_items(book):
        pages = sorted(item_pages0(it.sources))
        if not pages or not it.text.strip():
            continue
        lo, hi = pages[0], pages[-1]
        for p0 in pages:
            t = show_item(it)
            if len(t) > MAX_BLOCK_CHARS:
                # кусок этой страницы у длинного абзаца: начатый раньше — его конец
                tail = lo < p0 and hi == p0
                t = "…" + t[-MAX_BLOCK_CHARS:] if tail else t[:MAX_BLOCK_CHARS] + "…"
            if lo < p0:
                t = "⟨начат на прошлой стр.⟩ " + t
            if hi > p0:
                t += " ⟨продолжается на след. стр.⟩"
            out.setdefault(p0 + 1, []).append((it.kind, t))
    return out


def prose_pages(blocks: dict[int, list[tuple[str, str]]]) -> list[int]:
    """Страницы с прозой: ≥ `MIN_PAGE_CHARS` знаков абзацев книги."""
    return sorted(
        p
        for p, bs in blocks.items()
        if sum(len(t) for kind, t in bs if kind in ("para", "cite", "subtitle")) >= MIN_PAGE_CHARS
    )


def pick_pages(blocks: dict[int, list[tuple[str, str]]], k: int) -> list[int]:
    """`k` страниц равномерно по страницам с прозой — детерминированно."""
    ok = prose_pages(blocks)
    if k <= 0 or not ok:
        return []
    if len(ok) <= k:
        return ok
    return sorted({ok[int((i + 0.5) * len(ok) / k)] for i in range(k)})


def build_prompt(blocks: list[tuple[str, str]]) -> str:
    return PROMPT.format(
        classes="\n".join(f"- {i}: {n}. {d}" for i, n, d in CLASSES),
        blocks="\n".join(f"b{i} {t}" for i, (_, t) in enumerate(blocks, 1)) or "(пусто)",
        max_findings=MAX_FINDINGS,
    )


_BLOCK = re.compile(r"b(\d+)")


def block_quotes(raw: object, blocks: list[tuple[str, str]]) -> object:
    """Цитата — номер блока («b1»), а не текст: так модель отвечает, когда блок — мусор
    без слов («� �»). Номер проверяем кодом (такой блок есть), цитата — текст блока."""
    items = raw.get("defects") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return raw
    for x in items:
        if not isinstance(x, dict):
            continue
        m = _BLOCK.fullmatch(str(x.get("where") or "").strip().lower())
        if m and 1 <= int(m.group(1)) <= len(blocks):
            text = blocks[int(m.group(1)) - 1][1]
            for mark in ("⟨начат на прошлой стр.⟩", "⟨продолжается на след. стр.⟩"):
                text = text.replace(mark, "")
            x["where"] = " ".join(text.split()[:8]).rstrip("…")
            x["block"] = x.get("block") or m.group(0)
    return raw


# --- итог ------------------------------------------------------------------------------


@dataclass
class PageVerdict:
    page: int
    findings: list[Finding] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    cost: float = 0.0
    cached: bool = False
    error: str = ""


@dataclass
class Result:
    pages: list[int] = field(default_factory=list)  # выборка
    verdicts: list[PageVerdict] = field(default_factory=list)  # судимые страницы
    model: str = ""
    cost: float = 0.0
    skipped: str = ""  # почему этап не выполнен целиком или частью
    eligible: int = 0  # страниц с прозой, из которых выборка

    @property
    def judged(self) -> list[PageVerdict]:
        return [v for v in self.verdicts if not v.error]

    @property
    def broken(self) -> list[PageVerdict]:
        return [v for v in self.judged if v.findings]

    def line(self) -> str:
        """Строка шапки отчёта рядом с ✅/⚠️/❌."""
        m = len(self.judged)
        if not m:
            return f"судья не смотрел: {self.skipped or 'нет страниц с текстом'}"
        return f"судья видит разрывы абзацев на {len(self.broken)} стр. из {m}"

    def check(self) -> Check:
        m = len(self.judged)
        numbers = {
            "pages": len(self.pages),
            "judged": m,
            "broken": len(self.broken),
            "classes": dict(Counter(f.cls for v in self.judged for f in v.findings)),
            "errors": sum(1 for v in self.verdicts if v.error),
            "cost": round(self.cost, 6),
        }
        if not m:
            quiet = self.skipped in ("", "без моделей", "выключен")
            return Check(NAME, OK if quiet else WARN, self.line(), numbers=numbers)
        parts = [self.line()]
        if len(self.pages) > m:
            parts.append(f"не судимы {len(self.pages) - m} из выборки: {self.skipped}")
        parts.append(f"страницы {', '.join(str(v.page) for v in self.judged)}")
        parts.append(f"${self.cost:.4f}")
        details = [
            f"стр. {v.page} · {f.cls} — {f.note}" + (f" «{f.where[:80]}»" if f.where else "")
            for v in self.broken
            for f in v.findings
        ]
        return Check(NAME, WARN if self.broken else OK, "; ".join(parts), details, numbers)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")


def settings(client) -> tuple[int, float]:
    """Сколько страниц и какой потолок на книгу — из конфига этапа."""
    try:
        st = client.stage(STAGE)
    except (KeyError, AttributeError):
        return PAGES, MAX_USD
    return int(st.get("pages", PAGES)), float(st.get("max_usd", MAX_USD))


def judge_book(
    doc: Doc, book: Book, pdf: Path, client, pages: int | None = None, max_usd: float | None = None
) -> Result:
    """Судья по выборке страниц книги. `BudgetExceeded` не пробрасывается: страницы без
    ответа остаются не судимыми, причина — в `skipped`."""
    from pdf2fb2.llm.client import BudgetExceeded, LLMError

    k, cap = settings(client)
    k = k if pages is None else pages
    cap = cap if max_usd is None else max_usd
    res = Result()
    by_page = page_blocks(book)
    res.eligible = len(prose_pages(by_page))
    res.pages = pick_pages(by_page, k)
    try:
        res.model = client.stage(STAGE).get("model", "")
    except (KeyError, AttributeError):
        pass
    lines = doc.page_lines()
    classes = {c[0] for c in CLASSES}
    for p in res.pages:
        if res.cost >= cap:
            res.skipped = f"потолок ${cap:.2f} на книгу"
            break
        blocks = by_page[p]
        v = PageVerdict(p)
        try:
            img = render_pdf_page(pdf, p)
            r = client.chat(STAGE, build_prompt(blocks), system=SYSTEM, images=[img])
            v.cost, v.cached = r.cost, r.cached
            raw = r.json()
        except BudgetExceeded as e:
            res.skipped = str(e)
            break
        except (LLMError, json.JSONDecodeError, ValueError, RuntimeError) as e:
            v.error = f"{type(e).__name__}: {str(e)[:200]}"
            res.verdicts.append(v)
            res.cost += v.cost
            continue
        near = " ".join(ln.text for q in (p - 2, p - 1, p) for ln in lines.get(q, []))
        raw = block_quotes(raw, blocks)
        v.findings, v.dropped = verify(raw, classes, "\n".join(t for _, t in blocks), near)
        res.verdicts.append(v)
        res.cost += v.cost
    if not res.skipped and any(v.error for v in res.verdicts):
        res.skipped = "ошибка ответа модели"
    return res
