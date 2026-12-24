"""Визуальный судья (`docs/evals.md`, разд. 5.2 В и 10; этап 20, шаг 6): модель смотрит на
страницу PDF и на то же место готовой книги и называет беды из каталога дефектов.

Инструмент лаборатории, не конвейера: в отчёт и обычный `convert` не входит.

- **Пара картинок.** Страница PDF — PyMuPDF (серым, ~900 пикселей по ширине). Место книги —
  HTML из `reader.py`, от якоря `page-N` до следующего якоря страницы; снимок Playwright
  (ширина колонки текста ~760 пикселей, масштаб 1). Сноски, на которые ссылается это место,
  дорисовываются под ним блоком «Сноски» (в книге они в конце). Если у страницы нет своего
  якоря (абзац начат раньше), место начинается с ближайшего якоря до неё — с хвоста
  прошлой страницы; судья об этом предупреждён.
- **Вход модели**: обе картинки в случайном (повторяемом) порядке с подписями, классы
  каталога, видимые на паре страниц (id, название, описание), и текст книги этого места
  блоками с номерами `b1…`. Текстовый слой PDF модели не даётся: правда о странице — её
  картинка.
- **Выход** — JSON `{"defects": [{"class", "where", "block", "note"}]}`; пустой список —
  «на этой паре бед нет». Код проверяет каждую находку: класс из списка, цитата `where` есть
  в тексте книги этого места или в текстовом слое PDF (страница ±1). Непроверяемое
  отбрасывается с причиной.

Судье не верим, пока не измерили (`judgeeval.py`): мутации, справочный набор, повторяемость.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pdf2fb2.checks import words

STAGE = "judge"
PDF_WIDTH = 900  # пикселей по ширине страницы PDF
BOOK_WIDTH = 860  # окно браузера: колонка текста reader.py — 42em × 18px ≈ 760 + поля
MAX_BOOK_HEIGHT = 4000  # снимок книги длиннее обрезается (судья предупреждён)
MAX_BLOCK_CHARS = 1500  # текста блока в запросе; длиннее — сокращается с «…»
MAX_FINDINGS = 12

# классы каталога, которые видны на паре «страница PDF — то же место книги». Не видны:
# S3 (уровень — по всей книге), S4, N2 (концевые — в другом месте книги), M1, F6
# (иллюстрация — нужна вся книга), D2 (свой OCR — та же беда, что T3, для судьи)
VISIBLE = [
    "T1", "T2", "T3", "T4", "T5", "T6",
    "P1", "P2", "P3", "P4", "P5", "P6",
    "S1", "S2", "S5", "S6", "S7", "S8",
    "N1", "N3",
    "B1", "B2", "B3",
    "F1", "F2", "F3", "F4", "F5",
]  # fmt: skip

SYSTEM = """Ты — придирчивый корректор электронных книг. Программа сделала из PDF электронную
книгу (FB2). Тебе показывают страницу оригинала (PDF) и то же место готовой книги. Найди,
что читатель книги увидит как дефект по сравнению с оригиналом. Отвечай только о том, что
видно на картинках и в тексте; не придумывай. Если всё в порядке — пустой список."""

PROMPT = """{order}

Место книги — от начала этой страницы PDF до начала следующей: в нём может быть хвост
абзаца с прошлой страницы и начало абзаца со следующей — это нормально.{partial}

НЕ дефекты (так и должно быть в электронной книге):
- другие переносы строк и ширина колонки; слова, разорванные переносом в PDF, в книге целые;
- нет колонтитулов, номеров страниц, полей; другой шрифт и размер;
- сноски у книги в конце — здесь они показаны под местом блоком «Сноски»; метка сноски —
  надстрочная ссылка;
- формулы и рисунки — картинками, их вид не сравнивай; абзацы в книге с отступом первой
  строки.

Дефекты — только классы из списка (поле "class" — id):
{classes}

Текст книги этого места, по блокам (# — заголовок, ### — подзаголовок, > — цитата или
врезка, | — строка таблицы, [сноска] — текст сноски; длинный блок сокращён в конце «…» —
по сокращению о потере текста не суди, смотри картинку):
{blocks}

Верни JSON:
{{"defects": [{{"class": "id из списка",
  "where": "дословная цитата 3–8 слов из текста книги выше (или с картинки PDF, если в книге
            этого текста нет), по которой видно место",
  "block": "номер блока книги (b3) или null",
  "note": "одно предложение: что не так"}}]}}
Не больше {max_findings} находок; одна находка на одно место. Если дефектов нет —
{{"defects": []}}."""

# классы «в книге лишнее»: цитата обязана быть из книги — если она находится только в PDF,
# находка противоречит сама себе (колонтитул PDF, которого в книге нет)
IN_BOOK = {"T2", "T5"}

_ORDER = {
    "pdf-first": "Картинка 1 — страница PDF (оригинал). Картинка 2 — то же место в книге.",
    "book-first": "Картинка 1 — место в книге. Картинка 2 — страница PDF (оригинал).",
}


@dataclass
class Finding:
    cls: str
    where: str
    note: str
    block: str = ""
    found_in: str = ""  # где нашлась цитата: book, pdf, "" (цитаты нет)


@dataclass
class Pair:
    """Пара картинок для страницы `page` (с единицы) и текст места книги."""

    page: int
    pdf_png: bytes
    book_png: bytes
    blocks: list[str]  # «b1 # Заголовок», «b2 текст…»
    start: str  # якорь, с которого начато место
    partial: bool = False  # место книги обрезано по высоте
    empty: bool = False  # в книге для страницы ничего нет


@dataclass
class Verdict:
    book: str
    page: int
    order: str
    findings: list[Finding] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    model: str = ""
    cost: float = 0.0
    cached: bool = False
    usage: dict = field(default_factory=dict)
    error: str = ""
    tag: str = ""

    @property
    def classes(self) -> set[str]:
        return {f.cls for f in self.findings}

    def to_json(self) -> dict:
        return asdict(self)


# --- картинки ---------------------------------------------------------------------------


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


_PAGE_ID = re.compile(r"^page-(\d+)$")


def anchors(ids: list[str]) -> list[int]:
    return sorted({int(m[1]) for i in ids if (m := _PAGE_ID.match(i))})


def span(page: int, pages: list[int]) -> tuple[str | None, str | None]:
    """Якорь начала места страницы `page` и якорь конца (следующей страницы) или None."""
    before = [p for p in pages if p <= page]
    after = [p for p in pages if p > page]
    start = f"page-{before[-1]}" if before else None
    end = f"page-{after[0]}" if after else None
    return start, end


# JS: вырезать из страницы reader.py место от якоря до якоря, приписать его сноски,
# заменить им тело страницы; вернуть блоки текста. Якорь заголовка — <span> внутри <hN>.
_CUT = r"""
([startId, endId, withPrev]) => {
  const block = (el) => {
    if (!el) return null;
    return el.closest('h1,h2,h3,h4,h5,h6') || el.closest('table') || el;
  };
  const notesDiv = document.querySelector('div.notes');
  let s = block(document.getElementById(startId));
  if (!s || (notesDiv && notesDiv.contains(s))) return null;
  if (withPrev) {  // страница могла начаться хвостом абзаца, начатого раньше
    const all = Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,h6,p,tr,figure'))
      .filter(x => !(notesDiv && notesDiv.contains(x)) && !x.closest('nav'));
    const k = all.findIndex(x => x === s || s.contains(x) ||
      (s.compareDocumentPosition(x) & Node.DOCUMENT_POSITION_FOLLOWING));
    if (k > 0) {
      const p = all[k - 1];
      if (!p.closest('h1.book') && !p.classList.contains('author')) s = block(p);
    }
  }
  let e = block(endId ? document.getElementById(endId) : null);
  if (e && notesDiv && notesDiv.contains(e)) e = null;
  const r = document.createRange();
  r.setStartBefore(s);
  if (e) r.setEndBefore(e);
  else if (notesDiv) r.setEndBefore(notesDiv);
  else r.setEndAfter(document.body.lastChild);
  const box = document.createElement('div');
  box.className = 'judge-place';
  box.appendChild(r.cloneContents());
  const seen = new Set();
  const notes = [];
  box.querySelectorAll('a.note').forEach(a => {
    const id = (a.getAttribute('href') || '').slice(1);
    if (!id || seen.has(id)) return;
    seen.add(id);
    const n = document.getElementById(id);
    if (n && notesDiv && notesDiv.contains(n)) notes.push(n.cloneNode(true));
  });
  const blocks = [];
  const walk = (root, notePart) => {
    root.querySelectorAll('h1,h2,h3,h4,h5,h6,p,tr,figure').forEach(el => {
      if (el.tagName === 'P' && el.closest('td,th')) return;
      if (notePart && el.tagName === 'H2') return;
      let t = (el.innerText || '').replace(/\s+/g, ' ').trim();
      let pre = '';
      if (/^H\d$/.test(el.tagName)) pre = '#'.repeat(Math.min(+el.tagName[1], 4)) + ' ';
      else if (el.classList.contains('subtitle')) pre = '### ';
      else if (el.tagName === 'TR') {
        t = Array.from(el.children).map(c => (c.innerText || '').replace(/\s+/g, ' ').trim())
          .join(' | ');
        pre = '| ';
      } else if (el.tagName === 'FIGURE') { t = '[рисунок' + (t ? ': ' + t : '') + ']'; }
      else if (el.closest('blockquote,.epigraph,.poem')) pre = '> ';
      if (notePart) pre = '[сноска] ' + pre;
      if (t) blocks.push(pre + t);
    });
  };
  walk(box, false);
  document.body.innerHTML = '';
  document.body.appendChild(box);
  if (notes.length) {
    const nd = document.createElement('div');
    nd.className = 'notes';
    const h = document.createElement('h2');
    h.textContent = 'Сноски';
    nd.appendChild(h);
    notes.forEach(n => nd.appendChild(n));
    document.body.appendChild(nd);
    walk(nd, true);
  }
  document.querySelectorAll('img').forEach(i => i.loading = 'eager');
  document.body.style.margin = '1em auto';
  return blocks;
}
"""


class Renderer:
    """Снимки мест книги через Playwright; HTML книги (`reader.render`) — раз на FB2."""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._tmp = tempfile.TemporaryDirectory(prefix="judge-")
        self._books: dict[Path, tuple[Path, list[int]]] = {}

    def __enter__(self) -> Renderer:
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch()
        return self

    def __exit__(self, *exc) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._pw is not None:
            self._pw.stop()
        self._tmp.cleanup()

    def _book(self, fb2: Path) -> tuple[Path, list[int]]:
        fb2 = fb2.resolve()
        if fb2 not in self._books:
            from pdf2fb2.reader import render

            key = hashlib.sha256(str(fb2).encode()).hexdigest()[:12]
            out = Path(self._tmp.name) / key
            render(fb2, out)
            ids = json.loads((out / "ids.json").read_text(encoding="utf-8"))["ids"]
            self._books[fb2] = (out / "index.html", anchors(ids))
        return self._books[fb2]

    def _place(self, fb2: Path, page: int):
        """Открыть книгу в браузере и оставить на странице только место для `page`:
        (страница браузера или None, блоки текста, якорь начала, папка книги)."""
        index, pages = self._book(fb2)
        start, end = span(page, pages)
        if start is None:
            return None, [], "", index.parent
        assert self._browser is not None
        pg = self._browser.new_page(
            viewport={"width": BOOK_WIDTH, "height": 1200}, device_scale_factor=1
        )
        pg.goto(index.as_uri())
        blocks = pg.evaluate(_CUT, [start, end, start == f"page-{page}"])
        if blocks is None:
            pg.close()
            return None, [], start, index.parent
        return pg, blocks, start, index.parent

    def book_place(self, fb2: Path, page: int) -> tuple[bytes, list[str], str, bool]:
        """Снимок места книги для страницы `page`, блоки текста, якорь начала, обрезан ли."""
        pg, blocks, start, _ = self._place(fb2, page)
        if pg is None:
            return b"", [], start, False
        try:
            pg.wait_for_load_state("load")
            height = pg.evaluate("document.documentElement.scrollHeight")
            partial = height > MAX_BOOK_HEIGHT
            png = pg.screenshot(
                full_page=not partial,
                clip={"x": 0, "y": 0, "width": BOOK_WIDTH, "height": MAX_BOOK_HEIGHT}
                if partial
                else None,
            )
        finally:
            pg.close()
        return png, blocks, start, partial

    def place_html(self, fb2: Path, page: int) -> tuple[str, list[str], Path]:
        """То же место, что видит судья, HTML-кусок (для разметки человеком, `labels.py`):
        HTML, блоки текста, папка книги (картинки — `img/` в ней). Пустой HTML — места нет."""
        pg, blocks, _, folder = self._place(fb2, page)
        if pg is None:
            return "", [], folder
        try:
            body = pg.evaluate("document.body.innerHTML")
        finally:
            pg.close()
        return body, blocks, folder

    def pair(self, pdf: Path, fb2: Path, page: int) -> Pair:
        png, blocks, start, partial = self.book_place(fb2, page)
        numbered = [
            f"b{i} {b[:MAX_BLOCK_CHARS]}" + ("…" if len(b) > MAX_BLOCK_CHARS else "")
            for i, b in enumerate(blocks, 1)
        ]
        return Pair(
            page,
            render_pdf_page(pdf, page),
            png,
            numbered,
            start,
            partial,
            empty=not blocks,
        )


# --- запрос и проверка ответа --------------------------------------------------------------


def class_list(ids: list[str] | None = None) -> list[tuple[str, str, str]]:
    """(id, название, описание) видимых классов каталога в порядке каталога."""
    from pdf2fb2.defects import load

    cat = load()
    want = set(ids or VISIBLE)
    return [(d.id, d.name, d.description) for d in cat.values() if d.id in want]


def order_for(book: str, page: int, salt: str = "") -> str:
    """Порядок картинок: случайный, но повторяемый для пары."""
    rnd = random.Random(f"{book}:{page}:{salt}")
    return rnd.choice(["pdf-first", "book-first"])


def build_prompt(pair: Pair, classes: list[tuple[str, str, str]], order: str) -> str:
    partial = (
        "\nСнимок книги обрезан снизу по высоте: о том, что ниже обреза, не суди."
        if pair.partial
        else ""
    )
    if pair.empty:
        partial += "\nДля этой страницы в книге ничего не нашлось — картинка книги пустая."
    return PROMPT.format(
        order=_ORDER[order],
        partial=partial,
        classes="\n".join(f"- {i}: {n}. {d}" for i, n, d in classes),
        blocks="\n".join(pair.blocks) or "(пусто)",
        max_findings=MAX_FINDINGS,
    )


def _squash(s: str) -> str:
    return "".join(words(s))


def verify(
    raw: object, classes: set[str], book_text: str, pdf_text: str
) -> tuple[list[Finding], list[str]]:
    """Находки модели → проверенные; непроверяемые — с причиной."""
    if isinstance(raw, list):  # голый список вместо {"defects": [...]} — тоже ответ
        raw = {"defects": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("defects"), list):
        return [], ["ответ не по схеме: нет списка defects"]
    book_sq, pdf_sq = _squash(book_text), _squash(pdf_text)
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
            frags = [q for f in re.split(r"\s*(?:\||…|\.\.\.)\s*", where) if len(q := _squash(f))]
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
        key = (cls, block or _squash(where)[:30])
        if key in seen:
            continue
        seen.add(key)
        out.append(Finding(cls, where, note, block, found))
    return out[:MAX_FINDINGS], dropped


def judge_pair(
    client,
    pair: Pair,
    book: str,
    pdf_text: str,
    classes: list[tuple[str, str, str]] | None = None,
    order: str | None = None,
    tag: str = "",
    stage: str = STAGE,
    **overrides,
) -> Verdict:
    """Один вызов судьи на пару. `tag` меняет запрос (для повторов мимо кэша)."""
    from pdf2fb2.llm import LLMError

    classes = classes or class_list()
    order = order or order_for(book, pair.page)
    prompt = build_prompt(pair, classes, order)
    if tag:
        prompt += f"\n\n(проверка {tag})"
    images = (
        [pair.pdf_png, pair.book_png] if order == "pdf-first" else [pair.book_png, pair.pdf_png]
    )
    images = [im for im in images if im]
    st = {**client.stage(stage), **overrides}
    v = Verdict(book, pair.page, order, model=st["model"], tag=tag)
    try:
        r = client.chat(stage, prompt, system=SYSTEM, images=images, **overrides)
        v.cost, v.cached, v.usage = r.cost, r.cached, r.usage
        raw = r.json()
    except (LLMError, json.JSONDecodeError, ValueError) as e:
        v.error = f"{type(e).__name__}: {str(e)[:200]}"
        return v
    book_text = "\n".join(pair.blocks)
    v.findings, v.dropped = verify(raw, {c[0] for c in classes}, book_text, pdf_text)
    return v


def parse_pages(spec: str, n: int) -> list[int]:
    """«3,5-7» → [3, 5, 6, 7] в пределах 1…n."""
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        lo, hi = int(a), int(b or a)
        out += [p for p in range(lo, hi + 1) if 1 <= p <= n]
    return sorted(set(out))


def run(
    pdf: Path,
    fb2: Path,
    pages: list[int],
    client=None,
    save_images: Path | None = None,
    **overrides,
) -> list[Verdict]:
    """Судья по страницам книги: вердикт на страницу."""
    from pdf2fb2.llm import Client

    client = client or Client()
    texts = pdf_page_texts(pdf)
    classes = class_list()
    out = []
    with Renderer() as r:
        for p in pages:
            pair = r.pair(pdf, fb2, p)
            if save_images is not None:
                save_images.mkdir(parents=True, exist_ok=True)
                (save_images / f"{pdf.stem}-p{p}-pdf.png").write_bytes(pair.pdf_png)
                if pair.book_png:
                    (save_images / f"{pdf.stem}-p{p}-book.png").write_bytes(pair.book_png)
            near = "\n".join(texts[i] for i in (p - 2, p - 1, p) if 0 <= i < len(texts))
            out.append(judge_pair(client, pair, pdf.stem, near, classes, **overrides))
    return out
