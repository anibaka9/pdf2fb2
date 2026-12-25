"""Этап 17, виды блоков: врезки, заметки и рубрики на полях, эпиграфы, стихи, письма.

Своё у каждой книги — несколько повторяющихся видов блоков. Роль решается один раз на
вид, а не на каждый блок:

1. **Код** группирует абзацы, набранные не как основной текст: гарнитура, кегль, отступ
   или колонка вне основной рамки (поля), заливка или линейки (`get_drawings`),
   повторяющаяся шапка («Упражнение 1.1 (решение…)»). Подряд идущие абзацы одной группы
   — один блок.
2. **Модель** (`[stages.blocks]`, один вызов, картинки страниц) получает каталог групп —
   по 1–2 образца (текст + вырезка страницы) — и называет роль каждой из фиксированного
   списка.
3. **Код** применяет роль ко всем блокам группы и собирает FB2: врезка и письмо — `cite`
   с жирной шапкой после прерванного абзаца (абзац, разрезанный врезкой, склеивается),
   заметка на полях — сноска, рубрика на полях — `subtitle`, эпиграф — `epigraph` (если
   блок стоит в начале раздела), стихи — `poem`. Текст и происхождение строк не меняются:
   абзацы только переезжают в другой элемент.

Проверки: блок не посреди абзаца (абзац до него не оборван так, что продолжение — сразу
после); границы блока совпадают с границами оформления (соседние строки другого вида).
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from pdf2fb2.build.headings import norm
from pdf2fb2.model.book import Cite, Epigraph, Inline, Note, NoteRef, Para, Poem, Styled, Text
from pdf2fb2.model.ir import Line

STAGE = "blocks"

# роли: имя -> что в FB2 (для запроса и отчёта)
ROLES = {
    "врезка": "cite с жирной шапкой после абзаца, который она прервала",
    "заметка на полях": "сноска к абзацу рядом",
    "рубрика на полях": "subtitle перед абзацем",
    "эпиграф": "epigraph в начале раздела",
    "стихи": "poem",
    "письмо": "cite (письмо, документ внутри текста)",
    "заголовок": "без изменений (заголовки решает другой этап)",
    "обычный текст": "без изменений",
}
MAX_GROUPS = 24
MANY_NOTES = 20  # «заметок на полях» больше — это рубрики
MIN_LINES = 3  # группа меньше (всего строк) — одиночка: её ловит рецензент, не этап 17
SAMPLE_CHARS = 350


# --- оформление строк ------------------------------------------------------------------


def family(font: str) -> str:
    f = re.sub(r"^[A-Z]{6}\+", "", font)
    f = re.split(r"[-,]", f)[0]
    return re.sub(r"(PS|MT|PSMT|Bold|Italic|Regular|It|Bd)+$", "", f).lower()


def dominant_family(lines: list[Line]) -> str:
    """Семейство шрифта, которым набрано больше всего знаков строк."""
    c: Counter[str] = Counter()
    for ln in lines:
        for s in ln.spans:
            if s.text.strip():
                c[family(s.font)] += len(s.text.strip())
    return c.most_common(1)[0][0] if c else ""


def _bold_start(lines: list[Line]) -> bool:
    sp = [s for s in lines[0].spans if s.text.strip()] if lines else []
    return bool(sp) and sp[0].bold


@dataclass
class Frame:
    """Основная рамка страницы: левые края колонок основного текста и правый край."""

    lefts: list[float]
    left: float
    right: float


@dataclass
class Box:
    rect: tuple[float, float, float, float]
    color: str


@dataclass
class PageArt:
    fills: list[Box] = field(default_factory=list)
    rules: list[tuple[float, float, float]] = field(default_factory=list)  # y, x0, x1


@dataclass
class Block:
    group: str  # ключ группы
    start: int  # индекс первого абзаца в потоке
    end: int  # индекс после последнего
    lines: list[Line]
    texts: list[str]  # текст абзацев
    header: str = ""  # вид шапки («упражнение # # (решение в конце главы)»)
    ruled: bool = False
    inside: bool = False  # до и после — абзацы основного текста
    under: bool = False  # сразу под заголовком (или под таким же блоком под заголовком)

    @property
    def page(self) -> int:
        return self.lines[0].page


@dataclass
class Group:
    key: str  # g1, g2…
    sig: tuple
    blocks: list[Block] = field(default_factory=list)
    features: list[str] = field(default_factory=list)
    role: str = ""  # что решила модель
    why: str = ""
    head: str = ""  # частая шапка блоков группы
    plain: bool = False  # основной шрифт и кегль, без заливки: отличается только отступом
    ruled: int = 0  # блоков с линейками сверху или снизу

    @property
    def lines(self) -> int:
        return sum(len(b.lines) for b in self.blocks)


@dataclass
class Result:
    called: bool = False
    groups: int = 0
    roles: dict[str, str] = field(default_factory=dict)  # g1 -> роль (с описанием группы)
    applied: Counter[str] = field(default_factory=Counter)  # роль -> блоков
    rejected: list[str] = field(default_factory=list)
    joined: int = 0  # абзацев, разрезанных блоком и склеенных
    mid_para: list[str] = field(default_factory=list)  # блок посреди абзаца
    borders: list[str] = field(default_factory=list)  # граница блока не там, где оформление
    cost: float = 0.0
    error: str = ""

    def summary(self) -> str:
        if not self.called:
            base = self.error or "без модели"
            return f"{base}: групп оформления {self.groups}, роли не назначены"
        done = ", ".join(f"{r} {n}" for r, n in self.applied.most_common()) or "ничего"
        return (
            f"групп оформления {self.groups}; применено: {done}; склеено разрезанных абзацев"
            f" {self.joined}; посреди абзаца {len(self.mid_para)}; границы не совпали"
            f" {len(self.borders)}; ${self.cost:.4f}"
        )


# --- рисунок страницы: заливки и линейки ------------------------------------------------


def page_art(pdf, pno: int, frame: Frame | None) -> PageArt:
    """Залитые прямоугольники не белого цвета и горизонтальные линейки на ширину
    полосы (или колонки). Рисунки — тоже заливки, но в них нет строк текста группы."""
    art = PageArt()
    if pdf is None:
        return art
    try:
        drawings = pdf[pno].get_drawings()
    except Exception:  # noqa: BLE001 — повреждённая страница: без рисунка
        return art
    width = (frame.right - frame.left) if frame else 200.0
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        x0, y0, x1, y1 = r.x0, r.y0, r.x1, r.y1
        w, h = x1 - x0, y1 - y0
        fill = d.get("fill")
        if h <= 3.5 and w >= 0.4 * width:
            art.rules.append(((y0 + y1) / 2, x0, x1))
            continue
        if fill and w * h >= 1500 and w >= 0.3 * width:
            if all(c >= 0.97 for c in fill[:3]) or all(c <= 0.03 for c in fill[:3]):
                continue
            color = "#" + "".join(f"{round(c * 255):02x}" for c in fill[:3])
            art.fills.append(Box((x0, y0, x1, y1), color))
    return art


# --- группы ----------------------------------------------------------------------------


def frames(lines_by_page: dict[int, list[Line]], body_fam: str, body: float) -> dict[int, Frame]:
    """Рамка основного текста каждой страницы по строкам основного шрифта и кегля."""
    out: dict[int, Frame] = {}
    for p, lines in lines_by_page.items():
        main = [
            ln
            for ln in lines
            if abs(ln.size - body) < 0.6
            and (not body_fam or dominant_family([ln]) == body_fam)
            and len(ln.text.strip()) > 20
        ]
        if len(main) < 3:
            continue
        lefts = Counter(round(ln.bbox[0]) for ln in main)
        cols = sorted(x for x, n in lefts.items() if n >= 3) or [lefts.most_common(1)[0][0]]
        rights = sorted(ln.bbox[2] for ln in main)
        right = rights[int(0.9 * (len(rights) - 1))]
        # левые края колонок: красная строка (+1–3 em) — не колонка; вторая колонка —
        # не ближе трети полосы
        merged: list[float] = []
        for x in cols:
            if not merged or x - merged[-1] > 0.3 * (right - cols[0]):
                merged.append(float(x))
        out[p] = Frame(merged, min(merged), right)
    return out


def _pos(lines: list[Line], fr: Frame | None, size: float) -> str:
    """Где абзац относительно рамки: поля, отступ от колонки или в полосе."""
    if fr is None:
        return ""
    # левое и правое поле — одно место: у чётных и нечётных страниц поля зеркальны
    if all(ln.bbox[2] < fr.left - 2 for ln in lines):
        return "на полях"
    if all(ln.bbox[0] > fr.right + 2 for ln in lines):
        return "на полях"
    rest = lines[1:] or lines  # первая строка — с красной строкой
    x = min(ln.bbox[0] for ln in rest)
    col = max((c for c in fr.lefts if c <= x + 2), default=fr.left)
    indent = x - col
    if indent >= max(1.2 * size, 10):
        return f"отступ {round(indent / 4) * 4:g}"
    return ""


def _fill_of(lines: list[Line], art: PageArt | None) -> str:
    if art is None or not art.fills:
        return ""
    hits: Counter[str] = Counter()
    for ln in lines:
        cx, cy = (ln.bbox[0] + ln.bbox[2]) / 2, (ln.bbox[1] + ln.bbox[3]) / 2
        for b in art.fills:
            x0, y0, x1, y1 = b.rect
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                hits[b.color] += 1
                break
    if hits:
        color, n = hits.most_common(1)[0]
        if n >= 0.6 * len(lines):
            return f"заливка {color}"
    return ""


def _ruled(lines: list[Line], art: PageArt | None) -> bool:
    if art is None or not art.rules or not lines:
        return False
    top = min(ln.bbox[1] for ln in lines if ln.page == lines[0].page)
    bottom = max(ln.bbox[3] for ln in lines if ln.page == lines[-1].page)
    above = any(top - 30 <= y <= top + 1 for y, _, _ in art.rules)
    below = any(bottom - 1 <= y <= bottom + 30 for y, _, _ in art.rules)
    return above or below


def header_shape(text: str) -> str:
    """Вид шапки блока без цифр: «Упражнение 2.3 (решение в конце главы)» →
    «упражнение # (решение в конце главы)»; шапка — первые слова до точки или 6 слов."""
    t = text.strip()
    m = re.match(r"^(.{3,80}?[.:!?])(\s|$)", t)
    head = m.group(1) if m else " ".join(t.split()[:6])
    return re.sub(r"\d+(?:[.,]\d+)*", "#", norm(head))


def _header_like(pi: ParaInfo) -> bool:
    return len(pi.lines) <= 2 and len(pi.text) <= 120 and (pi.subtitle or _bold_start(pi.lines))


@dataclass
class ParaInfo:
    """Абзац потока для группировки (индекс в списке элементов сборки)."""

    index: int
    lines: list[Line]
    text: str
    subtitle: bool = False
    bullet: bool = False
    scanned: bool = False


_PAGE_NO = re.compile(r"^\[?[0-9ivxlcdm]{1,5}\]?$", re.I)


def signature(
    pi: ParaInfo, body_fam: str, body: float, fr: Frame | None, art: PageArt | None
) -> tuple | None:
    """Оформление абзаца; None — основной текст. Сканы — только по положению (шрифта нет,
    кегль приблизителен)."""
    if _PAGE_NO.match(pi.text.strip()):
        return None  # номер страницы оригинала на полях («[204]») — не блок
    pos = _pos(pi.lines, fr, statistics.median(ln.size for ln in pi.lines))
    if pi.scanned:
        ys = sorted(ln.bbox[1] for ln in pi.lines)
        if any(b - a < 3 for a, b in zip(ys, ys[1:], strict=False)):
            return None  # строка, разбитая распознаванием на слова, — не блок
        if sum(len(ln.text.strip()) for ln in pi.lines) < 10 * len(pi.lines):
            return None
        # строки скана пляшут на 1–2 em (красная строка, разбивка слов) — блок только
        # при отступе от 2 em или на полях
        if pos == "на полях":
            return ("скан", pos)
        if pos.startswith("отступ") and float(pos.split()[1]) >= 2 * body:
            return ("скан", pos)
        return None
    fam = dominant_family(pi.lines)
    size = round(statistics.median(ln.size for ln in pi.lines) * 2) / 2
    fill = _fill_of(pi.lines, art)
    other_font = (fam != body_fam and bool(body_fam)) or abs(size - body) >= 0.4
    if pi.bullet and not other_font and not fill:
        return None  # список основным шрифтом — не блок
    if not other_font and not fill and not pos:
        return None
    return (fam, size, fill, pos)


def describe(sig: tuple, body_fam: str, body: float) -> list[str]:
    if sig[0] == "скан":
        return ["скан (шрифта нет)", sig[1] or "в полосе"]
    fam, size, fill, pos = sig
    out = [f"шрифт {fam} {size:g} (основной {body_fam} {body:g})"]
    out.append(pos or "в полосе текста")
    if fill:
        out.append(fill)
    return out


def _apart(a: ParaInfo, b: ParaInfo) -> bool:
    """Между абзацами пробел больше строки или другая страница."""
    x, y = a.lines[-1], b.lines[0]
    if x.page != y.page:
        return True
    h = max(x.bbox[3] - x.bbox[1], 1.0)
    return y.bbox[1] - x.bbox[3] > 0.8 * h


def find_groups(
    paras: list[ParaInfo],
    body_fam: str,
    body: float,
    frames_: dict[int, Frame],
    art: Callable[[int], PageArt | None],
    after_heading: frozenset[int] | set[int] = frozenset(),
) -> list[Group]:
    """Абзацы не основного оформления → блоки (подряд идущие абзацы одной гарнитуры,
    кегля и заливки; положение — по большинству строк) → группы по оформлению."""
    sigs: list[tuple | None] = []
    for pi in paras:
        p = pi.lines[0].page
        sigs.append(signature(pi, body_fam, body, frames_.get(p), art(p)))
    main = {pi.index for pi, sg in zip(paras, sigs, strict=True) if sg is None}
    blocks: list[Block] = []
    k = 0
    while k < len(paras):
        s = sigs[k]
        if s is None:
            k += 1
            continue
        run = [k]
        while k + 1 < len(paras) and sigs[k + 1] is not None:
            nx = sigs[k + 1]
            if paras[k + 1].index != paras[k].index + 1:
                break
            same = nx[:-1] == s[:-1]
            # шапка (одна короткая жирная строка) и тело той же гарнитуры и заливки, но
            # другого кегля: «Новичок в C?» PT Sans Bold 9 над телом PT Sans 8,5
            header = (
                len(run) == 1
                and s[0] != "скан"
                and nx[0] == s[0]
                and nx[2] == s[2]
                and _header_like(paras[k])
            )
            if not (same or header):
                break
            if s[-1] == "на полях" and _apart(paras[k], paras[k + 1]):
                break  # рубрики на полях: каждая своя, между ними — пробел
            if not same:
                s = nx  # после шапки блок продолжается оформлением тела
            k += 1
            run.append(k)
        k += 1
        lines = [ln for i in run for ln in paras[i].lines]
        weights: Counter[tuple] = Counter()
        for i in run:
            weights[sigs[i]] += len(paras[i].lines)
        key = weights.most_common(1)[0][0]
        first = paras[run[0]]
        b = Block(
            group="",
            start=first.index,
            end=paras[run[-1]].index + 1,
            lines=lines,
            texts=[paras[i].text for i in run],
        )
        if _bold_start(first.lines) or first.subtitle:
            b.header = header_shape(first.text)
        if key[0] == "скан" and len(lines) < 3:
            continue  # обрывок строки, разбитой распознаванием, — не блок
        b.ruled = _ruled(lines, art(lines[0].page))
        b.inside = b.start - 1 in main and b.end in main
        b.group = repr(key)
        blocks.append(b)
    for i, b in enumerate(blocks):
        prev = blocks[i - 1] if i else None
        b.under = b.start in after_heading or (
            prev is not None and prev.under and prev.end == b.start
        )
    by_key: dict[str, list[Block]] = {}
    for b in blocks:
        by_key.setdefault(b.group, []).append(b)
    groups: list[Group] = []
    for key, bs in by_key.items():
        if sum(len(b.lines) for b in bs) < MIN_LINES:
            continue
        g = Group("", eval(key), bs)  # noqa: S307 — ключ — repr нашего же кортежа
        g.features = describe(g.sig, body_fam, body)
        if g.sig[0] != "скан":
            fam, size, fill, _ = g.sig
            g.plain = not fill and (fam == body_fam or not body_fam) and abs(size - body) < 0.4
        heads = Counter(b.header for b in bs if b.header)
        if heads:
            h, n = heads.most_common(1)[0]
            if n >= max(3, 0.25 * len(bs)) or (n >= 2 and n >= 0.4 * len(bs)):
                g.features.append(f"шапка «{h}» у {n} из {len(bs)}")
                g.head = h
        ruled = g.ruled = sum(b.ruled for b in bs)
        if ruled >= max(1, 0.5 * len(bs)):
            g.features.append(f"линейки сверху или снизу у {ruled} из {len(bs)}")
        under = sum(b.under for b in bs)
        if under:
            g.features.append(f"сразу под заголовком у {under} из {len(bs)}")
        inside = sum(b.inside for b in bs)
        if inside:
            g.features.append(f"между абзацами основного текста у {inside} из {len(bs)}")
        groups.append(g)
    groups.sort(key=lambda g: -g.lines)
    groups = groups[:MAX_GROUPS]
    groups.sort(key=lambda g: (g.blocks[0].page, g.blocks[0].start))
    for i, g in enumerate(groups, 1):
        g.key = f"g{i}"
        for b in g.blocks:
            b.group = g.key
    return groups


# --- запрос модели ---------------------------------------------------------------------

SYSTEM = """Ты — редактор вёрстки, переносящий книгу из PDF в FB2. Код нашёл в книге группы
блоков, набранных не как основной текст (другой шрифт или кегль, отступ, поля, заливка,
линейки). Для каждой группы назови роль из фиксированного списка. Текст не переписывай."""

PROMPT = """Книга: {title}. Язык: {lang}. Основной текст: {body}.

Роли (выбери одну на группу):
{roles}

Подсказки: врезка — рамка, заливка или линейки, своя шапка («Упражнение 1.1», «Пример»,
«Think like a philosopher»), отдельная от хода текста вставка, пояснение мелким шрифтом
посреди текста; заметка на полях — редкое примечание к месту текста на полях страницы;
рубрика на полях — краткий пересказ абзаца на полях: назывные фразы против многих абзацев
книги; эпиграф — цитата (проза или стихи) с подписью сразу под заголовком главы или
раздела, см. примету «сразу под заголовком»; стихи — короткие строки стихотворения;
письмо — письмо, записка, документ внутри повествования; заголовок — заголовки и
подзаголовки разделов («Решение упражнения 2.1», «Глава 3»). Обычный текст — всё, что
не блок: списки, подписи к рисункам, таблицам и листингам («Рис. 2», «Листинг 3.1»,
«Таблица 4»), код программ, номера страниц оригинала на полях («[204]»), сноски, таблицы,
формулы. Шапка вида «Листинг N» или «Рис. N» — подпись, а не врезка.

Группы (у каждой — приметы, число блоков и образцы: текст и картинки их страниц; картинки
идут в том же порядке, что образцы, подписаны «g<N>-<k>»):
{groups}

Ответ — JSON: {{"groups": [{{"group": "g1", "role": "врезка", "why": "кратко"}}, ...]}}"""


def _sample_text(b: Block) -> str:
    t = " / ".join(x.strip() for x in b.texts)
    return t[:SAMPLE_CHARS] + ("…" if len(t) > SAMPLE_CHARS else "")


def samples(g: Group) -> list[Block]:
    """1–2 образца из разных частей книги."""
    bs = g.blocks
    if len(bs) == 1:
        return bs[:1]
    # самый длинный из первой и из второй половины: короткий образец («[204]», «1.»)
    # не показывает, что это за блоки
    # не из начала книги (аннотация, выходные данные), если есть из чего выбрать
    last = max(b.page for b in bs)
    body = [b for b in bs if b.page >= 0.05 * last]
    if len(body) >= 2:
        bs = body
    half = len(bs) // 2

    def size(b: Block) -> int:
        return min(sum(len(t) for t in b.texts), SAMPLE_CHARS)

    return [max(bs[:half], key=size), max(bs[half:], key=size)]


def render_groups(groups: list[Group]) -> str:
    out = []
    for g in groups:
        pages = sorted({b.page + 1 for b in g.blocks})
        pages_s = ", ".join(map(str, pages[:8])) + (" …" if len(pages) > 8 else "")
        out.append(
            f"{g.key}: {'; '.join(g.features)}; блоков {len(g.blocks)}, строк {g.lines};"
            f" стр. {pages_s}"
        )
        for k, b in enumerate(samples(g), 1):
            out.append(f"  образец {g.key}-{k} (стр. {b.page + 1}): {_sample_text(b)}")
    return "\n".join(out)


def crop(pdf, b: Block, dpi: int = 72) -> bytes | None:
    """Вырезка страницы вокруг блока (с полями контекста) — PNG."""
    import pymupdf

    if pdf is None:
        return None
    page = pdf[b.page]
    same = [ln for ln in b.lines if ln.page == b.page]
    y0 = max(0, min(ln.bbox[1] for ln in same) - 60)
    y1 = min(page.rect.height, max(ln.bbox[3] for ln in same) + 60)
    clip = pymupdf.Rect(0, y0, page.rect.width, y1)
    if clip.height < 1:  # строки за краем страницы (кривой PDF) — образец без картинки
        return None
    return page.get_pixmap(dpi=dpi, clip=clip).tobytes("png")


def ask(client, groups: list[Group], pdf, title: str, lang: str, body: str) -> tuple[dict, float]:
    from pdf2fb2.llm.client import LLMError

    images: list[bytes] = []
    for g in groups:
        for b in samples(g):
            img = crop(pdf, b)
            if img:
                images.append(img)
    prompt = PROMPT.format(
        title=title,
        lang=lang,
        body=body,
        roles="\n".join(f"- {r} → {d}" for r, d in ROLES.items()),
        groups=render_groups(groups),
    )
    r = client.chat(STAGE, prompt, system=SYSTEM, images=images or None)
    try:
        data = r.json()
    except ValueError as e:
        raise LLMError(f"ответ не JSON: {r.text[:200]}") from e
    if not isinstance(data, dict):
        raise LLMError(f"ответ не объект: {r.text[:200]}")
    return data, r.cost


# подпись рисунка, таблицы, листинга — не блок, какую бы роль ни назвала модель
_CAPTION = re.compile(r"^(рис|рисунок|листинг|таблица|табл|figure|fig|table|listing)\b", re.I)
BLOCK_ROLES = ("врезка", "письмо", "заметка на полях", "эпиграф", "стихи", "рубрика на полях")


def is_caption(header: str) -> bool:
    return bool(_CAPTION.match(header.strip()))


def roles_from(data: dict, groups: list[Group], res: Result) -> None:
    by = {g.key: g for g in groups}
    items = data.get("groups") or []
    for x in items if isinstance(items, list) else []:
        if not isinstance(x, dict):
            continue
        g = by.get(str(x.get("group", "")))
        role = str(x.get("role") or "").strip().lower()
        if g is None:
            res.rejected.append(f"роль для {x.get('group')!r}: такой группы нет")
            continue
        if role not in ROLES:
            res.rejected.append(f"{g.key}: роль «{role}» не из списка")
            continue
        why = ""
        if role in BLOCK_ROLES and is_caption(g.head):
            why = f"у группы шапка подписи «{g.head}»"
        elif role in ("заметка на полях", "рубрика на полях") and g.sig[-1] != "на полях":
            why = "группа не на полях"
        elif (
            role in ("врезка", "письмо")
            and g.plain
            and not g.head
            and g.ruled < 0.5 * len(g.blocks)
        ):
            # «Случай 3. Пусть m = 4.», «(а) n = 3, 4.» — строки с отступом, а не врезка
            why = "основной шрифт, только отступ: нет рамки, заливки, линеек или шапки"
        elif role == "эпиграф" and sum(b.under for b in g.blocks) < 0.5 * len(g.blocks):
            n = sum(b.under for b in g.blocks)
            why = f"под заголовком только {n} из {len(g.blocks)} блоков"
        if why:
            res.rejected.append(f"{g.key}: «{role}» отклонена — {why}; оставлен текстом")
            role = "обычный текст"
        elif role == "заметка на полях" and len(g.blocks) >= MANY_NOTES:
            # заметка на полях — редкое примечание; сотни блоков на полях против абзацев —
            # рубрики-пересказы (Golden Bough, Dent): от прогона к прогону модель называет
            # их то так, то так, а код держится одного
            res.rejected.append(
                f"{g.key}: «заметка на полях» → «рубрика на полях»: блоков {len(g.blocks)},"
                f" заметки так часто не бывают"
            )
            role = "рубрика на полях"
        g.role, g.why = role, str(x.get("why") or "").strip()
        res.roles[g.key] = f"{role} — {'; '.join(g.features[:2])}, блоков {len(g.blocks)}"


# --- применение ------------------------------------------------------------------------


def strong_header(p: Para) -> Para:
    """Шапка врезки жирной; если она уже жирная целиком — как есть."""
    if len(p.inlines) == 1 and isinstance(p.inlines[0], Styled) and p.inlines[0].style == "strong":
        return p
    return Para([Styled("strong", list(p.inlines))], p.sources)


def last_text(inlines: list[Inline]) -> str:
    from pdf2fb2.model.book import plain

    return plain(inlines).rstrip()


_INDEX_LINE = re.compile(r"(\.\s*){3,}|\d+[.,:]\d+[,;]?\s*$|\s\d{1,4}[,;]?\s*$")


def verse_like(lines: list[Line]) -> bool:
    """Блок похож на стихи: не меньше двух строк на разной высоте, правый край рваный (у
    прозы строки, кроме последней, доходят до края), и это не записи указателя или оглавления
    («Зеллиг Заббетаи 3.65,», «Глава 2 . . . 41»)."""
    if len(lines) < 2:
        return False
    # строка, разбитая PDF на слова на одной высоте («Александр» / «Николаевич»), — не стихи
    rows = {(ln.page, round(ln.bbox[3] / 2)) for ln in lines}
    if len(rows) < 2 or len(rows) < 0.9 * len(lines):
        return False
    index = sum(bool(_INDEX_LINE.search(ln.text.rstrip())) for ln in lines)
    if index * 3 >= len(lines):
        return False
    right = max(ln.bbox[2] for ln in lines)
    em = max(statistics.median(ln.size for ln in lines), 6.0)
    full = sum(right - ln.bbox[2] < 1.0 * em for ln in lines[:-1])
    return full <= 0.5 * (len(lines) - 1)


def broken(inlines: list[Inline]) -> bool:
    """Абзац оборван посреди предложения: кончается буквой, запятой, дефисом."""
    t = last_text(inlines)
    return bool(t) and (t[-1].isalpha() or t[-1] in ",-–(")


def continues(inlines: list[Inline]) -> bool:
    from pdf2fb2.model.book import plain

    t = plain(inlines).lstrip()
    return bool(t) and t[0].islower()


def note_ref(nid: str, label: str) -> NoteRef:
    return NoteRef(nid, label)


def classify(client, groups: list[Group], pdf, title: str, lang: str, body: str) -> Result:
    """Роли групп от модели; без модели или при отказе — роли не ставятся (книга
    собирается как раньше, в отчёте — замечание)."""
    from pdf2fb2.llm.client import BudgetExceeded, LLMError

    res = Result(groups=len(groups))
    if client is None:
        return res
    try:
        data, res.cost = ask(client, groups, pdf, title, lang, body)
    except (BudgetExceeded, LLMError) as e:
        res.error = f"не выполнен: {e}"
        return res
    res.called = True
    roles_from(data, groups, res)
    return res


CHECK = "виды блоков"


def check(res: Result):
    """Строка отчёта: роли групп, что применено; блок посреди абзаца; границы блока."""
    from pdf2fb2.checks.report import OK, WARN, Check

    numbers = {
        "groups": res.groups,
        "called": res.called,
        "applied": dict(res.applied),
        "joined": res.joined,
        "mid_para": len(res.mid_para),
        "borders": len(res.borders),
        "rejected": len(res.rejected),
    }
    details = (
        [f"посреди абзаца: {x}" for x in res.mid_para]
        + [f"граница: {x}" for x in res.borders]
        + [f"отклонено: {x}" for x in res.rejected]
        + [f"{k}: {v}" for k, v in res.roles.items()]
    )
    status = OK
    if res.mid_para or res.borders or (not res.called and res.groups):
        status = WARN
    return Check(CHECK, status, res.summary(), details, numbers)


__all__ = [
    "Block",
    "Cite",
    "Epigraph",
    "Group",
    "Note",
    "ParaInfo",
    "Poem",
    "Result",
    "Text",
    "find_groups",
]
