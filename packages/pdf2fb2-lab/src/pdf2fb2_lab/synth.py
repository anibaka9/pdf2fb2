"""Синтетический набор (этап 20, шаг 7): PDF, собранные нами из известного текста, —
эталон по построению, нацеленный на классы каталога, для которых мало настоящих книг.

Каждый документ — рецепт (`RECIPES`: язык, источник текста, сид, приёмы вёрстки). Из
рецепта собирается модель книги (`Item`: заголовки, абзацы со сносками и пометами на
полях, стихи, эпиграфы, таблицы без линеек, врезки в рамке, концевые примечания), её
набирает свой наборщик на PyMuPDF (переносы, выключка, две колонки, сноски с меткой
отдельной строкой и продолжением на следующей странице, рубрики и заметки на полях с обеих
сторон разворота, метки страниц оригинала «[N]», колонтитул-адрес внизу), при нужде —
старинные цифры в символах частного использования и «скан» с чужим OCR-слоем
(`synthscan.py`).

Выход в `~/books/synthetic/` (не в git): `pdf/<имя>.pdf`, `gold/<имя>.json` — эталон в
формате `refgold` (блоки в порядке чтения, уровни заголовков, сноски с местом ссылки) плюс
`traps` — внесённые ловушки (класс каталога, страница, что), `assertions/<имя>.txt` —
утверждения о страницах, `manifest.toml`. Оценка — обычный `bench --samples
~/books/synthetic` (оценщики `gold` и `assertions`). Документация —
`docs/reports/2026-12-24-synthetic.md`.
"""

from __future__ import annotations

import json
import random
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from pdf2fb2_lab import synthscan, synthsrc

ROOT = synthsrc.ROOT

FONTS = {
    "liberation": (
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    ),
    "dejavu": (
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    ),
    "p052": (
        "/usr/share/fonts/opentype/urw-base35/P052-Roman.otf",
        "/usr/share/fonts/opentype/urw-base35/P052-Italic.otf",
        "/usr/share/fonts/opentype/urw-base35/P052-Bold.otf",
    ),
    "c059": (
        "/usr/share/fonts/opentype/urw-base35/C059-Roman.otf",
        "/usr/share/fonts/opentype/urw-base35/C059-Italic.otf",
        "/usr/share/fonts/opentype/urw-base35/C059-Bold.otf",
    ),
}

# --- рецепты ------------------------------------------------------------------------------

# приёмы: rubrics — рубрики на полях у каждого абзаца; sidenotes — редкие заметки на полях;
# labels — метки страниц оригинала «[N]» на полях; footnotes — сноски внизу страницы;
# markline — метка сноски отдельной строкой; split — длинная сноска продолжается на
# следующей странице; endnotes — примечания в конце главы «Notes / 1)»; twocol — две
# колонки; table — таблица без линеек; twoline — двухстрочные заголовки; epigraph —
# эпиграф с подписью справа; poem — стихи в прозе; box — врезка в рамке; footer — адрес
# внизу каждой страницы; header — колонтитул сверху; hyphen — переносы; oldstyle —
# старинные цифры в символах частного использования; scan — картинка + чужой слой.
RECIPES: list[dict] = [
    dict(
        name="syn-ru-margins-1",
        lang="ru",
        src="ru-klyuchevsky",
        seed=11,
        font="liberation",
        feat="rubrics sidenotes footnotes header footer hyphen twoline",
    ),
    dict(
        name="syn-ru-margins-2",
        lang="ru",
        src="ru-do-turgenev",
        seed=12,
        font="p052",
        feat="rubrics labels footnotes markline hyphen epigraph",
    ),
    dict(
        name="syn-ru-margins-3",
        lang="ru",
        src="ru-klyuchevsky",
        seed=13,
        font="c059",
        feat="rubrics sidenotes footnotes split header poem table",
    ),
    dict(
        name="syn-ru-oldstyle-1",
        lang="ru",
        src="ru-klyuchevsky",
        seed=21,
        font="liberation",
        feat="oldstyle footnotes twoline table header",
        pua=0xF630,
    ),
    dict(
        name="syn-ru-oldstyle-2",
        lang="ru",
        src="ru-karamzin",
        seed=22,
        font="liberation",
        feat="oldstyle endnotes epigraph poem table footer",
        pua=0xF730,
    ),
    dict(
        name="syn-ru-scan-do-1",
        lang="ru",
        src="ru-do-turgenev",
        seed=31,
        font="c059",
        feat="scan footnotes header hyphen",
        layer="corrupt",
        rate=0.12,
    ),
    dict(
        name="syn-ru-scan-do-2",
        lang="ru",
        src="ru-do-turgenev",
        seed=32,
        font="p052",
        feat="scan rubrics labels hyphen",
        layer="corrupt",
        rate=0.2,
    ),
    dict(
        name="syn-ru-scan-do-nolayer",
        lang="ru",
        src="ru-do-turgenev",
        seed=34,
        font="c059",
        feat="scan footnotes header hyphen",
        layer="none",
    ),
    # хороший дореформенный слой (как у Викитеки): tesseract не знает ѣ и і — сверка слоя не
    # должна принять его за чужой плохой (23c2)
    dict(
        name="syn-ru-scan-do-good",
        lang="ru",
        src="ru-do-turgenev",
        seed=35,
        font="p052",
        feat="scan footnotes header hyphen",
        layer="corrupt",
        rate=0.02,
    ),
    dict(
        name="syn-ru-scan-3",
        lang="ru",
        src="ru-klyuchevsky",
        seed=33,
        font="liberation",
        feat="scan footnotes markline footer",
        layer="tesseract:eng",
    ),
    dict(
        name="syn-ru-twocol",
        lang="ru",
        src="ru-klyuchevsky",
        seed=41,
        font="dejavu",
        feat="twocol endnotes box poem table footer",
    ),
    dict(
        name="syn-ru-mixed",
        lang="ru",
        src="ru-karamzin",
        seed=42,
        font="p052",
        feat="footnotes markline split epigraph poem box twoline labels",
    ),
    dict(
        name="syn-en-margins-1",
        lang="en",
        src="en-gibbon",
        seed=51,
        font="liberation",
        feat="rubrics sidenotes footnotes split header hyphen",
    ),
    dict(
        name="syn-en-labels",
        lang="en",
        src="en-liberty",
        seed=52,
        font="c059",
        feat="labels footnotes markline footer epigraph twoline",
    ),
    dict(
        name="syn-en-twocol",
        lang="en",
        src="en-darwin",
        seed=53,
        font="dejavu",
        feat="twocol endnotes table box footer hyphen",
    ),
    dict(
        name="syn-en-endnotes",
        lang="en",
        src="en-walden",
        seed=54,
        font="p052",
        feat="endnotes epigraph poem box twoline header",
    ),
    dict(
        name="syn-en-oldstyle",
        lang="en",
        src="en-liberty",
        seed=55,
        font="liberation",
        feat="oldstyle footnotes table header rubrics",
        pua=0xF730,
    ),
    dict(
        name="syn-en-scan",
        lang="en",
        src="en-darwin",
        seed=56,
        font="liberation",
        feat="scan footnotes labels header",
        layer="corrupt",
        rate=0.15,
    ),
]

SLICE = {
    "margins": "synth-margins",
    "oldstyle": "synth-oldstyle",
    "scan": "synth-scan",
    "twocol": "synth-twocol",
}


def slice_of(name: str) -> str:
    for k, v in SLICE.items():
        if k in name:
            return v
    return "synth-blocks"


# --- тексты, которые пишем сами (заголовки, таблицы, адреса) ------------------------------

TXT = {
    "ru": dict(
        chapter="Глава",
        chapters=[
            "О предмете и задачах исторического изучения",
            "Начальная летопись и её списки в позднейших сводах",
            "Торговые пути и древние города",
            "Сельская община и её судьбы",
            "Монастырская колонизация северо-востока",
            "О поземельных отношениях в удельное время",
        ],
        subs=["Источники", "Хозяйство", "Управление", "Право и обычай", "Быт", "Итоги"],
        notes="Примечания",
        table="Таблица",
        tables=["Число жителей по переписям", "Сборы с волостей", "Ярмарочные обороты"],
        cols=["Губерния", "{a}", "{b}", "Рост, %"],
        rows=[
            "Московская",
            "Тверская",
            "Ярославская",
            "Владимирская",
            "Калужская",
            "Тульская",
            "Рязанская",
        ],
        boxes=["Для справки", "Из документов эпохи", "Пояснение"],
        footer="Издательство «Северная книга» · sevkniga.example.ru · 2024",
        book=["Очерки по истории", "Записки и материалы", "Сборник статей"],
    ),
    "en": dict(
        chapter="CHAPTER",
        chapters=[
            "Of the Limits to the Authority of Society",
            "The Economy of a Small Household in the Country",
            "Of Roads, Rivers and the Early Towns",
            "On Records Kept by Parish Clerks",
            "Of the Provincial Government",
            "Notes on the Northern Frontier",
        ],
        subs=["Sources", "Husbandry", "Government", "Law and Custom", "Manners", "Results"],
        notes="Notes",
        table="Table",
        tables=["Population at successive censuses", "Returns of the parishes", "Annual fairs"],
        cols=["County", "{a}", "{b}", "Increase, %"],
        rows=["Kent", "Essex", "Surrey", "Sussex", "Norfolk", "Suffolk", "Dorset"],
        boxes=["A Note on Sources", "From the Records", "Explanation"],
        footer="Downloaded from www.openreprints.example.org — free for personal use",
        book=["Essays and Studies", "Papers on History", "Collected Lectures"],
    ),
}
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII"]
POETS = {"ru": ["А. Пушкин", "М. Лермонтов"], "en": ["W. Wordsworth"]}


# --- модель книги -------------------------------------------------------------------------


@dataclass
class Item:
    kind: str  # h, p, poem, epi, table, box, endnotes
    text: str = ""
    level: int = 1
    parts: list[str] = field(default_factory=list)  # h: строки заголовка (своими h)
    notes: dict[int, str] = field(default_factory=dict)  # номер слова → текст сноски
    rubric: str | None = None
    sidenote: str | None = None
    lines: list[str] = field(default_factory=list)  # poem/epi; epi — подпись в author
    author: str = ""
    rows: list[list[str]] = field(default_factory=list)
    caption: str = ""
    paras: list[str] = field(default_factory=list)  # box
    endnotes: list[tuple[int, str]] = field(default_factory=list)
    page: int = 0  # страница PDF первой строки (с единицы)
    last_page: int = 0
    newpage: bool = False


def _sentences(t: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?…])\s+(?=[«\"A-ZА-ЯЁ—])", t) if s.strip()]


def _trim(t: str, max_words: int) -> str:
    """Абзац не длиннее `max_words` слов — по границе предложения."""
    out = []
    for s in _sentences(t):
        if out and len(" ".join(out + [s]).split()) > max_words:
            break
        out.append(s)
    res = " ".join(out)
    if len(res.split()) > max_words * 1.5:
        res = " ".join(res.split()[:max_words]).rstrip(",;:") + "."
    return res


def _rubric(p: str, rng: random.Random) -> str:
    """Рубрика: начало предложения абзаца, 2–5 слов, без знаков на конце."""
    s = rng.choice(_sentences(p)[:2] or [p])
    w = [x for x in re.sub(r"[«»\"()\[\]—–]", " ", s).split() if x]
    n = min(len(w), rng.randint(2, 5))
    while n > 2 and len(w[n - 1].strip(".,;:!?")) <= 3:  # не кончать предлогом
        n -= 1
    r = " ".join(w[:n]).rstrip(".,;:!?")
    return r[:1].upper() + r[1:]


def assemble(rc: dict, root: Path = ROOT) -> tuple[str, list[Item]]:
    rng = random.Random(rc["seed"])
    feat = set(rc["feat"].split())
    lang = rc["lang"]
    T = TXT[lang]
    pool = [p for p in synthsrc.fetch(rc["src"], root) if len(p.split()) >= 30]
    notes_pool = [s for p in pool for s in _sentences(p) if 8 <= len(s.split()) <= 40]
    rng.shuffle(notes_pool)
    poems = [
        st
        for st in synthsrc.fetch("ru-poems" if lang == "ru" else "en-poems", root)
        if all(len(x) <= 44 for x in st)
    ]
    start = rng.randrange(0, max(1, len(pool) - 40))
    k = start
    title = rng.choice(T["book"])
    items: list[Item] = [Item("h", level=1, parts=[title], newpage=False)]
    chapters = rng.sample(T["chapters"], 3)
    n_note = 0
    side_left = 2 if "sidenotes" in feat else 0
    for ci, ch in enumerate(chapters):
        num = f"{T['chapter']} {ROMAN[ci]}"
        if "twoline" in feat or rng.random() < 0.5:
            parts = [num, ch]  # номер и название — две строки, два h одного уровня
        else:
            parts = [f"{num}. {ch}"]
        items.append(Item("h", level=1, parts=parts, newpage=True))
        if "epigraph" in feat and (ci == 0 or rng.random() < 0.5) and poems:
            st = rng.choice(poems)
            items.append(Item("epi", lines=st[: rng.randint(2, 4)], author=rng.choice(POETS[lang])))
        endnotes: list[tuple[int, str]] = []
        n_par = rng.randint(6, 8)
        sub_at = {rng.randint(2, n_par - 2)} if rng.random() < 0.7 else set()
        extras = []
        if "poem" in feat:
            extras.append("poem")
        if "table" in feat and ci < 2:
            extras.append("table")
        if "box" in feat and ci != 1:
            extras.append("box")
        extra_at = {rng.randint(1, n_par - 1): e for e in extras}
        for pi in range(n_par):
            if pi in sub_at:
                items.append(Item("h", level=2, parts=[f"§ {pi}. {rng.choice(T['subs'])}"]))
            text = _trim(pool[k % len(pool)], rng.randint(70, 170))
            k += 1
            words = text.split()
            it = Item("p", text=text)
            if "rubrics" in feat:
                it.rubric = _rubric(text, rng)
            if side_left and rng.random() < 0.25 and pi > 1:
                it.sidenote = _trim(notes_pool.pop(), 18)
                side_left -= 1
            want_note = ("footnotes" in feat or "endnotes" in feat) and rng.random() < 0.45
            if want_note and len(words) > 12:
                wi = rng.randrange(4, len(words) - 3)
                ntext = notes_pool.pop()
                if "split" in feat and rng.random() < 0.7:
                    ntext = " ".join([ntext] + [notes_pool.pop() for _ in range(rng.randint(4, 6))])
                if "endnotes" in feat:
                    endnotes.append((wi, ntext))
                it.notes[wi] = ntext
                n_note += 1
            items.append(it)
            ex = extra_at.get(pi)
            if ex == "poem" and poems:
                st = rng.choice(poems)
                items.append(Item("poem", lines=st))
            elif ex == "table":
                a = rng.choice([1858, 1863, 1870, 1801, 1811])
                b = a + rng.choice([29, 39, 40, 50])
                rows = [[c.format(a=a, b=b) for c in T["cols"]]]
                for name in rng.sample(T["rows"], rng.randint(4, 6)):
                    x = rng.randint(800, 1900) * 1000 + rng.randint(0, 999)
                    y = int(x * rng.uniform(1.05, 1.6))
                    rows.append(
                        [
                            name,
                            f"{x:,}".replace(",", " "),
                            f"{y:,}".replace(",", " "),
                            f"{(y - x) * 100 / x:.1f}".replace(".", "," if lang == "ru" else "."),
                        ]
                    )
                n_tab = sum(1 for x in items if x.kind == "table") + 1
                items.append(
                    Item(
                        "table",
                        rows=rows,
                        caption=f"{T['table']} {n_tab}. {rng.choice(T['tables'])}",
                    )
                )
            elif ex == "box":
                paras = [
                    _trim(pool[(k + 50 + j) % len(pool)], 45) for j in range(rng.randint(1, 2))
                ]
                items.append(Item("box", text=rng.choice(T["boxes"]), paras=paras))
        if "endnotes" in feat and any(x.notes for x in items if x.kind == "p"):
            items.append(Item("endnotes"))
    return title, items


# --- наборщик -----------------------------------------------------------------------------


@dataclass
class Layout:
    width: float = 432
    height: float = 648
    top: float = 54
    bottom: float = 60
    inner: float = 50
    outer: float = 50
    cols: int = 1
    gap: float = 18
    size: float = 10.5
    lead: float = 1.25
    indent: float = 14
    hyphen: bool = False
    margin_w: float = 0  # ширина поля для помет (с внешней стороны)
    labels: str | None = None  # "outer" / "inner" — метки страниц оригинала
    header: bool = False
    footer: str | None = None
    fn_markline: bool = False
    fn_split: bool = False
    pua: int | None = None
    lang: str = "ru"


@dataclass
class Run:
    text: str
    font: str  # r, i, b
    size: float
    dy: float = 0.0


class Box:
    def __init__(self, runs: list[Run], width: float, word: str = "", idx: int = -1):
        self.runs = runs
        self.width = width
        self.word = word
        self.idx = idx  # номер слова в абзаце (обе части переноса — с тем же номером)


@dataclass
class Line:
    boxes: list[Box]
    natural: float
    last: bool
    notes: list[int] = field(default_factory=list)  # номера сносок на строке
    indent: float = 0.0
    hyph: str = ""  # слово, разорванное переносом в конце строки


_VOW = set("аеёиоуыэюяѣіaeiouy")


def _hyph_points(w: str) -> list[int]:
    """Места переноса: после гласной, перед согласной + гласной; по 2 буквы с краёв."""
    core = w.rstrip(".,;:!?»)\"'")
    pts = []
    for i in range(2, len(core) - 2):
        a, b = core[i - 1].lower(), core[i].lower()
        if not (core[i - 1].isalpha() and core[i].isalpha()):
            continue
        if a in _VOW and b not in _VOW and i + 1 < len(core) and core[i + 1].lower() in _VOW:
            pts.append(i)
        elif (
            a not in _VOW
            and b not in _VOW
            and a != b
            and i - 2 >= 0
            and core[i - 2].lower() in _VOW
        ):
            if core[i + 1 : i + 2].lower() in _VOW and b not in "ьъй" and a not in "й":
                pts.append(i)
    return pts


class Setter:
    def __init__(self, L: Layout, fonts: dict[str, pymupdf.Font]):
        self.L = L
        self.fonts = fonts
        self.pages: list[dict] = []
        self.carry: list[tuple] = []  # строки сноски на следующую страницу
        self.note_no = 0
        self.body_lines = 0
        self.label_next = 0
        self.label_every = 0
        self.label_no = 0
        self.traps: list[dict] = []
        self.hyphenated: list[tuple[int, str]] = []
        self.running = ""
        self.new_page()

    # геометрия
    @property
    def colw(self) -> float:
        L = self.L
        tw = L.width - L.inner - L.outer - L.margin_w
        return (tw - (L.cols - 1) * L.gap) / L.cols

    def x0(self, col: int | None = None) -> float:
        L = self.L
        recto = self.page["no"] % 2 == 1
        left = L.inner if recto else L.outer + L.margin_w
        c = self.col if col is None else col
        return left + c * (self.colw + L.gap)

    def text_right(self) -> float:
        return self.x0(self.L.cols - 1) + self.colw

    def lh(self, size: float | None = None) -> float:
        return (size or self.L.size) * self.L.lead

    def measure(self, text: str, font: str, size: float) -> float:
        if self.L.pua is not None:
            text = synthscan.to_pua(text, self.L.pua)
        return self.fonts[font].text_length(text, fontsize=size)

    def new_page(self) -> None:
        if self.pages:
            self.finish_page()
        no = len(self.pages) + 1
        self.page = {
            "no": no,
            "ops": [],
            "fn": list(self.carry),
            "margin_y": 0.0,
            "col_top": self.L.top,
            "running": self.running,
        }
        self.carry = []
        self.pages.append(self.page)
        self.col = 0
        self.y = self.L.top

    def fn_height(self, extra: float = 0.0, fn: list | None = None) -> float:
        fn = self.page["fn"] if fn is None else fn
        h = sum(x[1] for x in fn) + extra
        return h + 10 if h else 0.0

    def bottom(self) -> float:
        return self.L.height - self.L.bottom - self.fn_height()

    def next_col(self) -> None:
        if self.col + 1 < self.L.cols:
            self.col += 1
            self.y = self.page["col_top"]
        else:
            self.new_page()

    def text(
        self,
        x: float,
        y: float,
        s: str,
        font: str = "r",
        size: float | None = None,
        body: bool = True,
    ) -> None:
        self.page["ops"].append(("t", x, y, s, font, size or self.L.size, body))

    # разбиение на строки
    def words_to_boxes(
        self, words: list[str], font: str, size: float, marks: dict[int, int] | None = None
    ) -> list[Box]:
        out = []
        for i, w in enumerate(words):
            runs = [Run(w, font, size)]
            width = self.measure(w, font, size)
            if marks and i in marks:
                m = str(marks[i])
                runs.append(Run(m, font, size * 0.62, -size * 0.38))
                width += self.measure(m, font, size * 0.62)
            out.append(Box(runs, width, w, i))
        return out

    def break_lines(
        self, boxes: list[Box], width: float, indent: float = 0.0, hyphen: bool | None = None
    ) -> list[Line]:
        hyphen = self.L.hyphen if hyphen is None else hyphen
        lines: list[Line] = []
        cur: list[Box] = []
        curw = 0.0
        avail = width - indent
        i = 0
        boxes = list(boxes)
        while i < len(boxes):
            b = boxes[i]
            sp = self.measure(" ", b.runs[0].font, b.runs[0].size) if cur else 0.0
            if curw + sp + b.width <= avail or not cur:
                cur.append(b)
                curw += sp + b.width
                i += 1
                continue
            hy = ""
            if hyphen and len(b.runs) == 1 and avail - curw - sp > 25:
                r = b.runs[0]
                for p in reversed(_hyph_points(r.text)):
                    head = r.text[:p] + "-"
                    hw = self.measure(head, r.font, r.size)
                    if curw + sp + hw <= avail:
                        tail = r.text[p:]
                        cur.append(Box([Run(head, r.font, r.size)], hw, "", b.idx))
                        curw += sp + hw
                        boxes[i] = Box(
                            [Run(tail, r.font, r.size)],
                            self.measure(tail, r.font, r.size),
                            tail,
                            b.idx,
                        )
                        hy = r.text
                        break
            lines.append(Line(cur, curw, False, indent=indent if not lines else 0.0, hyph=hy))
            cur, curw, avail = [], 0.0, width
        if cur:
            lines.append(Line(cur, curw, True, indent=indent if not lines else 0.0))
        return lines

    def draw_line(self, ln: Line, x: float, y: float, width: float, align: str) -> None:
        n = len(ln.boxes)
        free = width - ln.indent - ln.natural
        sp_extra = 0.0
        if align == "justify" and not ln.last and n > 1:
            sp_extra = free / (n - 1)
            # пробел шире трёх обычных — так не верстают: строка остаётся неполной
            # (как недобитая строка TeX), иначе PyMuPDF режет её на куски
            r0 = ln.boxes[0].runs[0]
            if sp_extra > 2 * self.measure(" ", r0.font, r0.size):
                sp_extra = 0.0
        if align == "center":
            x += free / 2
        elif align == "right":
            x += free
        x += ln.indent
        for b in ln.boxes:
            bx = x
            for r in b.runs:
                self.text(bx, y + r.dy, r.text, r.font, r.size)
                bx += self.measure(r.text, r.font, r.size)
            x += b.width + self.measure(" ", b.runs[0].font, b.runs[0].size) + sp_extra

    # сноски
    def note_lines(self, no: int, text: str) -> list[tuple]:
        """Строки сноски: (вид, высота, данные). Метка — отдельной строкой или в начале."""
        L = self.L
        size = L.size * 0.82
        h = self.lh(size) * 0.95
        width = self.colw
        out: list[tuple] = []
        words = text.split()
        if L.fn_markline:
            out.append(("mark", h, str(no)))
            boxes = self.words_to_boxes(words, "r", size)
            lines = self.break_lines(boxes, width, indent=10, hyphen=False)
        else:
            boxes = self.words_to_boxes([f"{no}"] + words, "r", size)
            lines = self.break_lines(boxes, width, indent=10, hyphen=False)
        for ln in lines:
            out.append(("line", h, ln))
        return out

    def place(self, h: float, notes: list[tuple] | None = None, keep: float = 0.0) -> float:
        """Место под строку высотой h (и её сноски); возвращает базовую линию."""
        notes = notes or []
        for _ in range(3):
            add = sum(x[1] for x in notes)
            fnh = self.fn_height(add) if (add or self.page["fn"]) else 0.0
            limit = self.L.height - self.L.bottom - fnh
            if self.y + h + keep <= limit:
                self.page["fn"] += notes
                break
            if notes and self.L.fn_split:
                # сноска не помещается целиком: часть — здесь, остальное — на следующей
                room = self.L.height - self.L.bottom - self.fn_height() - self.y - h - 10
                fit, used = 0, 0.0
                for x in notes:
                    if used + x[1] > room:
                        break
                    used += x[1]
                    fit += 1
                if fit >= 2 and self.y + h <= self.bottom():
                    self.page["fn"] += notes[:fit]
                    rest = notes[fit:]
                    if rest:
                        cont = " ".join(
                            " ".join(b.word for b in x[2].boxes if b.word)
                            for x in rest
                            if x[0] == "line"
                        )
                        self.traps.append(
                            {
                                "class": "N3",
                                "page": self.page["no"] + 1,
                                "what": "продолжение сноски без метки",
                                "text": cont,
                            }
                        )
                    self.carry += rest
                    break
            self.next_col()
        else:
            self.page["fn"] += notes  # не поместилось и на чистой странице — как есть
        y = self.y + h * 0.8
        self.y += h
        return y

    # элементы
    def heading(self, it: Item, rng: random.Random) -> None:
        L = self.L
        if it.newpage and (self.y > L.top + 1 or self.col > 0 or self.page["fn"]):
            self.new_page()
        lvl1 = it.level == 1
        size = L.size * (1.35 if lvl1 else 1.08)
        full = lvl1 and L.cols > 1
        width = (self.text_right() - self.x0(0)) if full else self.colw
        x = self.x0(0) if full else self.x0()
        need = self.lh(size) * (len(it.parts) + 1) + self.lh() * 3
        if self.y + need > self.bottom():
            self.next_col()
            x = self.x0(0) if full else self.x0()
        self.y += 24 if lvl1 and it.newpage else (10 if self.y > L.top + 1 else 0)
        it.page = self.page["no"]
        for j, part in enumerate(it.parts):
            font = "b" if (j == len(it.parts) - 1 or len(it.parts) == 1) else "r"
            sz = size if font == "b" else size * 0.85
            words = part.upper().split() if lvl1 and j == 0 and len(it.parts) > 1 else part.split()
            boxes = self.words_to_boxes(words, font, sz)
            for ln in self.break_lines(boxes, width * 0.8, hyphen=False):
                y = self.place(self.lh(sz))
                self.draw_line(ln, x + width * 0.1, y, width * 0.8, "center")
        self.y += 14 if lvl1 else 6
        if full:
            self.page["col_top"] = self.y
        if lvl1 and len(it.parts) and it.newpage:
            self.running = it.parts[-1]
            self.page["running"] = self.running

    def paragraph(self, it: Item, start_mark: int) -> None:
        L = self.L
        words = it.text.split()
        marks = {}
        no = start_mark
        for wi in sorted(it.notes):
            no += 1
            marks[wi] = no
        boxes = self.words_to_boxes(words, "r", L.size, marks)
        # номер слова → номер строки: по боксам (перенос делит слово на два бокса)
        lines = self.break_lines(boxes, self.colw, L.indent)
        word_line = {}
        for li, ln in enumerate(lines):
            for b in ln.boxes:
                word_line[b.idx] = li
            if ln.hyph:
                self.hyphenated.append((self.page["no"], ln.hyph))
        for w, n in marks.items():
            lines[word_line.get(w, len(lines) - 1)].notes.append(n)
        it.page = 0
        for li, ln in enumerate(lines):
            notes = []
            for n in ln.notes:
                notes += self.note_lines(n, self._note_text[n]) if self._foot else []
            keep = self.lh() if li == 0 and len(lines) > 1 else 0.0
            y = self.place(self.lh(), notes, keep)
            if li == 0:
                it.page = self.page["no"]
                self._margin(it, y)
            self.draw_line(ln, self.x0(), y, self.colw, "justify")
            self.body_lines += 1
            if self.label_every and self.body_lines >= self.label_next and 0 < li < len(lines) - 1:
                self._label(y, it)
        it.last_page = self.page["no"]

    def _label(self, y: float, it: Item) -> None:
        L = self.L
        self.label_no += 1
        self.label_next = self.body_lines + self.label_every
        lab = f"[{self.label_no}]"
        recto = self.page["no"] % 2 == 1
        size = L.size * 0.8
        w = self.measure(lab, "r", size)
        outer = L.labels == "outer"
        if outer == recto:  # правое поле
            x = self.text_right() + 6
        else:
            x = self.x0(0) - 6 - w
        self.text(x, y, lab, "r", size)
        self.traps.append(
            {
                "class": "T5",
                "page": self.page["no"],
                "what": f"метка страницы {lab}",
                "label": lab,
                "para": it.text,
            }
        )

    def _margin(self, it: Item, y: float) -> None:
        """Рубрика и заметка на полях — у первой строки абзаца, на внешнем поле."""
        L = self.L
        if not (it.rubric or it.sidenote) or not L.margin_w:
            return
        recto = self.page["no"] % 2 == 1
        top = max(y - L.size * 0.8, self.page["margin_y"])
        size = L.size * 0.78
        for kind, txt, font in (("rubric", it.rubric, "i"), ("side", it.sidenote, "r")):
            if not txt:
                continue
            width = L.margin_w - 14
            x = self.text_right() + 10 if recto else self.x0(0) - 10 - width
            lines = self.break_lines(
                self.words_to_boxes(txt.split(), font, size), width, hyphen=False
            )
            yy = top
            for ln in lines:
                yy += self.lh(size) * 0.95
                ln.last = True
                self.draw_line(ln, x, yy, width, "left" if recto else "right")
            top = yy + 14
            self.page["margin_y"] = top
            self.traps.append(
                {
                    "class": "B4",
                    "page": self.page["no"],
                    "what": "рубрика на полях" if kind == "rubric" else "заметка на полях",
                    "kind": kind,
                    "text": txt,
                    "para": it.text,
                    "side": "right" if recto else "left",
                }
            )

    def poem(self, it: Item) -> None:
        L = self.L
        self.y += 6
        it.page = 0
        x = self.x0() + self.colw * 0.16
        for j, line in enumerate(it.lines):
            y = self.place(self.lh(), keep=self.lh() if j == 0 else 0.0)
            if j == 0:
                it.page = self.page["no"]
            self.text(x, y, line, "r", L.size * 0.95)
        it.last_page = self.page["no"]
        self.y += 6

    def epigraph(self, it: Item) -> None:
        L = self.L
        size = L.size * 0.88
        width = self.colw * 0.56
        x = self.x0() + self.colw - width
        it.page = self.page["no"]
        for line in it.lines:
            for ln in self.break_lines(
                self.words_to_boxes(line.split(), "i", size), width, hyphen=False
            ):
                ln.last = True
                y = self.place(self.lh(size))
                self.draw_line(ln, x, y, width, "left")
        y = self.place(self.lh(size) * 1.1)
        w = self.measure(it.author, "r", size)
        self.text(x + width - w, y, it.author, "r", size)
        self.y += 10

    def table(self, it: Item) -> None:
        L = self.L
        size = L.size * 0.88
        ncol = len(it.rows[0])
        for _ in range(4):
            widths = [
                max(
                    self.measure(r[c], "b" if ri == 0 else "r", size)
                    for ri, r in enumerate(it.rows)
                )
                for c in range(ncol)
            ]
            total = sum(widths) + 16 * (ncol - 1)
            if total <= self.colw:
                break
            size *= 0.9
        need = self.lh(size) * (len(it.rows) + 2) + 12
        if self.y + need > self.bottom():
            self.next_col()
        self.y += 8
        cap = self.words_to_boxes(it.caption.split(), "i", size)
        for ln in self.break_lines(cap, self.colw, hyphen=False):
            ln.last = True
            y = self.place(self.lh(size))
            self.draw_line(ln, self.x0(), y, self.colw, "center")
        it.page = self.page["no"]
        x0 = self.x0() + (self.colw - total) / 2
        for ri, row in enumerate(it.rows):
            y = self.place(self.lh(size) * (1.15 if ri == 0 else 1.0))
            x = x0
            for c, cell in enumerate(row):
                font = "b" if ri == 0 else "r"
                w = self.measure(cell, font, size)
                cx = x if c == 0 else x + widths[c] - w
                self.text(cx, y, cell, font, size)
                x += widths[c] + 16
        self.y += 10

    def box(self, it: Item) -> None:
        L = self.L
        size = L.size * 0.9
        pad = 8
        width = self.colw - 2 * pad
        title = self.break_lines(
            self.words_to_boxes(it.text.split(), "b", size), width, hyphen=False
        )
        paras = [
            self.break_lines(self.words_to_boxes(p.split(), "r", size), width, 10, hyphen=False)
            for p in it.paras
        ]
        n = len(title) + sum(len(p) for p in paras)
        h = n * self.lh(size) + 2 * pad + 4
        if self.y + h + 12 > self.bottom():
            self.next_col()
        self.y += 8
        top = self.y
        it.page = self.page["no"]
        self.y += pad
        x = self.x0() + pad
        for ln in title:
            ln.last = True
            y = self.place(self.lh(size))
            self.draw_line(ln, x, y, width, "center")
        for p in paras:
            for ln in p:
                y = self.place(self.lh(size))
                self.draw_line(ln, x, y, width, "justify")
        self.y += pad
        self.page["ops"].append(("rect", self.x0(), top, self.x0() + self.colw, self.y))
        self.y += 10

    def endnotes(self, items: list[tuple[int, str]], heading: str) -> None:
        L = self.L
        size = L.size * 0.9
        self.y += 12
        if self.y + self.lh() * 4 > self.bottom():
            self.next_col()
        hb = self.words_to_boxes(heading.split(), "b", L.size)
        y = self.place(self.lh() * 1.3)
        self.draw_line(Line(hb, sum(b.width for b in hb), True), self.x0(), y, self.colw, "center")
        pages = []
        for no, text in items:
            boxes = self.words_to_boxes([f"{no})"] + text.split(), "r", size)
            for ln in self.break_lines(boxes, self.colw, 0, hyphen=False):
                y = self.place(self.lh(size))
                pages.append(self.page["no"])
                self.draw_line(ln, self.x0(), y, self.colw, "justify")
        self.y += 6
        self._endnote_pages = pages

    # страницы
    def finish_page(self) -> None:
        L, pg = self.L, self.page
        recto = pg["no"] % 2 == 1
        size = L.size * 0.8
        left, right = self.x0_for(pg, 0), self.x0_for(pg, L.cols - 1) + self.colw
        if L.header and pg["no"] > 1:
            run = pg["running"] or ""
            w = self.measure(run, "i", size)
            pg["ops"].append(("t", (left + right - w) / 2, L.top - 20, run, "i", size, True))
            num = str(pg["no"])
            nw = self.measure(num, "r", size)
            pg["ops"].append(("t", right - nw if recto else left, L.top - 20, num, "r", size, True))
            pg["ops"].append(("line", left, L.top - 15, right, L.top - 15))
        elif pg["no"] > 1:
            num = str(pg["no"])
            nw = self.measure(num, "r", size)
            yb = L.height - L.bottom + 22
            pg["ops"].append(("t", (left + right - nw) / 2, yb, num, "r", size, True))
        if L.footer:
            fw = self.measure(L.footer, "r", size * 0.9)
            pg["ops"].append(
                ("t", (left + right - fw) / 2, L.height - 22, L.footer, "r", size * 0.9, False)
            )
        if pg["fn"]:
            h = sum(x[1] for x in pg["fn"])
            y = L.height - L.bottom - h
            pg["ops"].append(("line", left, y - 5, left + self.colw * 0.3, y - 5))
            for kind, hh, data in pg["fn"]:
                y += hh
                if kind == "mark":
                    pg["ops"].append(("t", left, y - hh * 0.2, data, "r", L.size * 0.82, True))
                else:
                    self._draw_at(pg, data, left, y - hh * 0.2, self.colw)

    def x0_for(self, pg: dict, col: int) -> float:
        saved = self.page
        self.page = pg
        try:
            return self.x0(col)
        finally:
            self.page = saved

    def _draw_at(self, pg: dict, ln: Line, x: float, y: float, width: float) -> None:
        saved = self.page
        self.page = pg
        try:
            self.draw_line(ln, x, y, width, "justify")
        finally:
            self.page = saved

    def render(self, out: Path, font_files: dict[str, str]) -> None:
        self.finish_page()
        doc = pymupdf.open()
        L = self.L
        for pg in self.pages:
            page = doc.new_page(width=L.width, height=L.height)
            tw = pymupdf.TextWriter(page.rect)
            for op in pg["ops"]:
                if op[0] == "t":
                    _, x, y, s, font, size, body = op
                    if L.pua is not None:
                        s = synthscan.to_pua(s, L.pua)
                    tw.append((x, y), s, font=self.fonts[font], fontsize=size)
                elif op[0] == "rect":
                    page.draw_rect(
                        pymupdf.Rect(op[1], op[2], op[3], op[4]), color=(0, 0, 0), width=0.6
                    )
                elif op[0] == "line":
                    page.draw_line((op[1], op[2]), (op[3], op[4]), color=(0, 0, 0), width=0.4)
            tw.write_text(page)
        out.parent.mkdir(parents=True, exist_ok=True)
        synthscan.save_fixed(doc, out)


# --- сборка документа ---------------------------------------------------------------------


def layout_for(rc: dict) -> Layout:
    rng = random.Random(rc["seed"] * 7 + 1)
    feat = set(rc["feat"].split())
    L = Layout(lang=rc["lang"])
    if "twocol" in feat:
        L.width, L.height = 595, 842
        L.cols, L.inner, L.outer, L.top, L.bottom = 2, 54, 54, 64, 64
        L.size = 9.5
    else:
        L.size = rng.choice([10, 10.5, 11])
    margins = "rubrics" in feat or "sidenotes" in feat
    if margins:
        L.margin_w = 96
        L.outer = 24
        L.width = 470
    L.hyphen = "hyphen" in feat
    if "labels" in feat:
        L.labels = "inner" if margins else "outer"
        if L.labels == "inner":
            L.inner = 58
    L.header = "header" in feat
    L.footer = TXT[rc["lang"]]["footer"] if "footer" in feat else None
    L.fn_markline = "markline" in feat
    L.fn_split = "split" in feat
    L.pua = rc.get("pua") if "oldstyle" in feat else None
    return L


def build(rc: dict, root: Path = ROOT, log=print) -> dict:
    """Рецепт → PDF, эталон, утверждения в `root`. Возвращает сводку."""
    feat = set(rc["feat"].split())
    rng = random.Random(rc["seed"] * 31 + 5)
    title, items = assemble(rc, root)
    L = layout_for(rc)
    files = dict(zip("rib", FONTS[rc["font"]], strict=True))
    if L.pua is not None:
        files = {
            k: str(
                synthscan.oldstyle_font(
                    Path(FONTS["liberation"][j]),
                    root / "_fonts" / f"oldstyle-{k}-{L.pua:X}.ttf",
                    L.pua,
                )
            )
            for j, k in enumerate("rib")
        }
    fonts = {k: pymupdf.Font(fontfile=v) for k, v in files.items()}
    S = Setter(L, fonts)
    S._foot = "footnotes" in feat
    S._note_text = {}
    if L.labels:
        S.label_every = rng.randint(26, 34)
        S.label_next = S.label_every
        S.label_no = rng.randint(3, 40)
    mark = 0
    chapter_notes: list[tuple[int, str, Item, int]] = []
    note_no_of: dict[tuple[int, int], int] = {}
    for idx, it in enumerate(items):
        if it.kind == "h":
            S.heading(it, rng)
        elif it.kind == "p":
            for wi in sorted(it.notes):
                mark += 1
                S._note_text[mark] = it.notes[wi]
                note_no_of[(idx, wi)] = mark
                chapter_notes.append((mark, it.notes[wi], it, wi))
            S.paragraph(it, mark - len(it.notes))
        elif it.kind == "poem":
            S.poem(it)
        elif it.kind == "epi":
            S.epigraph(it)
        elif it.kind == "table":
            S.table(it)
        elif it.kind == "box":
            S.box(it)
        elif it.kind == "endnotes":
            S.endnotes([(n, t) for n, t, _, _ in chapter_notes], TXT[rc["lang"]]["notes"])
            it.page = S.page["no"]
            chapter_notes = []
        if it.kind == "h" and it.level == 1 and "endnotes" in feat:
            mark = 0  # примечания нумеруются заново в каждой главе
    name = rc["name"]
    pdf = root / "pdf" / f"{name}.pdf"
    info: dict = {}
    if "scan" in feat:
        with tempfile.TemporaryDirectory() as d:
            clean = Path(d) / "clean.pdf"
            S.render(clean, files)
            info = synthscan.scanify(
                clean,
                pdf,
                rc["seed"],
                rc.get("layer", "corrupt"),
                rc.get("rate", 0.12),
                dpi=rc.get("dpi", 150),
                font=Path(FONTS["dejavu"][0]),
            )
    else:
        S.render(pdf, files)
    gold = gold_of(items, S, rc)
    gold["scan"] = info or None
    gold_path = root / "gold" / f"{name}.json"
    gold_path.parent.mkdir(parents=True, exist_ok=True)
    gold_path.write_text(json.dumps(gold, ensure_ascii=False, indent=0), encoding="utf-8")
    lines = assertions_of(items, S, rc, gold)
    ap = root / "assertions" / f"{name}.txt"
    ap.parent.mkdir(parents=True, exist_ok=True)
    ap.write_text("\n".join(lines) + "\n", encoding="utf-8")
    n_pages = len(S.pages)
    log(
        f"{name}: {n_pages} стр., блоков {len(gold['blocks'])}, сносок {len(gold['notes'])}, "
        f"ловушек {len(gold['traps'])}, утверждений {sum(1 for x in lines if x[:1] != '#')}"
    )
    return {"name": name, "pages": n_pages, "slice": gold["slice"], "traps": len(gold["traps"])}


def _offset_after(words: list[str], wi: int) -> int:
    return len(" ".join(words[: wi + 1]))


def gold_of(items: list[Item], S: Setter, rc: dict) -> dict:
    feat = set(rc["feat"].split())
    blocks: list[dict] = []
    notes: list[dict] = []
    traps: list[dict] = list(S.traps)
    pending: list[tuple[int, int, str]] = []  # (блок, смещение, текст) концевых примечаний
    for it in items:
        if it.kind == "h":
            for part in it.parts:
                blocks.append({"k": "h", "level": it.level, "text": part, "page": it.page})
                if it.level == 1 and not it.newpage:
                    # название книги на титуле: заголовком быть может, но не обязано
                    blocks[-1]["opt"] = True
            if len(it.parts) > 1:
                traps.append(
                    {
                        "class": "S5",
                        "page": it.page,
                        "what": "двухстрочный заголовок",
                        "parts": it.parts,
                    }
                )
        elif it.kind == "p":
            if it.rubric and "rubrics" in feat:
                blocks.append({"k": "p", "role": "rubric", "text": it.rubric, "page": it.page})
            words = it.text.split()
            blocks.append({"k": "p", "text": it.text, "page": it.page})
            bi = len(blocks) - 1
            for wi, nt in sorted(it.notes.items()):
                rec = {"text": nt, "block": bi, "offset": _offset_after(words, wi)}
                if "endnotes" in feat:
                    pending.append((bi, rec["offset"], nt))
                else:
                    notes.append(rec)
                    traps.append(
                        {
                            "class": "N1",
                            "page": it.page,
                            "what": "сноска",
                            "text": nt,
                            "ref": words[wi],
                        }
                    )
            if it.sidenote:
                notes.append(
                    {"text": it.sidenote, "block": bi, "offset": len(it.text), "margin": True}
                )
        elif it.kind == "poem":
            for ln in it.lines:
                blocks.append({"k": "v", "text": ln, "page": it.page})
            traps.append(
                {"class": "B2", "page": it.page, "what": "стихи в прозе", "lines": it.lines}
            )
        elif it.kind == "epi":
            for ln in it.lines:
                blocks.append({"k": "q", "role": "epigraph", "text": ln, "page": it.page})
            blocks.append({"k": "q", "role": "epigraph-author", "text": it.author, "page": it.page})
            traps.append(
                {
                    "class": "B2",
                    "page": it.page,
                    "what": "эпиграф с подписью справа",
                    "lines": it.lines,
                    "author": it.author,
                }
            )
        elif it.kind == "table":
            blocks.append({"k": "cap", "text": it.caption, "page": it.page})
            for row in it.rows:
                for cell in row:
                    blocks.append({"k": "td", "text": cell, "page": it.page})
            traps.append(
                {"class": "F2", "page": it.page, "what": "таблица без линеек", "rows": it.rows}
            )
        elif it.kind == "box":
            blocks.append({"k": "p", "role": "box-title", "text": it.text, "page": it.page})
            for p in it.paras:
                blocks.append({"k": "p", "role": "box", "text": p, "page": it.page})
            traps.append(
                {"class": "B2", "page": it.page, "what": "врезка в рамке", "paras": it.paras}
            )
        elif it.kind == "endnotes":
            blocks.append(
                {
                    "k": "h",
                    "level": 2,
                    "text": TXT[rc["lang"]]["notes"],
                    "opt": True,
                    "page": it.page,
                }
            )
            for bi, off, nt in pending:
                notes.append({"text": nt, "block": bi, "offset": off, "endnote": True})
                traps.append(
                    {
                        "class": "N2",
                        "page": it.page,
                        "what": "концевое примечание",
                        "text": nt,
                        "ref": blocks[bi]["text"][:off].split()[-1],
                    }
                )
            pending = []
    if S.L.footer:
        traps.append(
            {"class": "T5", "page": "*", "what": "адрес внизу страницы", "text": S.L.footer}
        )
    if S.L.pua is not None:
        traps.append({"class": "T3", "page": "*", "what": f"старинные цифры U+{S.L.pua:X}…"})
    for page, w in S.hyphenated:
        traps.append({"class": "P4", "page": page, "what": "перенос", "word": w})
    if "scan" in feat:
        traps.append({"class": "D1", "page": "*", "what": f"чужой слой: {rc.get('layer')}"})
    return {
        "version": 1,
        "name": rc["name"],
        "slice": slice_of(rc["name"]),
        "synthetic": {k: v for k, v in rc.items() if k != "name"},
        "blocks": blocks,
        "notes": notes,
        "math": [],
        "dropped_lines": [],
        "traps": traps,
    }


def _q(s: str, n: int = 6, tail: bool = False) -> str:
    """Фраза для утверждения: n слов без кавычек, цифр и знаков по краям."""
    w = [x for x in re.sub(r"[\"«»„“”()\[\]]", " ", s).split() if re.search(r"\w", x)]
    w = w[-n:] if tail else w[:n]
    return " ".join(w).strip(".,;:!?—–-")


def assertions_of(items: list[Item], S: Setter, rc: dict, gold: dict) -> list[str]:
    feat = set(rc["feat"].split())
    out = [
        f"# Синтетика ({rc['name']}, сид {rc['seed']}): утверждения по построению, "
        f"приёмы: {rc['feat']}"
    ]
    rng = random.Random(rc["seed"] * 13 + 3)
    seen: set[str] = set()

    def add(line: str) -> None:
        if '""' in line or '="" ' in line:  # фраза без слов — не утверждение
            return
        if line not in seen:
            seen.add(line)
            out.append(line)

    for t in gold["traps"]:
        c, p = t["class"], t["page"]
        if c == "B4" and t.get("kind") == "rubric":
            if rng.random() < 0.5:
                add(f'{p} in subtitle "{_q(t["text"])}" B4  # рубрика на полях — подзаголовок')
            add(
                f'{p} para "{_q(t["para"], 5)}" "{_q(t["para"], 5, tail=True)}" B4'
                "  # рубрика не разрезала абзац"
            )
        elif c == "B4":
            add(f'{p} footnote "{_q(t["text"], 8)}" B4  # редкая заметка на полях — сноской')
            add(f'{p} para "{_q(t["para"], 5)}" "{_q(t["para"], 5, tail=True)}" B4')
        elif c == "T5" and "label" in t:
            add(f'{p} absent "{t["label"]}" raw T5  # метка страницы оригинала')
            add(
                f'{p} para "{_q(t["para"], 5)}" "{_q(t["para"], 5, tail=True)}" P1'
                "  # абзац не оборван на метке"
            )
        elif c == "T5":
            add(f'* absent "{_q(t["text"], 4, tail=True)}" T5  # адрес внизу страницы')
        elif c == "N1":
            add(f'{p} footnote "{_q(t["text"], 7)}" ref="{_q(t["ref"], 1)}" N1')
        elif c == "N2":
            add(f'{p} footnote "{_q(t["text"], 7)}" ref="{_q(t["ref"], 1)}" N2')
        elif c == "N3":
            add(f'{p} footnote "{_q(t["text"], 7)}" N3  # продолжение сноски без метки')
            add(
                f'{p} absent "{_q(t["text"], 7)}" max=0 N3'
                if False
                else f'{p} notin cite "{_q(t["text"], 7)}" N3'
            )
        elif c == "S5":
            add(f'{p} heading "{_q(t["parts"][0])}" level=1 page={p} S5')
            add(f'{p} in title "{_q(t["parts"][-1])}" S5  # вторая строка — в заголовке')
        elif c == "B2" and "author" in t:
            add(f'{p} in epigraph "{_q(t["lines"][0])}" B2')
            add(f'{p} in text-author "{_q(t["author"])}" B2')
        elif c == "B2" and "lines" in t:
            add(f'{p} in poem "{_q(t["lines"][0])}" B2')
            add(f'{p} apart "{_q(t["lines"][0])}" "{_q(t["lines"][1])}" B2  # строка — своя строка')
        elif c == "B2":
            add(f'{p} in cite "{_q(t["paras"][0], 6)}" B2  # врезка')
        elif c == "F2":
            add(f'{p} in table "{_q(t["rows"][1][0])}" F2')
        elif c == "T3":
            add("* nochars U+E000-U+F8FF T3  # старинные цифры — не символы частного использования")
        elif c == "P4" and rng.random() < 0.3:
            w = _q(t["word"], 1)
            if len(w) > 5:
                add(f'{p} present "{w}" P4  # слово было перенесено')
    if "table" in feat:
        n = sum(1 for x in items if x.kind == "table")
        add(f"* count tables min={n} F2")
    if S.L.pua is not None:
        # год из таблицы — цифрами
        tab = next((x for x in items if x.kind == "table"), None)
        if tab:
            add(f'{tab.page} in table "{tab.rows[1][1]}" T3  # число цифрами, а не квадратиками')
    if "scan" in feat:
        paras = [x for x in items if x.kind == "p"]
        for it in rng.sample(paras, min(6, len(paras))):
            s = rng.choice(_sentences(it.text))
            ph = _q(s, 6)
            if len(ph.split()) >= 4:
                add(f'{it.page} present "{ph}" D1  # текст скана, а не ошибки слоя')
        add("* short max=0.3 P2")
    return out


def build_all(root: Path = ROOT, names: list[str] | None = None, log=print) -> list[dict]:
    res = []
    for rc in RECIPES:
        if names and rc["name"] not in names:
            continue
        res.append(build(rc, root, log))
    man = ["# Синтетический набор (pdf2fb2_lab.synth): рецепты; пересобрать — pdf2fb2-lab synth"]
    for rc in RECIPES:
        man.append("\n[[book]]")
        for k, v in rc.items():
            man.append(f"{k} = {json.dumps(v, ensure_ascii=False)}")
        man.append(f'slice = "{slice_of(rc["name"])}"')
    (root / "manifest.toml").write_text("\n".join(man) + "\n", encoding="utf-8")
    return res


# --- разбор прогона bench -----------------------------------------------------------------

# какой проверкой отчёта отвечает за класс — из каталога (`caught[].check`); для классов, у
# которых там пусто, — по смыслу (как в docs/reports/2026-12-24-reference-set.md: «зелёный» —
# все отвечающие проверки ✅)
EXTRA_CHECKS = {
    "P1": ["форма абзацев", "обрывки"],
    "P4": ["форма абзацев"],
    "N1": ["сноски"],
    "N2": ["сноски"],
    "N3": ["сноски"],
    "B2": ["виды блоков"],
    "B4": ["виды блоков"],
    "F2": ["виды блоков"],
    "S5": ["структура"],
    "D1": ["сверка с картинкой", "обрывки"],
    "T3": ["символы"],
    "T5": ["колонтитулы", "колонтитулы без разметки", "лишний текст"],
}


def responsible(cls: str, catalog: dict | None = None) -> list[str]:
    from pdf2fb2_lab import defects

    catalog = catalog if catalog is not None else defects.load()
    d = catalog.get(cls)
    names = [c["check"] for c in (d.caught if d else []) if c.get("check")]
    return list(dict.fromkeys(names + EXTRA_CHECKS.get(cls, [])))


def analyze(result: dict) -> dict:
    """Итог `bench` по синтетике → по видам и классам: выполнено утверждений, и где отчёт
    зелёный (все проверки, отвечающие за класс, ✅), а утверждения класса не выполнены."""
    from pdf2fb2_lab import defects

    catalog = defects.load()
    by_kind: dict[str, dict] = {}
    by_class: dict[str, list[int]] = {}
    green_bad: list[dict] = []
    for b in result["books"]:
        kind = slice_of(b["name"])
        k = by_kind.setdefault(kind, {"books": 0, "passed": 0, "total": 0, "status": []})
        k["books"] += 1
        k["status"].append(b.get("status"))
        sc = b.get("assertions") or {}
        k["passed"] += sc.get("passed", 0)
        k["total"] += sc.get("total", 0)
        checks = b.get("checks") or {}
        for cls, (ok, total) in (sc.get("by_class") or {}).items():
            row = by_class.setdefault(cls, [0, 0])
            row[0] += ok
            row[1] += total
            if ok < total:
                resp = [c for c in responsible(cls, catalog) if c in checks]
                st = {c: checks[c] for c in resp}
                if all(v == "ok" for v in st.values()):
                    fails = [
                        r["line"] for r in sc.get("results", []) if r["cls"] == cls and not r["ok"]
                    ]
                    green_bad.append(
                        {
                            "book": b["name"],
                            "class": cls,
                            "failed": total - ok,
                            "total": total,
                            "checks": st,
                            "example": fails[:2],
                        }
                    )
    return {"by_kind": by_kind, "by_class": by_class, "green_bad": green_bad}
