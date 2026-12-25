"""Визуальный судья (`docs/research/2026-12-24-evals.md`, разд. 5.2 В, и
`docs/reports/2026-12-24-visual-judge.md`; этап 20, шаг 6): модель смотрит на
страницу PDF и на то же место готовой книги и называет беды из каталога дефектов.

Инструмент лаборатории, не конвейера: в отчёт и обычный `convert` не входит.

- **Пара картинок.** Страница PDF — PyMuPDF (серым, ~900 пикселей по ширине). Место книги —
  HTML из `reader.py`: ровно блоки книги, в которых есть текст страницы (карта мест,
  `placemap`); части абзацев с соседних страниц — серым с меткой. Снимок Playwright (ширина
  колонки текста ~760 пикселей, масштаб 1). Сноски, на которые ссылается это место,
  дорисовываются под ним блоком «Сноски» (в книге они в конце).
- **Проверка показа** (`placemap.check_place`): совпадает ли показанное место со страницей
  по словам. Пара, не прошедшая её, — «ошибка показа»: в замер не идёт.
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
    "T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8",
    "P1", "P2", "P3", "P4", "P5", "P6",
    "S1", "S2", "S5", "S6", "S7", "S8",
    "N1", "N3",
    "B1", "B2", "B3",
    "F1", "F2", "F3", "F4", "F5", "F7",
]  # fmt: skip

SYSTEM = """Ты — придирчивый корректор электронных книг. Программа сделала из PDF электронную
книгу (FB2). Тебе показывают страницу оригинала (PDF) и то же место готовой книги. Найди,
что читатель книги увидит как дефект по сравнению с оригиналом. Отвечай только о том, что
видно на картинках и в тексте; не придумывай. Если всё в порядке — пустой список."""

PROMPT = """{order}

Место книги — блоки книги, в которых есть текст этой страницы PDF. Если абзац начат на
прошлой странице или продолжен на следующей, он показан целиком, но часть с соседней
страницы — серым с меткой «← с прошлой стр.» или «на след. стр. →» (в тексте ниже —
⟨с прошлой стр.: …⟩, ⟨на след. стр.: …⟩). Эти части — не лишний текст и не дубль: о них
не суди, сравнивай со страницей PDF только остальное.{partial}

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
    start: str  # какие блоки книги показаны («12–15»)
    partial: bool = False  # место книги обрезано по высоте
    empty: bool = False  # в книге для страницы ничего нет
    check: dict = field(default_factory=dict)  # проверка показа (`placemap.check_place`)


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


# JS: вырезать из страницы reader.py место — блоки `data-s` от lo до hi (`placemap`),
# приглушить части блоков с соседних страниц, приписать сноски места, заменить им тело
# страницы; вернуть текст блоков (с пометками ⟨…⟩), текст без соседних частей и сноски.
_CUT = r"""
([lo, hi, splits]) => {
  const block = (el) => el && (el.closest('h1,h2,h3,h4,h5,h6') || el.closest('table') || el);
  const notesDiv = document.querySelector('div.notes');
  const s = block(document.querySelector(`[data-s="${lo}"]`));
  const e = block(document.querySelector(`[data-s="${hi}"]`));
  if (!s || !e) return null;
  const MARK = 'font:italic 12px/1.2 sans-serif;color:#666;background:#ececec;' +
    'border-radius:3px;padding:0 .35em;margin:0 .3em;white-space:nowrap';
  const DIM = 'color:#a3a3a3';
  const mark = (el, a, b) => {  // знаки [0, a) — с прошлой стр., [b, …) — со следующей
    const texts = () => {
      const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      const all = [];
      while (w.nextNode()) all.push(w.currentNode);
      return all;
    };
    const pos = texts().reduce((n, t) => n + t.data.length, 0);
    const cut = (kind, from, to) => {  // обернуть знаки [from, to) в span
      let p = 0;
      const spans = [];
      for (const n of texts()) {
        const len = n.data.length;
        const x = Math.max(from, p), y = Math.min(to, p + len);
        if (x < y) {
          let t = n;
          if (x > p) t = t.splitText(x - p);
          if (y < p + len) t.splitText(y - x);
          const sp = document.createElement('span');
          sp.className = 'judge-' + kind;
          sp.style.cssText = DIM;
          t.parentNode.insertBefore(sp, t);
          sp.appendChild(t);
          spans.push(sp);
        }
        p += len;
      }
      return spans;
    };
    const label = (text, before) => {
      const m = document.createElement('span');
      m.className = 'judge-mark';
      m.style.cssText = MARK;
      m.textContent = text;
      before.parentNode.insertBefore(m, before);
    };
    if (b !== null && b < pos) {
      const sp = cut('next', b, pos);
      if (sp.length) label('на след. стр. →', sp[0]);
    }
    if (a > 0) {
      const sp = cut('prev', 0, Math.min(a, pos));
      if (sp.length) label('← с прошлой стр.', sp[0]);
    }
  };
  for (const [k, [a, b]] of Object.entries(splits)) {
    const el = document.querySelector(`[data-s="${k}"]`);
    if (el) mark(el, a, b);
  }
  const r = document.createRange();
  r.setStartBefore(s);
  r.setEndAfter(e);
  const box = document.createElement('div');
  box.className = 'judge-place';
  box.appendChild(r.cloneContents());
  const seen = new Set();
  const notes = [];
  box.querySelectorAll('a.note').forEach(a => {
    // сноска соседней страницы: ссылка в приглушённой части или сама целиком приглушена
    const dim = Array.from(a.querySelectorAll('.judge-prev,.judge-next'))
      .map(x => x.textContent).join('').trim();
    if (a.closest('.judge-prev,.judge-next') || (dim && dim === a.textContent.trim())) return;
    const id = (a.getAttribute('href') || '').slice(1);
    if (!id || seen.has(id)) return;
    seen.add(id);
    const n = document.getElementById(id);
    if (n && notesDiv && notesDiv.contains(n)) notes.push(n.cloneNode(true));
  });
  const text = (el, own) => {
    const c = el.cloneNode(true);
    c.querySelectorAll('.judge-mark').forEach(x => x.remove());
    c.querySelectorAll('.judge-prev,.judge-next').forEach(x => {
      if (own) { x.remove(); return; }
      const w = x.classList.contains('judge-prev') ? 'с прошлой стр.' : 'на след. стр.';
      x.replaceWith(document.createTextNode(` ⟨${w}: ${x.textContent}⟩ `));
    });
    return (c.textContent || '').replace(/\s+/g, ' ').trim();
  };
  const blocks = [], own = [], noteText = [];
  const walkBlocks = (root, notePart) => {
    root.querySelectorAll('h1,h2,h3,h4,h5,h6,p,tr,figure').forEach(el => {
      if (el.tagName === 'P' && el.closest('td,th')) return;
      if (notePart && el.tagName === 'H2') return;
      let t = text(el, false), o = text(el, true);
      let pre = '';
      if (/^H\d$/.test(el.tagName)) pre = '#'.repeat(Math.min(+el.tagName[1], 4)) + ' ';
      else if (el.classList.contains('subtitle')) pre = '### ';
      else if (el.tagName === 'TR') {
        t = o = Array.from(el.children).map(c => text(c, true)).join(' | ');
        pre = '| ';
      } else if (el.tagName === 'FIGURE') { t = '[рисунок' + (t ? ': ' + t : '') + ']'; o = ''; }
      else if (el.closest('blockquote,.epigraph,.poem')) pre = '> ';
      if (notePart) { pre = '[сноска] ' + pre; noteText.push(o); }
      else own.push(o);
      if (t) blocks.push(pre + t);
    });
  };
  walkBlocks(box, false);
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
    walkBlocks(nd, true);
  }
  document.querySelectorAll('img').forEach(i => i.loading = 'eager');
  document.body.style.margin = '1em auto';
  return {blocks, own, notes: noteText};
}
"""


# JS: выделить в месте книги то, к чему замечание человека (`notes.py`): знаки [a, b) блока
# `data-s` = k красным, без знаков — весь блок рамкой. Метки «с прошлой стр.» не считаются.
_MARK = r"""
([k, a, b]) => {
  const el = document.querySelector(`[data-s="${k}"]`);
  if (!el) return false;
  if (a === null || b === null || b <= a) {
    el.style.outline = '3px solid #e00'; el.style.outlineOffset = '3px';
    return true;
  }
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const all = [];
  while (w.nextNode()) {
    if (!w.currentNode.parentElement.closest('.judge-mark')) all.push(w.currentNode);
  }
  let p = 0;
  for (const n of all) {
    const len = n.data.length, x = Math.max(a, p), y = Math.min(b, p + len);
    if (x < y) {
      let t = n;
      if (x > p) t = t.splitText(x - p);
      if (y < p + len) t.splitText(y - x);
      const m = document.createElement('span');
      m.style.cssText = 'background:#ffb0b0;border-bottom:3px solid #e00';
      t.parentNode.insertBefore(m, t);
      m.appendChild(t);
    }
    p += len;
  }
  return true;
}
"""


@dataclass
class Place:
    """Место книги для страницы: блоки текста (с пометками частей с соседних страниц),
    проверка показа (`placemap.check_place`)."""

    blocks: list[str]
    check: dict
    span: str = ""  # «блоки 12–15» — какие элементы книги показаны


class Renderer:
    """Снимки мест книги через Playwright. HTML книги (`reader.render`) и карта мест
    (`placemap.build`) — раз на FB2; место страницы — по карте, не по якорям."""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._tmp = tempfile.TemporaryDirectory(prefix="judge-")
        self._books: dict[tuple[Path, Path], tuple[Path, object]] = {}
        self._texts: dict[Path, list[str]] = {}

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

    def texts(self, pdf: Path) -> list[str]:
        pdf = pdf.resolve()
        if pdf not in self._texts:
            self._texts[pdf] = pdf_page_texts(pdf)
        return self._texts[pdf]

    def _book(self, pdf: Path, fb2: Path):
        key = (pdf.resolve(), fb2.resolve())
        if key not in self._books:
            from pdf2fb2 import placemap
            from pdf2fb2.reader import render

            pm = placemap.build(fb2, self.texts(pdf))
            name = hashlib.sha256(str(key).encode()).hexdigest()[:12]
            out = Path(self._tmp.name) / name
            render(fb2, out, pm.reader_map())
            index = out / "index.html"
            # просмотр рядом с PDF (скрипт) судье не нужен
            index.write_text(
                re.sub(r"<script>.*?</script>", "", index.read_text("utf-8"), flags=re.S),
                "utf-8",
            )
            self._books[key] = (index, pm)
        return self._books[key]

    def _place(self, pdf: Path, fb2: Path, page: int):
        """Открыть книгу в браузере и оставить только место для `page`:
        (страница браузера или None, Place, папка книги)."""
        from pdf2fb2 import placemap

        index, pm = self._book(pdf, fb2)
        idx = pm.place(page)
        if not idx:
            return (
                None,
                Place([], {"ok": True, "reason": "места нет", "checked": False}),
                (index.parent),
            )
        splits = {i: list(sp) for i in idx if (sp := pm.split(i, page)) != (0, None)}
        assert self._browser is not None
        pg = self._browser.new_page(
            viewport={"width": BOOK_WIDTH, "height": 1200}, device_scale_factor=1
        )
        pg.goto(index.as_uri())
        res = pg.evaluate(_CUT, [idx[0], idx[-1], splits])
        if res is None:
            pg.close()
            return (
                None,
                Place([], {"ok": False, "reason": "блоки не нашлись в HTML"}),
                (index.parent),
            )
        t = self.texts(pdf)
        near = [t[i] for i in (page - 2, page) if 0 <= i < len(t)]
        check = placemap.check_place(
            t[page - 1] if 0 < page <= len(t) else "",
            near,
            res["own"],
            res["notes"],
            pm.near_bigrams(idx),
        )
        return pg, Place(res["blocks"], check.to_json(), f"{idx[0]}–{idx[-1]}"), index.parent

    def book_place(
        self, pdf: Path, fb2: Path, page: int, mark: tuple | None = None
    ) -> tuple[bytes, Place, bool]:
        """Снимок места книги для страницы `page`, место (блоки, проверка), обрезан ли.
        `mark` — (блок карты мест, начало, конец): выделить место замечания человека."""
        pg, place, _ = self._place(pdf, fb2, page)
        if pg is None:
            return b"", place, False
        try:
            if mark is not None:
                pg.evaluate(_MARK, list(mark))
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
        return png, place, partial

    def place_html(self, pdf: Path, fb2: Path, page: int) -> tuple[str, Place, Path]:
        """То же место, что видит судья, HTML-кусок (для показа человеку рядом с PDF):
        HTML, место (блоки, проверка), папка книги (картинки — `img/` в ней). Пустой HTML —
        места нет. Пометки частей с соседних страниц — стилями в самом HTML."""
        pg, place, folder = self._place(pdf, fb2, page)
        if pg is None:
            return "", place, folder
        try:
            body = pg.evaluate("document.body.innerHTML")
        finally:
            pg.close()
        return body, place, folder

    def book_map(self, pdf: Path, fb2: Path):
        """Карта мест книги (`placemap.PageMap`), та же, по которой режется место."""
        return self._book(pdf, fb2)[1]

    def pair(self, pdf: Path, fb2: Path, page: int, mark: tuple | None = None) -> Pair:
        png, place, partial = self.book_place(pdf, fb2, page, mark)
        numbered = [
            f"b{i} {b[:MAX_BLOCK_CHARS]}" + ("…" if len(b) > MAX_BLOCK_CHARS else "")
            for i, b in enumerate(place.blocks, 1)
        ]
        return Pair(
            page,
            render_pdf_page(pdf, page),
            png,
            numbered,
            place.span,
            partial,
            empty=not place.blocks,
            check=place.check,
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
