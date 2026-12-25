"""Заголовки книги: откуда взять структуру и какие строки PDF — заголовки.

Источники по убыванию доверия:

1. **Закладки PDF** — если они согласны с печатным оглавлением (или его нет). Закладки
   склеенных PDF бывают мусором («2.pdf», фамилии авторов на месте глав) — тогда их
   перевешивает печатное оглавление.
2. **Печатное оглавление** — страницы «Содержание»: пункт, номер страницы, рубрики
   (жирные, капсом, крупнее), авторы под пунктом или перед ним. Номер страницы через
   смещение нумерации (оно уже известно по номерам страниц, этап 3) даёт страницу PDF.
3. **Оформление** — когда нет ни того, ни другого: короткие строки крупнее, жирные или
   капсом, одни в своей колонке; уровень — по нумерации («2.1» глубже «2») или по стилю.
   Не заголовки: строки печатного оглавления, которое не сошлось с текстом; строка, где
   крупно только начало; формула капсом; выделенная строка во всю ширину колонки, которую
   вплотную продолжает строка текста. Вторая строка названия со строчной — продолжение
   (кроме сканов).

Ожидаемые заголовки (из 1–2) ищутся среди строк своей страницы по тексту, в порядке
книги. Не нашёлся — заголовок из текста закладки/оглавления в начало его страницы
(навигация как в PDF, источника у него нет).

Модуль не знает о модели книги: возвращает уровни и строки заголовков, а `build` делает
из них элементы потока. Поправки уровней (`fix_levels`) — над готовым потоком: «Глава 1» +
название — один заголовок; главы внутри частей, если закладки плоские.
"""

from __future__ import annotations

import functools
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from pdf2fb2.model.ir import BODY, PAGENUM, Doc, Line

# --- общее ------------------------------------------------------------------------------


def norm(s: str) -> str:
    s = s.lower().replace("ё", "е").replace("\u00ad", "")
    return " ".join(re.findall(r"[^\W_]+", s))


_ENUM = re.compile(
    r"^\s*(?:(?:глава|часть|раздел|книга|том|приложение|chapter|part|section|book|appendix|§)"
    r"\s*)?(?:[ivxlcdm]+|\d+(?:\.\d+)*|[a-zа-я])(?:[.):]|\s|$)",
    re.I,
)
# «Глава 1», «CHAPTER IV.», «Часть II», «§ 3», «1», «2.3.» — строка-метка без названия
_LABEL = re.compile(
    r"^\s*(?:(?:глава|часть|раздел|книга|том|приложение|chapter|part|section|book|appendix|"
    r"лекция|lecture|§)\s*(?:[ivxlcdm]+|\d+|[a-zа-я])\b|[ivxlcdm]+|\d+(?:\.\d+)*|[A-ZА-Я])"
    r"\s*[.:)]?\s*$",
    re.I,
)
_WORD_LABEL = re.compile(
    r"^\s*(?:глава|часть|раздел|книга|лекция|chapter|part|section|book|lecture|§)\s*"
    r"((?:[ivxlcdm]+|\d+)[a-zа-я]?)\s*[.:]?\s*$",
    re.I,
)
_PART = re.compile(r"^\s*(часть|раздел|книга|том|part|book)\s+([ivxlcdm]+|\d+|[а-яa-z]+)\b", re.I)
_CHAPTER = re.compile(r"^\s*(глава|chapter|лекция|lecture)\s+([ivxlcdm]+|\d+)\b", re.I)
_BACK = re.compile(
    r"^\s*(приложени[ея]|библиограф|литература|список литературы|предметный указатель|"
    r"именной указатель|указатель|примечания|послесловие|appendix|appendices|bibliography|"
    r"references|index|notes|afterword)",
    re.I,
)
_TOC_TITLE = re.compile(
    r"^\s*(с\s*о\s*д\s*е\s*р\s*ж\s*а\s*н\s*и\s*е|о\s*г\s*л\s*а\s*в\s*л\s*е\s*н\s*[іиі]\s*[еє]|"
    r"c\s*o\s*n\s*t\s*e\s*n\s*t\s*s|table of contents)\s*\.?\s*$",
    re.I,
)
# «Бондаренко Д. М.», «Д. М. Бондаренко, Л. Е. Гринин», «Barysheva E.V.», «Т. Дж. Барфилд»
_NAME = (
    r"(?:[A-ZА-ЯЁ][a-zа-яё'’]+(?:-[A-ZА-ЯЁ]?[a-zа-яё'’]+)*\s+(?:[A-ZА-ЯЁ][a-zа-яё]{0,2}\.\s?){1,3}"
    r"|(?:[A-ZА-ЯЁ][a-zа-яё]{0,2}\.\s?){1,3}\s*(?:[a-zа-яё]+\s)*"
    r"[A-ZА-ЯЁ][a-zа-яё'’]+(?:-[A-ZА-ЯЁ]?[a-zа-яё'’]+)*)"
)
_BYLINE = re.compile(rf"^\s*{_NAME}(?:\s*(?:,|и|and|&)\s*{_NAME})*[\s,.]*$")
# автор перед названием в оглавлении журнала: «Огородникова О. А. Гастроли…» — только
# «Фамилия И. О.», иначе «V. Next Stage» (номер главы + слово) принимается за автора
_SURNAME = r"[A-ZА-ЯЁ][a-zа-яё'’]+(?:-[A-ZА-ЯЁ]?[a-zа-яё'’]+)*\s+(?:[A-ZА-ЯЁ][a-zа-я]?\.\s?){1,3}"
# «А.Ю. Эвнин. Название», «О.Ю. Дмитриев, Р.Г. Женодаров. Название» — с точкой после фамилии
_INITIALS = r"(?:[A-ZА-ЯЁ]\.\s?){1,3}\s*[A-ZА-ЯЁ][a-zа-яё'’]+(?:-[A-ZА-ЯЁ]?[a-zа-яё'’]+)*"
_AUTHOR_INITIALS = re.compile(rf"^\s*{_INITIALS}(?:\s*,\s*{_INITIALS})*\.\s+(?=[«\"“A-ZА-ЯЁ])")
_AUTHOR_PREFIX = re.compile(rf"^\s*{_SURNAME}(?:\s*,\s*{_SURNAME})*[\s,]*(?=[«\"“A-ZА-ЯЁ])")


def is_label(text: str) -> bool:
    t = text.strip()
    if re.fullmatch(r"[ivxlc]+\.?", t):
        return False  # строчное «i», «iv» — номер страницы предисловия или мусор, не метка главы
    return bool(_LABEL.match(t)) and len(t) <= 24


def is_bold(ln: Line) -> bool:
    """Вся строка жирная."""
    sp = [s for s in ln.spans if s.text.strip()]
    return bool(sp) and all(s.bold for s in sp)


def is_caps(text: str) -> bool:
    """Текст капсом (≥ 90% букв заглавные, букв не меньше трёх)."""
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 3 and sum(c.isupper() for c in letters) >= 0.9 * len(letters)


def in_region(ln: Line, regions: list, kinds: tuple[str, ...]) -> bool:
    """Строка внутри области модели разметки одного из видов `kinds`."""
    x0, y0, x1, y1 = ln.bbox
    cy = (y0 + y1) / 2
    for r in regions:
        if r[4] in kinds and r[0] - 2 <= x0 and x1 <= r[2] + 2 and r[1] - 2 <= cy <= r[3] + 2:
            return True
    return False


@dataclass
class Entry:
    """Ожидаемый заголовок: из закладки или пункта печатного оглавления."""

    level: int
    title: str
    page: int  # индекс страницы PDF; -1 — неизвестна
    group: bool = False  # рубрика оглавления (без номера страницы): встаёт перед пунктом


@dataclass
class Heading:
    level: int
    lines: list[Line]  # строки PDF заголовка (пусто — заголовок из текста оглавления)
    title: str = ""  # текст для заголовка без строк
    page: int = -1
    y: float = -1.0  # заголовок без строк встаёт перед первой строкой ниже y (-1 — в начало)


@dataclass
class Found:
    """Результат: id строки -> заголовок; заголовки без строк — по страницам."""

    by_line: dict[str, Heading] = field(default_factory=dict)
    synthetic: dict[int, list[Heading]] = field(default_factory=dict)
    dropped: dict[str, str] = field(default_factory=dict)  # печатное оглавление
    source: str = ""  # закладки / печатное оглавление / оформление
    stats: Counter[str] = field(default_factory=Counter)
    why: str = ""  # почему выбран этот источник (для отчёта)
    expected: list[Entry] = field(default_factory=list)  # что обещает источник (для проверки)
    # пункт источника (индекс в `expected`) -> заголовок, которым он стал (найденный или
    # из текста пункта): по нему правки модели (`structure.py`) снимают пункты из проверки
    entry_heading: dict[int, Heading] = field(default_factory=dict)
    toc_pages: set[int] = field(default_factory=set)  # страницы печатного оглавления
    revised: bool = False  # `expected` поправлен моделью (этап 17): добавлено, снято


# --- строки и ряды ----------------------------------------------------------------------


@dataclass
class Row:
    """Строки PDF на одной высоте подряд (номер, название, отточие, номер страницы)."""

    lines: list[Line]

    @property
    def text(self) -> str:
        return " ".join(ln.text.strip() for ln in self.lines if ln.text.strip())

    @property
    def page(self) -> int:
        return self.lines[0].page

    @property
    def x0(self) -> float:
        return min(ln.bbox[0] for ln in self.lines)

    @property
    def x1(self) -> float:
        return max(ln.bbox[2] for ln in self.lines)

    @property
    def size(self) -> float:
        return max(self.lines, key=lambda ln: len(ln.text.strip())).size

    @property
    def bold(self) -> bool:
        main = [ln for ln in self.lines if re.search(r"[^\W\d_]{2}", ln.text)]
        return bool(main) and all(is_bold(ln) for ln in main)


def line_rows(lines: list[Line]) -> list[Row]:
    """Строки, сгруппированные в ряды по высоте (для печатного оглавления)."""
    out: list[Row] = []
    for ln in lines:
        if not ln.text.strip():
            continue
        if out:
            last = out[-1].lines[-1]
            h = max(1.0, min(ln.bbox[3] - ln.bbox[1], last.bbox[3] - last.bbox[1]))
            same = abs((ln.bbox[1] + ln.bbox[3]) / 2 - (last.bbox[1] + last.bbox[3]) / 2) < 0.4 * h
            if same and ln.bbox[0] >= last.bbox[2] - 1:
                out[-1].lines.append(ln)
                continue
        out.append(Row([ln]))
    return out


# --- печатное оглавление ----------------------------------------------------------------

_TOC_END = re.compile(
    r"^(?P<t>.*?[^\W\d_].*?)[\s.…·_]*[\s.…·_](?P<n>\d{1,4}|(?<=[.…·_ ])[ivxlc]{1,6})\s*$"
)
_LEADER_END = re.compile(r"(?:\.\s*){3,}$|…+\s*$|[·_]{3,}\s*$")
_NUM = re.compile(r"^\s*(\d{1,4})\s*$")


@dataclass
class TocRow:
    row: Row
    kind: str = ""  # entry (кончается номером страницы), text, byline, group, head
    number: int | None = None
    title: str = ""


@dataclass
class PrintedToc:
    pages: list[int]
    entries: list[Entry]
    rows: list[TocRow]


def _toc_rows(rows: list[Row]) -> list[TocRow]:
    """Разметить ряды страницы: какие кончаются номером страницы (с отточием или номер
    отдельным рядом после отточия), остальные — текст."""
    out: list[TocRow] = []
    for r in rows:
        t = r.text
        m = _TOC_END.match(t)
        n = _NUM.match(t)
        if n and out and out[-1].kind == "text" and _LEADER_END.search(out[-1].row.text):
            # номер страницы отдельным рядом после отточия (РУДН)
            prev = out[-1]
            prev.kind, prev.number = "entry", int(n.group(1))
            prev.title = _LEADER_END.sub("", prev.row.text).strip()
            prev.row.lines += r.lines
            continue
        # строка таблицы («Transformer (big) 28.4 41.8»): перед номером тоже число
        # (с отточием перед номером это не таблица: «школы 425 . . . . 52»)
        table_row = (
            bool(re.search(r"[\d%]\s*$", m.group("t")))
            and not _LEADER_END.search(t[: m.start("n")])
            if m
            else False
        )
        if m and not _NUM.match(m.group("t")) and not table_row:
            # римский номер (предисловие на «ix») — пункт без страницы основного счёта
            num = int(m.group("n")) if m.group("n").isdigit() else -1
            out.append(TocRow(r, "entry", num, m.group("t").strip(" .…·_")))
        else:
            out.append(TocRow(r, "text", title=t))
    # номер без отточия («Integration 180», «1 Introduction 3») — только если номера
    # выровнены по правому краю, как в оглавлении, а не случайное число в конце фразы
    ends = Counter(round(tr.row.x1) for tr in out if tr.kind == "entry")
    if ends:
        right, cnt = ends.most_common(1)[0]
        for tr in out:
            if tr.kind != "entry":
                continue
            leader = re.search(r"(?:\.\s*){2,}\d+\s*$|…\s*\d+\s*$|[·_]{2,}\s*\d+\s*$", tr.row.text)
            if not leader and (cnt < 3 or abs(tr.row.x1 - right) > 4):
                tr.kind, tr.number, tr.title = "text", None, tr.row.text
    return out


def find_printed_toc(doc: Doc, by_page: dict[int, list[Line]]) -> list[PrintedToc]:
    """Печатные оглавления: страницы в начале или конце книги, где много рядов кончаются
    номером страницы и номера растут. Подряд идущие такие страницы — одно оглавление;
    оглавлений бывает несколько (на двух языках)."""
    n = len(doc.pages)
    window = max(15, n // 8)
    cand = sorted(set(range(min(n, window))) | set(range(max(0, n - window), n)))
    marked: dict[int, list[TocRow]] = {}
    for p in cand:
        lines = [ln for ln in by_page.get(p, []) if ln.role == BODY]
        rows = _toc_rows(line_rows(lines))
        nums = [tr.number for tr in rows if tr.kind == "entry"]
        titled = any(_TOC_TITLE.match(tr.row.text) for tr in rows[:4])
        if len(nums) < (3 if titled else 5) or (not titled and len(nums) < 0.3 * len(rows)):
            continue
        rising = sum(1 for a, b in zip(nums, nums[1:], strict=False) if b >= a)
        if rising < 0.8 * (len(nums) - 1):
            continue  # указатель или таблица: номера не по порядку
        marked[p] = rows
    out: list[PrintedToc] = []
    for p in sorted(marked):
        rows = marked[p]
        titled = any(_TOC_TITLE.match(tr.row.text) for tr in rows[:4])
        if out and out[-1].pages[-1] == p - 1 and not titled:
            out[-1].pages.append(p)
            out[-1].rows += rows
        else:
            out.append(PrintedToc([p], [], list(rows)))
    for toc in out:
        toc.entries = _parse_toc(toc.rows)
    return [t for t in out if sum(1 for e in t.entries if e.page >= 0) >= 3]


def _strip_author(t: str) -> str:
    return _AUTHOR_PREFIX.sub("", t, count=1).strip()


def _join(parts: list[str]) -> str:
    out = ""
    for p in parts:
        p = p.strip()
        if out.endswith("-") and p[:1].islower():
            out = out[:-1] + p
        else:
            out = (out + " " + p).strip()
    return out


def _parse_toc(rows: list[TocRow]) -> list[Entry]:
    """Пункты оглавления. Ряды без номера перед пунктом — продолжение названия, рубрика
    (крупнее, жирнее или капсом, чем пункты) или авторы (их пропускаем)."""
    entries = [tr for tr in rows if tr.kind == "entry"]
    if not entries:
        return []
    size = statistics.median(tr.row.size for tr in entries)
    bold = sum(tr.row.bold for tr in entries) > len(entries) / 2
    caps = sum(is_caps(tr.title) for tr in entries) > len(entries) / 2

    def group_like(tr: TocRow) -> bool:
        t = tr.row.text
        if _ENUM.match(t) and not _PART.match(t):
            return False
        return bool(
            tr.row.size >= size + 0.5
            or (tr.row.bold and not bold)
            or (is_caps(t) and not caps)
            or _PART.match(t)
        )

    out: list[Entry] = []
    buf: list[TocRow] = []
    group: list[str] = []
    after_entry = False
    has_groups = False
    raw: list[tuple[str, str, int, TocRow]] = []  # (тип, текст, номер, ряд пункта)
    # всё до заголовка «Содержание» на его странице — шапка журнала, не оглавление
    for k, tr in enumerate(rows):
        if _TOC_TITLE.match(tr.row.text):
            for h in rows[:k]:
                if h.row.page == tr.row.page:
                    h.kind = "head"
            break
    last = 0
    rubrics = any(tr.kind == "text" and group_like(tr) for tr in rows)
    for tr in rows:
        if tr.kind == "head":
            continue
        if tr.kind == "entry" and tr.number is not None and 0 < tr.number < last:
            tr.kind = "text"  # номер меньше предыдущего: колонтитул «2026 Том 25 № 1»
        elif tr.kind == "entry" and tr.number:
            last = tr.number
        t = tr.row.text.strip()
        if _TOC_TITLE.match(t) or re.match(
            r"^\s*(chapter|page|стран\.?|стр\.?|глава)\s*(page)?\s*$", t, re.I
        ):
            tr.kind = "head"
            continue
        if tr.kind == "text":
            if _BYLINE.match(t) and not group_like(tr):
                tr.kind = "byline"
                continue
            if group_like(tr) and not buf:
                group.append(t)
                tr.kind = "group"
                continue
            if after_entry and not buf and _NUM.match(t):
                continue
            buf.append(tr)
            continue
        # пункт. Ряд текста, отделённый от следующего пробелом (а не вплотную, как
        # перенос названия), — рубрика кеглем пунктов («Задачник (составители …)»), если
        # рубрики в этом оглавлении вообще есть
        if buf and rubrics and not group:
            nxt = [*buf[1:], tr]
            cut = 0
            for k, b in enumerate(buf):
                gap = nxt[k].row.lines[0].bbox[1] - max(ln.bbox[3] for ln in b.row.lines)
                if b.row.page == nxt[k].row.page and gap > 0.4 * size:
                    cut = k + 1
            if cut:
                group = [b.row.text.strip() for b in buf[:cut]]
                buf = buf[cut:]
        if group:
            raw.append(("group", _join(group), -1, tr))
            group = []
            has_groups = True
        title = _join([b.row.text for b in buf] + [tr.title])
        # автор перед названием («Гринин Л. Е. Название») снимается только при поиске в
        # тексте (`title_variants`): «Создание С. И. Шварцбурдом…» — не автор
        raw.append(("entry", title, tr.number or 0, tr))
        buf = []
        after_entry = True
    # уровни: рубрики — 1; нумерованные пункты — по глубине номера («2.1» — 2) под
    # рубрикой; ненумерованные — по отступу относительно обычного (левее — выше); пункты
    # до первой рубрики («Введение» перед «Частью I») — верхнего уровня
    g = 1 if has_groups else 0
    plain = [round(tr.row.x0) for k, t, _, tr in raw if k == "entry" and not _ENUM.match(t)]
    mode_x = Counter(plain).most_common(1)[0][0] if plain else 0
    seen_group = False
    for kind, title, num, tr in raw:
        if kind == "group":
            out.append(Entry(1, title, -1, group=True))
            seen_group = True
            continue
        m = re.match(r"^\s*(\d+(?:\.\d+)*)[.\s]", title)
        if _ENUM.match(title):
            lv = (m.group(1).count(".") + 1 if m else 1) + g
        else:
            x = round(tr.row.x0)
            lv = 1 + g + (1 if x > mode_x + 3 else 0) - (1 if x < mode_x - 3 else 0)
        if has_groups and not seen_group:
            lv = max(1, lv - g)
        out.append(Entry(max(1, lv), title, num if num > 0 else -1))
    return out


def _clusters(xs: list[int]) -> list[int]:
    out: list[int] = []
    for x in sorted(xs):
        if not out or x - out[-1] > 3:
            out.append(x)
    return out


def _page_offset(doc: Doc) -> int | None:
    """Номер страницы − индекс страницы PDF (по номерам страниц, найденным на этапе 3)."""
    c: Counter[int] = Counter()
    for ln in doc.lines:
        if ln.role == PAGENUM and ln.text.strip().isdigit():
            c[int(ln.text.strip()) - ln.page] += 1
    if c:
        return c.most_common(1)[0][0]
    labels: Counter[int] = Counter()
    for p in doc.pages:
        if p.label.isdigit():
            labels[int(p.label) - p.index] += 1
    return labels.most_common(1)[0][0] if labels else None


def _offset_by_titles(entries: list[Entry], ctx: Ctx) -> int | None:
    """Сдвиг номеров оглавления, когда номера страниц в PDF не нашлись: первые пункты
    ищутся по всей книге, сдвиг — самый частый (номер в оглавлении − индекс страницы)."""
    c: Counter[int] = Counter()
    for e in [e for e in entries if e.page >= 0][:12]:
        for p in range(len(ctx.doc.pages)):
            if p in ctx.skip_pages:
                continue
            lines = [ln for ln in ctx.by_page.get(p, []) if ln.role == BODY]
            if find_lines(lines, e.title, ctx):
                c[e.page - p] += 1
                break
    if not c:
        return None
    off, n = c.most_common(1)[0]
    return off if n >= 3 and n >= 0.5 * sum(c.values()) else None


# --- поиск заголовка среди строк --------------------------------------------------------


@dataclass
class Ctx:
    doc: Doc
    by_page: dict[int, list[Line]]
    body_size: float
    skip_pages: set[int] = field(default_factory=set)
    used: set[str] = field(default_factory=set)


def styled(ln: Line, ctx: Ctx) -> bool:
    """Строка выделена: крупнее основного, жирная, капсом (и капителью) или в области
    заголовка по модели разметки."""
    t = ln.text.strip()
    return (
        ln.size >= ctx.body_size + 0.4
        or is_bold(ln)
        or is_caps(t)
        or in_region(ln, ctx.doc.pages[ln.page].layout, ("section-header", "title"))
    )


def heading_like(lines: list[Line], ctx: Ctx) -> bool:
    if any(styled(ln, ctx) for ln in lines):
        return True
    return len(lines) <= 2 and sum(len(ln.text.strip()) for ln in lines) < 80


@functools.lru_cache(maxsize=4096)
def title_variants(title: str) -> tuple[str, ...]:
    """Как пункт оглавления может стоять в тексте: целиком, без номера, без авторов
    (нормализовано, первый — целиком)."""
    t = norm(title)
    out = [t]
    m = _ENUM.match(title)
    if m:
        bare = norm(title[m.end() :])
        if bare and bare != t:
            out.append(bare)
    # закладка «Section I.» / «Глава 3», а в тексте только номер «I.» / «3»
    m = _WORD_LABEL.match(title)
    if m and norm(m.group(1)) not in out:
        out.append(norm(m.group(1)))
    for a in (norm(_strip_author(title)), norm(_AUTHOR_INITIALS.sub("", title, count=1))):
        if a and a not in out:
            out.append(a)
    return tuple(x for x in out if x)


def find_lines(
    lines: list[Line], title: str, ctx: Ctx, start: int = 0
) -> tuple[int, list[Line]] | None:
    """Строки (до 6 подряд), чей текст — заголовок `title` (с номером или без, с
    авторами или без). Перед найденным может стоять строка-метка («3», «Глава 1»): она
    входит в заголовок. Возвращает индекс первой строки и строки."""
    wants = title_variants(title)
    best: tuple[float, int, list[Line]] | None = None
    # надпись внутри рисунка («Scaled Dot-Product Attention» на схеме) — только если
    # настоящего заголовка дальше нет
    in_figure: tuple[int, list[Line]] | None = None
    # надпись без номера, а ниже на той же странице то же с номером в строке («3.2.1») —
    # заголовок второе (над схемой в статье подписи повторяют названия разделов)
    plain: tuple[int, list[Line]] | None = None
    for i in range(start, len(lines)):
        if lines[i].id in ctx.used:
            continue
        if plain is not None and lines[i].page != plain[1][0].page:
            return plain
        figure = in_region(lines[i], ctx.doc.pages[lines[i].page].layout, ("picture",))
        acc = ""
        for j in range(i, min(i + 6, len(lines))):
            if lines[j].id in ctx.used:
                break
            acc = (acc + " " + norm(lines[j].text)).strip()
            if not acc:
                break
            hit = any(acc == w for w in wants)
            prefix = any(w.startswith(acc) for w in wants)
            if hit:
                cand = lines[i : j + 1]
                if figure:
                    in_figure = in_figure or (i, cand)
                    break
                if heading_like(cand, ctx):
                    k, got = _with_label(lines, i, cand, ctx)
                    if got[0] is not cand[0] or _ENUM.match(acc) or not _label_on_page(lines, i):
                        return k, got
                    plain = plain or (k, got)
                    break
            if not prefix:
                if figure:
                    break
                r = max(SequenceMatcher(None, acc, w).ratio() for w in wants)
                if r > 0.88 and heading_like(lines[i : j + 1], ctx):
                    if best is None or r > best[0]:
                        best = (r, i, lines[i : j + 1])
                break
    if plain:
        return plain
    if best:
        return _with_label(lines, best[1], best[2], ctx)
    if in_figure:
        return in_figure
    return None


def _label_on_page(lines: list[Line], i: int) -> bool:
    """Есть ли дальше на странице строки `lines[i]` номер раздела отдельной строкой."""
    page = lines[i].page
    for ln in lines[i + 1 :]:
        if ln.page != page:
            return False
        if re.fullmatch(r"\s*\d+(?:\.\d+)+\.?\s*", ln.text):
            return True
    return False


def _with_label(lines: list[Line], i: int, cand: list[Line], ctx: Ctx) -> tuple[int, list[Line]]:
    if i > 0:
        prev = lines[i - 1]
        if (
            prev.id not in ctx.used
            and is_label(prev.text)
            and prev.page == cand[0].page
            and cand[0].bbox[1] - prev.bbox[3] < 3 * max(prev.size, cand[0].size)
            and not is_label(cand[0].text)
        ):
            return i - 1, [prev, *cand]
    return i, cand


def match_entries(entries: list[Entry], ctx: Ctx, found: Found) -> None:
    """Каждый ожидаемый заголовок — к строкам на его странице (±1, затем до 15 страниц
    вперёд), не раньше предыдущего найденного: порядок книги сохраняется. Не нашёлся —
    заголовок из его текста встаёт на его страницу после предыдущего найденного.

    Рубрики оглавления (без страницы) ищутся вторым проходом — строго между соседними
    пунктами; не нашлись — встают перед следующим пунктом."""
    n = len(ctx.doc.pages)
    # где встал каждый пункт: (страница, y начала, y конца, индекс строки после, id 1-й строки)
    at: dict[int, tuple[int, float, float, int, str]] = {}
    synth: list[tuple[int, float, float, Heading]] = []  # страница, y, порядок, заголовок
    pos = (0, 0, -1.0)
    for idx, e in enumerate(entries):
        if e.group or not norm(e.title):
            continue
        if e.page >= 0:
            pages = [e.page, e.page + 1, e.page - 1]
            start = max(pos[0], e.page)
            pages += [p for p in range(start, min(n, start + 15)) if p not in pages]
        else:
            pages = list(range(pos[0], min(n, pos[0] + 15)))
        hit = None
        for p in pages:
            if p < pos[0] or p < 0 or p >= n or p in ctx.skip_pages:
                continue
            lines = [ln for ln in ctx.by_page.get(p, []) if ln.role == BODY]
            r = find_lines(lines, e.title, ctx, pos[1] if p == pos[0] else 0)
            if r:
                hit = (p, r)
                if e.page >= 0 and p not in pages[:3]:
                    found.stats["toc_moved"] += 1
                break
        if hit is None:
            page = e.page if e.page > pos[0] else pos[0]
            if not 0 <= page < n:
                continue
            y = pos[2] if page == pos[0] else -1.0
            h = Heading(e.level, [], e.title.strip(), page, y)
            synth.append((page, y, idx, h))
            found.entry_heading[idx] = h
            found.stats["toc_synthetic"] += 1
            at[idx] = (page, y, y, pos[1] if page == pos[0] else 0, "")
            pos = (page, at[idx][3], y)
            continue
        p, (i, lns) = hit
        found.stats["toc_matched"] += 1
        h = Heading(e.level, lns, page=p)
        found.entry_heading[idx] = h
        for ln in lns:
            found.by_line[ln.id] = h
            ctx.used.add(ln.id)
        at[idx] = (p, lns[0].bbox[1], lns[-1].bbox[3], i + len(lns), lns[0].id)
        pos = (p, i + len(lns), lns[-1].bbox[3])
    # рубрики: между предыдущим и следующим пунктом
    for idx, e in enumerate(entries):
        if not e.group or not norm(e.title):
            continue
        prev = max((k for k in at if k < idx), default=None)
        nxt = min((k for k in at if k > idx), default=None)
        lo = at[prev] if prev is not None else (0, -1.0, -1.0, 0, "")
        hi = at[nxt] if nxt is not None else (n - 1, 1e9, 1e9, 0, "")
        hit = None
        for p in range(lo[0], hi[0] + 1):
            if p in ctx.skip_pages:
                continue
            lines = [
                ln
                for ln in ctx.by_page.get(p, [])
                if ln.role == BODY
                and (p > lo[0] or ln.bbox[1] >= lo[2])
                and (p < hi[0] or ln.bbox[3] <= hi[1])
            ]
            r = find_lines(lines, e.title, ctx)
            if r:
                hit = (p, r)
                break
        if hit:
            p, (i, lns) = hit
            found.stats["toc_matched"] += 1
            h = Heading(e.level, lns, page=p)
            found.entry_heading[idx] = h
            # рубрика вверху страницы, но в потоке PDF — после названия статьи: ставим
            # перед следующим пунктом (по высоте), строки остаются источником заголовка
            if nxt is not None and hi[0] == p and hi[4] and lns[0].id > hi[4]:
                h.y = hi[1] - 0.01
                synth.append((p, h.y, idx - 0.5, h))
            for ln in lns:
                found.by_line[ln.id] = h
                ctx.used.add(ln.id)
            at[idx] = (p, lns[0].bbox[1], lns[-1].bbox[3], i + len(lns), lns[0].id)
            continue
        page, y = (hi[0], hi[1] - 0.01) if nxt is not None else (lo[0], 1e9)
        h = Heading(e.level, [], e.title.strip(), page, y)
        found.entry_heading[idx] = h
        synth.append((page, y, idx - 0.5, h))
        found.stats["toc_synthetic"] += 1
    for page, _y, _, h in sorted(synth, key=lambda x: (x[0], x[1], x[2])):
        found.synthetic.setdefault(page, []).append(h)


# --- выбор источника --------------------------------------------------------------------


def _bookmarks_agree(doc: Doc, entries: list[Entry]) -> float:
    """Доля пунктов печатного оглавления, у которых есть закладка: с тем же текстом или
    на той же странице (закладки «Chapter I» при оглавлении «I. To Deliver You…» —
    согласны). Закладки, которые пропускают пятую часть оглавления, неполны."""
    marks = [norm(t.title) for t in doc.toc]
    pages = {t.page for t in doc.toc}
    items = [e for e in entries if e.page >= 0]
    if not items:
        return 1.0
    hit = 0
    for e in items:
        if {e.page - 1, e.page, e.page + 1} & pages:
            hit += 1
            continue
        vs = title_variants(e.title)
        if any(
            v == m
            or (
                len(v) > 3
                and (v in m or m in v)
                and min(len(v), len(m)) > 0.5 * max(len(v), len(m))
            )
            or SequenceMatcher(None, v, m).ratio() > 0.85
            for v in vs
            for m in marks
        ):
            hit += 1
    return hit / len(items)


def _cyrillic(text: str) -> bool:
    cyr = sum(1 for c in text.lower() if "а" <= c <= "я" or c == "ё")
    lat = sum(1 for c in text.lower() if "a" <= c <= "z")
    return cyr > lat


def find(doc: Doc, by_page: dict[int, list[Line]], body_size: float) -> Found:
    found = Found()
    ctx = Ctx(doc, by_page, body_size)
    tocs = find_printed_toc(doc, by_page)
    toc_pages = {p for t in tocs for p in t.pages}
    ctx.skip_pages = toc_pages
    found.toc_pages = set(toc_pages)
    offset = _page_offset(doc)
    best: tuple[int, PrintedToc, list[Entry]] | None = None
    real: list[PrintedToc] = []  # оглавления, чьи пункты нашлись в тексте
    for t in tocs:
        if offset is None:  # номеров страниц нет — сдвиг по найденным в тексте пунктам
            offset = _offset_by_titles(
                t.entries, Ctx(doc, by_page, body_size, skip_pages=toc_pages)
            )
        ents = [
            Entry(e.level, e.title, e.page - offset if (e.page >= 0 and offset is not None) else -1)
            if e.page >= 0
            else e
            for e in t.entries
        ]
        # какое оглавление (из нескольких, на разных языках) описывает эту книгу:
        # больше всего пунктов нашлось на своих страницах
        probe = Ctx(doc, by_page, body_size, skip_pages=toc_pages)
        trial = Found()
        match_entries(ents, probe, trial)
        score = trial.stats["toc_matched"]
        if score >= max(3, 0.4 * sum(1 for e in ents if e.page >= 0)):
            real.append(t)
        # оглавление на языке книги важнее: в двуязычных журналах есть оба
        lang_ru = doc.stats.get("lang") == "ru"
        if _cyrillic(" ".join(e.title for e in ents)) != lang_ru:
            score = score // 2
        if best is None or score > best[0]:
            best = (score, t, ents)
    use_toc = False
    agree = None
    if best is not None and best[0] >= max(3, 0.4 * sum(1 for e in best[2] if e.page >= 0)):
        agree = _bookmarks_agree(doc, best[2]) if doc.toc else None
        use_toc = agree is None or agree < 0.8
    if doc.toc and not use_toc:
        found.source = "закладки"
        found.expected = [Entry(t.level, t.title, t.page) for t in doc.toc]
        found.why = (
            f"закладки PDF (с печатным оглавлением сходятся на {agree:.0%})"
            if agree is not None
            else "закладки PDF"
        )
        match_entries(found.expected, ctx, found)
    elif use_toc and best is not None:
        found.source = "печатное оглавление"
        found.expected = best[2]
        found.why = (
            f"печатное оглавление: закладки PDF расходятся с ним (сходятся на {agree:.0%})"
            if agree is not None
            else "печатное оглавление (закладок в PDF нет)"
        )
        match_entries(best[2], ctx, found)
    else:
        found.source = "оформление"
        found.why = "по оформлению (кегль, жирный, капс): " + (
            "печатное оглавление не сошлось с текстом" if tocs else "ни закладок, ни оглавления"
        )
        typographic(ctx, found)
    # печатное оглавление в тексте не нужно, если навигация есть: его номера страниц
    # в FB2 ничего не значат (строки уходят с причиной — проверка полноты их учтёт)
    # то же оглавление на другом языке: те же номера страниц
    for t in tocs:
        nums = {e.page for e in t.entries if e.page >= 0}
        if t not in real and any(
            len(nums & {e.page for e in r.entries if e.page >= 0}) >= 0.7 * len(nums) for r in real
        ):
            real.append(t)
    if found.by_line or found.synthetic:
        for t in real:
            for tr in t.rows:
                for ln in tr.row.lines:
                    found.dropped[ln.id] = "печатное оглавление (заменено навигацией FB2)"
    return found


# --- заголовки по оформлению ------------------------------------------------------------


def _style(r: Row, ctx: Ctx) -> tuple[float, bool, bool]:
    return (round(r.size * 2) / 2, r.bold, is_caps(r.text))


def typographic(ctx: Ctx, found: Found) -> None:
    """Без закладок и оглавления: ряды, выделенные кеглем, жирным или капсом, одни в своей
    колонке, короткие, не в таблице и не на рисунке. Уровень — по номеру раздела, иначе
    по стилю (крупнее — выше)."""
    doc = ctx.doc
    body = ctx.body_size
    # страницы печатного оглавления, которое не сошлось с текстом, — не заголовки: рубрики
    # оглавления («CHAPTER I» капсом) иначе встают главами перед самими главами
    groups = styled_groups(ctx, skip_pages=True)
    groups = _front_matter(groups, ctx)
    if not groups:
        return
    # стили: частые стили, похожие на основной текст (жирный кегля текста на каждой
    # странице — врезки, термины), без номеров — не заголовки
    styles = Counter(_style(g[-1], ctx) for g in groups)
    numbered: Counter[tuple] = Counter(_style(g[-1], ctx) for g in groups if number_depth(_text(g)))
    pages = max(1, len(doc.pages))
    keep = set()
    for st, c in styles.items():
        bigger = st[0] >= body + 0.8
        if not bigger and c > 2 * pages and numbered[st] < 0.5 * c:
            continue
        keep.add(st)
    groups = [g for g in groups if _style(g[-1], ctx) in keep]
    if not groups:
        return
    # единственная строка крупнее всех на первой странице — название документа
    order = sorted(keep, key=lambda s: (-s[0], not s[1], not s[2]))
    rank = {s: i + 1 for i, s in enumerate(order)}
    depth_of: dict[tuple, Counter[int]] = {}
    for g in groups:
        d = number_depth(_text(g))
        if d:
            depth_of.setdefault(_style(g[-1], ctx), Counter())[d] += 1
    use_numbers = sum(1 for g in groups if number_depth(_text(g))) >= 3
    for g in groups:
        st = _style(g[-1], ctx)
        d = number_depth(_text(g))
        if use_numbers and d:
            lv = d
        elif use_numbers and st in depth_of:
            lv = depth_of[st].most_common(1)[0][0]
        elif use_numbers:
            # без номера («Abstract», «References»): уровень стиля среди нумерованных
            lv = min(
                (depth_of[s].most_common(1)[0][0] for s in depth_of if rank[s] >= rank[st]),
                default=1,
            )
        else:
            lv = min(rank[st], 4)
        lines = [ln for r in g for ln in r.lines]
        h = Heading(lv, lines, page=lines[0].page)
        for ln in lines:
            found.by_line[ln.id] = h
        found.stats["typographic_headings"] += 1
    _demote_title(found, ctx)


def styled_groups(
    ctx: Ctx, skip: set[str] | frozenset[str] = frozenset(), skip_pages: bool = False
) -> list[list[Row]]:
    """Выделенные ряды (`_candidate`: кегль, жирный, капс, область заголовка; одни в своей
    колонке, не в таблице и не на рисунке), склеенные в группы: заголовок в 2–4 строки,
    метка «1» над названием. Строки из `skip` (уже заголовки, выброшенные) не берутся,
    `skip_pages` — без страниц печатного оглавления."""
    doc = ctx.doc
    groups: list[list[Row]] = []
    cont: set[int] = set()  # группы с продолжением со строчной
    for p in range(len(doc.pages)):
        if skip_pages and p in ctx.skip_pages:
            continue
        page = doc.pages[p]
        lines = [ln for ln in ctx.by_page.get(p, []) if ln.role == BODY and ln.id not in skip]
        rows = line_rows(lines)
        scan = bool(page.ocr) or page.image_cover > 0.5
        prev: list[Row] | None = None
        for k, r in enumerate(rows):
            ok = _candidate(r, rows, k, page, ctx)
            # вторая строка названия со строчной («О поземельных отношениях в» + «удельное
            # время») — продолжение заголовка, если набрана так же и идёт вплотную; не на
            # сканах: кегль и жирный чужого слоя распознавания ненадёжны
            if (
                not ok
                and not scan
                and prev is not None
                and _style(prev[-1], ctx) == _style(r, ctx)
                and r.lines[0].bbox[1] - prev[-1].lines[-1].bbox[3] < 0.8 * r.size
                and _candidate(r, rows, k, page, ctx, cont=True)
            ):
                if len(prev) >= 4:  # пять строк выделенного текста — абзац, не заголовок
                    groups.remove(prev)
                    prev = None
                    continue
                prev.append(r)
                cont.add(id(prev))
                continue
            if not ok:
                if prev is not None and _wrapped(prev[-1], r, rows):
                    groups.remove(prev)
                prev = None
                continue
            st = _style(r, ctx)
            if (
                prev is not None
                and _style(prev[-1], ctx) == st
                and r.lines[0].bbox[1] - prev[-1].lines[-1].bbox[3] < 0.8 * r.size
                and len(prev) < 4
                and not _ENUM.match(r.text)
            ):
                prev.append(r)
                continue
            # «1» отдельной строкой над названием — метка того же заголовка
            if (
                prev is not None
                and len(prev) == 1
                and is_label(prev[0].text)
                and not is_label(r.text)
            ):
                prev.append(r)
                continue
            prev = [r]
            groups.append(prev)
    # продолжение со строчной кончается запятой или переносом — дальше идёт текст: это
    # строки выделенного абзаца, а не название
    groups = [
        g
        for g in groups
        if not (id(g) in cont and re.search(r"[,;\-–—(]$", g[-1].text.strip()))
    ]
    return [g for g in groups if re.search(r"[^\W\d_]{2}", " ".join(r.text for r in g))]


def _right_edge(r: Row, rows: list[Row]) -> float | None:
    """Правый край колонки ряда: самый частый правый край рядов, что перекрывают его по
    горизонтали (выключка по ширине), если таких рядов не меньше трёх."""
    c = Counter(
        round(o.x1) for o in rows if o is not r and min(o.x1, r.x1) - max(o.x0, r.x0) > 0
    )
    edge = c.most_common(1)
    return float(edge[0][0]) if edge and edge[0][1] >= 3 else None


def _wrapped(last: Row, nxt: Row, rows: list[Row]) -> bool:
    """Выделенный ряд — первая строка абзаца, а не заголовок: он доходит до правого края
    колонки, а следующая строка текста мельче, начинается там же (или с висячим отступом)
    и идёт сразу под ним, без отбивки (запись каталога издательства, начало которой набрано
    крупнее). Название статьи над авторами по центру — не такой случай."""
    edge = _right_edge(last, rows)
    gap = nxt.lines[0].bbox[1] - last.lines[-1].bbox[3]
    return (
        edge is not None
        and last.x1 >= edge - 2
        and last.x1 - last.x0 >= 0.6 * (edge - min(ln.bbox[0] for o in rows for ln in o.lines))
        and last.x0 - 2 <= nxt.x0 <= last.x0 + 2 * last.size  # с края или висячий отступ
        and gap < 0.4 * last.size
        and nxt.size < last.size
    )


def _front_matter(groups: list[list[Row]], ctx: Ctx) -> list[list[Row]]:
    """Титул статьи или книги: до первого абзаца текста на первой странице с текстом —
    название, авторы, организации, «Аннотация». Из выделенных там строк заголовок —
    только самая крупная (название) и последняя перед текстом («Abstract»)."""
    first = min((ln.page for ln in ctx.doc.lines if ln.role == BODY), default=-1)
    body = [
        ln
        for ln in ctx.by_page.get(first, [])
        if ln.role == BODY and abs(ln.size - ctx.body_size) < 0.6 and len(ln.text.strip()) > 50
    ]
    if not body:
        return groups
    top = min(ln.bbox[1] for ln in body)
    front = [g for g in groups if g[0].page == first and g[-1].lines[-1].bbox[3] <= top + 1]
    if len(front) <= 2:
        return groups
    biggest = max(front, key=lambda g: g[0].size)
    keep = {id(biggest), id(front[-1])}
    return [g for g in groups if g not in front or id(g) in keep]


def _demote_title(found: Found, ctx: Ctx) -> None:
    """Название статьи — самый крупный заголовок, один в книге: не надстраиваем над ним
    остальное (уровни сдвигаются так, чтобы разделы были верхним уровнем)."""
    hs = list({id(h): h for h in found.by_line.values()}.values())
    if not hs:
        return
    top = min(h.level for h in hs)
    tops = [h for h in hs if h.level == top]
    if len(tops) == 1 and len(hs) > 2 and tops[0].page <= 1:
        for h in hs:
            if h is not tops[0]:
                h.level = max(top, h.level - 1)


def _text(g: list[Row]) -> str:
    return " ".join(r.text for r in g)


def number_depth(t: str) -> int:
    """Глубина номера раздела: «3» — 1, «3.2» — 2, «A.1» — 2; без номера — 0."""
    m = re.match(r"^\s*((?:\d+|[A-Z])(?:\.\d+)*)\.?\s+[^\W\d_]", t)
    if not m:
        m2 = re.match(r"^\s*(?:глава|chapter|часть|part|§)\s*([ivxlcdm]+|\d+)\b", t, re.I)
        return 1 if m2 else 0
    num = m.group(1)
    if re.fullmatch(r"[A-Z]", num) and not re.match(r"^\s*[A-Z][.\s]+[A-ZА-Я]", t):
        return 0
    return num.count(".") + 1


def _formula_row(r: Row) -> bool:
    """В ряду есть буквы шрифтом формул и нет ни одного слова из 3+ букв обычным шрифтом."""
    spans = [sp for ln in r.lines for sp in ln.spans]
    if not any(sp.math and re.search(r"[^\W\d_]", sp.text) for sp in spans):
        return False
    return not any(re.search(r"[^\W\d_]{3,}", sp.text) for sp in spans if not sp.math)


def _big_share(r: Row, size: float) -> float:
    """Доля букв ряда кеглем не меньше `size`. Крупное начало строки и дальше текст кеглем
    основного («Greswell’s Fasti … 4 vols. 8vo. £2 10s.» в каталоге издательства) — абзац
    с выделенным началом, а не заголовок; так же, как жирный — только вся строка жирная."""
    big = tot = 0
    for ln in r.lines:
        for sp in ln.spans:
            n = sum(c.isalpha() for c in sp.text)
            tot += n
            big += n if sp.size >= size - 0.05 else 0
    return big / tot if tot else 1.0


def _candidate(r: Row, rows: list[Row], k: int, page, ctx: Ctx, cont: bool = False) -> bool:
    """Ряд — строка заголовка. `cont` — продолжение заголовка с прошлой строки: может
    начинаться со строчной и кончаться запятой или дефисом."""
    t = r.text.strip()
    if not t or len(t) > 160:
        return False
    if r.size < ctx.body_size - 0.6:
        return False  # мельче текста: подписи, ссылки, сноски — не заголовки
    if t.startswith("©") or re.search(r"\b(ISBN|УДК|ББК|DOI|ISSN)\b|https?://|www\.|@", t, re.I):
        return False
    if _formula_row(r):
        return False  # «CB < DB.», «∡CAD.» — выключная формула капсом, не заголовок
    # ряд из нескольких кусков с большими пробелами — авторы в строку, ячейки таблицы
    ls = sorted(r.lines, key=lambda ln: ln.bbox[0])
    for a, b in zip(ls, ls[1:], strict=False):
        if b.bbox[0] - a.bbox[2] > 2 * r.size and not is_label(a.text):
            return False
    bigger = r.size >= ctx.body_size + 0.8 and _big_share(r, ctx.body_size + 0.8) >= 0.75
    if not (bigger or r.bold or (is_caps(t) and len(t) >= 4)):
        if not in_region(r.lines[0], page.layout, ("section-header", "title")):
            return False
    if not cont and (t[:1].islower() or re.search(r"[,;\-–—(]$", t)):
        return False
    if in_region(
        r.lines[0],
        page.layout,
        ("table", "picture", "formula", "caption", "page-header", "footnote"),
    ):
        return False
    for tb in page.tables:
        x0, y0, x1, y1 = tb["bbox"]
        if x0 - 2 <= r.x0 and r.x1 <= x1 + 2 and y0 - 2 <= r.lines[0].bbox[1] <= y1 + 2:
            return False
    if page.ocr:
        # скан: кегль приблизителен, жирного нет — только капс или номер, по центру
        if not (is_caps(t) or number_depth(t)):
            return False
    # один в своей колонке: рядом по горизонтали на той же высоте нет текста
    y0, y1 = r.lines[0].bbox[1], r.lines[0].bbox[3]
    for o in rows:
        if o is r:
            continue
        oy0, oy1 = o.lines[0].bbox[1], o.lines[0].bbox[3]
        if min(y1, oy1) - max(y0, oy0) > 0.5 * (y1 - y0):
            gap = max(o.x0 - r.x1, r.x0 - o.x1)
            if gap < max(6.0, 0.8 * r.size):
                return False
    return True


# --- поправки уровней над потоком -------------------------------------------------------


# «Experiment II.», «Theorem 3», «Опыт 5» — метка из слова и номера: сразу за ней (без
# текста между) заголовок с названием — один заголовок из двух строк
_NUM_LABEL = re.compile(r"^\s*[A-ZА-ЯЁ][a-zа-яё]+\s+(?:[IVXLCDM]+|\d+)[a-z]?\s*[.:]?\s*$")


def _unfinished(title: str) -> bool:
    t = title.rstrip()
    return (
        t.count("(") > t.count(")")
        or t.endswith(("-", "—", "–", ","))
        or bool(
            re.search(
                r"\s(?:и|в|во|на|с|со|к|ко|о|об|по|для|от|из|а|но|of|and|the|in|on|for|to|a)$", t
            )
        )
    )


def fix_levels(items: list, merge_title, typographic: bool = False) -> list:
    """`items` — элементы потока с полями kind/level/title (см. build.Item).

    1. «Глава 1» / «Часть I» / «1» отдельным заголовком, сразу за ним (без текста между)
       заголовок с названием — один заголовок из двух абзацев, уровень метки.
       При структуре по оформлению так же склеивается явно оборванная строка (незакрытая скобка,
       союз или перенос в конце), сразу за ней заголовок того же уровня
       («2. (КЪ ГЛАВѢ» + «I). ПИСЬМО…») и метка из слова и номера («Experiment II.» +
       «Electrification of a Conductor.»).
    2. Части без вложенных глав (закладки плоские, «Часть I» и «Глава 2» одного уровня) —
       главы до следующей части или приложений/библиографии уходят на уровень ниже.
    """
    out: list = []
    for it in items:
        if (
            it.kind == "heading"
            and out
            and out[-1].kind == "heading"
            and (
                (
                    len(out[-1].title) == 1
                    and is_label(merge_title(out[-1]))
                    and not is_label(merge_title(it))
                    and it.level >= out[-1].level
                )
                or (typographic and it.level == out[-1].level and _unfinished(merge_title(out[-1])))
                or (
                    typographic
                    and len(out[-1].title) == 1
                    and it.level >= out[-1].level
                    and _NUM_LABEL.match(merge_title(out[-1]))
                    and not _NUM_LABEL.match(merge_title(it))
                )
            )
        ):
            prev = out[-1]
            prev.title += it.title
            prev.sources += it.sources
            continue
        out.append(it)
    heads = [it for it in out if it.kind == "heading"]
    parts = [h for h in heads if _PART.match(merge_title(h))]
    chapters = [h for h in heads if _CHAPTER.match(merge_title(h))]
    if parts and chapters and min(h.level for h in chapters) <= min(h.level for h in parts):
        plevel = min(h.level for h in parts)
        inside = False
        shifted: set[int] = set()
        for h in heads:
            t = merge_title(h)
            if h.level == plevel and _PART.match(t):
                inside = True
                continue
            if h.level <= plevel and _BACK.match(t):
                inside = False
            if h.level <= plevel and not _CHAPTER.match(t) and not inside:
                continue
            if inside and h.level >= plevel and id(h) not in shifted:
                h.level += 1
                shifted.add(id(h))
    return out
