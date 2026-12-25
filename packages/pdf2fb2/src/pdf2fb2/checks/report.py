"""Этап 4: проверки полноты. Книга без зелёного отчёта не считается готовой.

Проверки сравнивают модель книги (`book.Book`) с IR источника (`extract.Doc`):

- происхождение — каждая невыброшенная строка PDF попала в книгу ровно один раз;
- покрытие — слова каждой страницы есть в тексте книги (переносы учитываются);
- лишнее — слова книги, которых нет в источнике (выдумки модели);
- оглавление — пункты закладок есть среди заголовков книги, в том же порядке;
- сноски — у каждой ссылки есть сноска и у каждой сноски есть ссылка;
- колонтитулы — их текст не просочился абзацами в книгу;
- формат — XSD FictionBook и внутренние ссылки.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pdf2fb2.model.book import (
    Book,
    Cite,
    EmptyLine,
    Image,
    Inline,
    Link,
    NoteRef,
    Para,
    Poem,
    Section,
    Styled,
    Table,
    inline_text,
    plain,
)
from pdf2fb2.model.ir import DROPPED, HEADER, Doc, Line
from pdf2fb2.text import norm_key, words

OK, WARN, FAIL = "ok", "warn", "fail"
_RANK = {OK: 0, WARN: 1, FAIL: 2}

# Проверки-мнения: в отчёте отдельными разделами, на итог книги не влияют (решение человека
# 2026-12-23): ✅ значит «код проверил, всё на месте», и мнение модели этого не меняет.
# Строка судьи (`stages/judge.py`, решение 0064) стоит в шапке рядом с итогом — чтобы голый ✅
# не обманывал, — но итог тоже не меняет.
ADVISORY = {"рецензент", "судья"}


def verdict(checks: list[Check]) -> str:
    """Итог книги — худший статус проверок кода; проверки-мнения не считаются."""
    return max(
        (c.status for c in checks if c.name not in ADVISORY), key=_RANK.__getitem__, default=OK
    )


PAGE_WARN = 0.99  # покрытие страницы ниже — замечание
PAGE_FAIL = 0.90  # ниже — провал
TOTAL_FAIL = 0.98  # покрытие всей книги ниже — провал
EXTRA_WARN = 0.01  # доля слов книги, которых нет в источнике


VERDICT = {
    OK: "все проверки пройдены",
    WARN: "есть замечания — книга читается, но стоит посмотреть отмеченное",
    FAIL: "книга неполная или испорчена",
}
LEGEND = (
    "Проверки делает код, без моделей: сравнивает FB2 с текстом PDF."
    " ✅ — пройдено, ⚠️ — замечание (с номерами страниц), ❌ — провал."
)

# Одна строка к каждой проверке: что сверяется и что значит замечание.
EXPLAIN = {
    "текстовый слой": "Есть ли в PDF настоящий текст; если нет (скан, шрифты без Unicode),"
    " текст берётся распознаванием.",
    "распознавание": "Скан читали tesseract и модель; доля слов, на которых они сошлись,"
    " — мера уверенности в тексте этих страниц.",
    "происхождение": "Каждая строка PDF попала в книгу ровно один раз; выброшенное"
    " (колонтитулы, номера страниц) перечислено по правилам.",
    "покрытие слов": "Слова каждой страницы PDF найдены в книге; страница ниже 99% —"
    " там мог потеряться текст.",
    "лишний текст": "Слова книги, которых нет в PDF: выдумки модели или мусор сборки.",
    "форма абзацев": "Абзацы не обрываются посреди предложения и не кончаются переносом;"
    " много таких — строки склеены неверно (колонки, вёрстка).",
    "структура": "Откуда взяты главы (закладки PDF, печатное оглавление или оформление) и все"
    " ли пункты источника (с правками модели: плюс добавленные, минус снятые) стали"
    " заголовками в том же порядке; подозрительные заголовки"
    " (обрывки, пустые разделы, одна глава на всю книгу). Скелет — в конце отчёта.",
    "сноски": "У каждой ссылки на сноску есть сноска и наоборот; непарные часто —"
    " дефект самого PDF.",
    "колонтитулы": "Повторяющиеся строки верха и низа страниц не попали в текст абзацами.",
    "сверка с картинкой": "Свидетель: 12–16 страниц заново распознаны tesseract с картинки и"
    " сверены по словам с книгой в обе стороны. Ловит чужой плохой OCR-слой, текст картинкой,"
    " не попавший в книгу, и невидимый текст. Страницы, распознанные нашим OCR, не сверяются"
    " (там свидетель не независим).",
    "колонтитулы без разметки": "Свидетель: строки, повторяющиеся особняком у края многих"
    " страниц, найдены заново по всем строкам PDF, без решений извлечения, — и сколько их"
    " попало в текст книги.",
    "символы": "Свидетель: прямо в тексте книги — символы, которые читалка покажет квадратиком"
    " или «�» (частного использования, управляющие, U+FFFD, комбинирующие без буквы), и знаки"
    " диакритики отдельно от буквы («f¨ur»).",
    "обрывки": "Свидетель: доля абзацев, которые не абзацы, — короткие куски (формулы, надписи"
    " рисунков, слова) и строки страницы, ставшие абзацами; считаются все длины, в отличие от"
    " «формы абзацев».",
    "заголовки: модель": "Модель видела скелет книги и кандидатов в заголовки (выделенные"
    " строки, которых нет в источнике глав) и поправила скелет; код принял только правки,"
    " проверяемые по строкам PDF. Добавленные и снятые заголовки «структура» учитывает.",
    "виды блоков": "Код сгруппировал абзацы, набранные не как основной текст (шрифт, кегль,"
    " отступ, поля, заливка, линейки), модель по образцам назвала роль каждой группы;"
    " врезки и письма — цитаты (cite), эпиграфы, стихи, рубрики и заметки на полях. Замечания:"
    " блок посреди абзаца, граница блока не там, где меняется оформление.",
    "выброшено этапами": "Что убрано после разбора и почему (например, печатное оглавление"
    " заменено навигацией FB2).",
    "правила сборки": "Сколько раз сработало каждое правило: склейки, переносы, сноски,"
    " рисунки — для сведения.",
    "модели": "Модели недоступны: книга собрана только правилами, без вычитки и профиля.",
    "профиль": "Название, авторы, год, жанр, аннотация — от модели; то, чего нет в тексте"
    " книги, отклонено.",
    "вычитка": "Спорные склейки и переносы: что решили правила, что модель (узкие вопросы"
    " «склеить?», «дефис настоящий?»), правки применял код; почём.",
    "рецензент": "Модель прочла скелет, начала и концы глав и выборку страниц (текст книги"
    " рядом с картинкой PDF) и написала замечания читателя. Это мнение модели, а не проверка:"
    " замечание бывает ложным, а их отсутствие ничего не гарантирует. Страницы и цитаты"
    " замечаний сверены с PDF, непроверяемые отброшены.",
    "судья": "Модель смотрела на выборку страниц (картинка страницы PDF рядом с текстом книги"
    " с неё) и искала только разрывы абзацев: абзац оборван посреди фразы, обрывки, абзац"
    " разрезан по предложениям — в этом судья ошибается редко (точность ≈0.85). Цитаты"
    " находок сверены с текстом. Остальные беды судья здесь не ищет.",
    "переделка": "Таблицы, где ячейки рвут слова и фразы (так решил код или рецензент),"
    " модель заново разложила по рядам и ячейкам по картинке, ссылаясь на строки PDF; код"
    " принял только кандидата из тех же строк, без налезающих ячеек и с меньшим числом"
    " разрывов, иначе таблица осталась прежней.",
    "формат FB2": "Файл проходит схему FictionBook 2 и все внутренние ссылки ведут"
    " куда надо — читалка его откроет.",
}

OUTLINE_NOTE = (
    "Заголовки без текста: отступ — вложенность, в скобках — страница PDF и объём раздела."
    " Стройная книга — ровные главы без обрывков и мусора."
)

REVIEW_NOTE = (
    "Мнение модели, а не гарантия: она смотрела на скелет и выборку страниц, как читатель."
    " Страница и цитата каждого замечания есть в PDF, но само замечание может быть ложным."
    " На итог отчёта (✅/⚠️/❌) рецензент не влияет: итог — только проверки кода."
)

JUDGE_NOTE = (
    "Мнение модели по выборке страниц, а не проверка. Находке разрыва верить можно чаще,"
    " чем нет; «разрывов нет» на выборке не значит, что их нет в книге. На итог отчёта"
    " (✅/⚠️/❌) судья не влияет — его строка стоит рядом с итогом в шапке."
)

# То, что отчёт не ловит: зелёный отчёт не гарантирует этого.
NOT_CHECKED = [
    "**Порядок чтения.** Покрытие считает слова, а не их порядок: перепутанные колонки"
    " или абзацы, переехавшие на другое место, отчёт не заметит.",
    "**Формулы.** Выключные формулы вставлены картинкой из PDF и не сверяются; формулы"
    " в строке остаются текстом и могут быть искажены.",
    "**Таблицы.** Текст ячеек учтён в покрытии, но строки и столбцы с PDF не сверяются;"
    " «переделка» чинит только таблицы с явными разрывами слов и фраз.",
    "**Уровни заголовков.** «Структура» сверяет наличие и порядок, но не вложенность;"
    " заголовки, найденные по оформлению, сверять не с чем — только скелет на глаз.",
    "**Точность OCR.** Для сканов эталона нет: покрытие сравнивает книгу с тем же"
    " распознанным текстом, а «распознавание» — лишь согласие двух распознаваний."
    " «Сверка с картинкой» видит плохой чужой слой, но страницы нашего OCR не сверяет и"
    " смотрит только выборку страниц.",
    "**Оформление.** Курсив, жирный, рисунки и их подписи — на глаз.",
]


@dataclass
class Check:
    name: str
    status: str
    summary: str
    details: list[str] = field(default_factory=list)
    # те же цифры для машины (`pdf2fb2-lab bench`): в отчёт не выводятся
    numbers: dict = field(default_factory=dict)


@dataclass
class Report:
    status: str
    checks: list[Check]
    metrics: dict = field(default_factory=dict)
    outline: str = ""  # скелет книги (outline.render)
    review: list[str] = field(default_factory=list)  # замечания рецензента (review.py)
    judge: str = ""  # строка судьи для шапки (`stages/judge.py`); пусто — судьи не было

    def add(self, check: Check, review: list[str] | None = None) -> None:
        """Проверка после основных (рецензент): перед «форматом FB2»; итог — заново, без
        проверок-мнений (`ADVISORY`)."""
        at = next((i for i, c in enumerate(self.checks) if c.name == "формат FB2"), None)
        self.checks.insert(len(self.checks) if at is None else at, check)
        self.review += review or []
        self.status = verdict(self.checks)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")
        path.with_suffix(".md").write_text(self.markdown(), encoding="utf-8")

    def markdown(self, max_details: int = 15) -> str:
        mark = {OK: "✅", WARN: "⚠️", FAIL: "❌"}
        head = f"# Отчёт проверок: {mark[self.status]} {VERDICT[self.status]}"
        if self.judge:
            head += f" · {self.judge}"
        out = [head, "", LEGEND, ""]

        def item(c: Check, icon: str) -> None:
            line = f"- {icon} **{c.name}** — {c.summary}"
            if c.name in EXPLAIN:  # два пробела — перенос строки в Markdown
                line += f"  \n  _{EXPLAIN[c.name]}_"
            out.append(line)
            for d in c.details[:max_details]:
                out.append(f"  - {d}")
            if len(c.details) > max_details:
                out.append(f"  - … ещё {len(c.details) - max_details}")

        for c in self.checks:
            if c.name not in ADVISORY:
                item(c, mark[c.status])
        review = [c for c in self.checks if c.name == "рецензент"]
        if review:
            out += ["", "## Замечания рецензента", "", REVIEW_NOTE, ""]
            for c in review:
                item(c, "💬")
            out += [f"- {x}" for x in self.review]
        judge = [c for c in self.checks if c.name == "судья"]
        if judge:
            out += ["", "## Судья: разрывы абзацев", "", JUDGE_NOTE, ""]
            for c in judge:
                item(c, "🔎")
        if self.outline:
            out += ["", "## Скелет книги", "", OUTLINE_NOTE, "", self.outline]
        out += ["", "## Чего отчёт не проверяет", ""]
        out += [f"- {x}" for x in NOT_CHECKED]
        return "\n".join(out) + "\n"


# --- обход книги -------------------------------------------------------------------


@dataclass
class Piece:
    """Кусок книги с текстом и происхождением."""

    kind: str  # title, para, note, image, table, cite, poem, empty
    text: str
    sources: list[str]
    mark_end: bool = False  # кончается надстрочной цифрой после буквы: «…второй²»
    sup_marks: int = 0  # надстрочных цифр после слова, не ставших ссылкой на сноску
    last: bool = False  # последний абзац блока (строка стихов, кончающая стихотворение)
    first: bool = False  # первый абзац блока (шапка врезки)


_MARK = re.compile(r"\d{1,3}")
_FUNCS = frozenset(
    "sin cos tan tg cot ctg sec csc sinh cosh tanh coth arcsin arccos arctan arctg log lg"
    " exp lim max min sup inf det deg dim ker mod".split()
)


def _sup_marks(inlines: list[Inline]) -> tuple[int, bool]:
    """Надстрочные цифры сразу после слова («Успенского¹», ««Коммуниста»¹»), которые не
    стали ссылкой на сноску: (сколько, кончается ли ими абзац). Одна буква перед цифрой —
    степень («x²»), не метка."""
    flat: list[tuple[str, bool]] = []

    def walk(xs: list[Inline], sup: bool) -> None:
        for x in xs:
            match x:
                case NoteRef():
                    flat.append(("\x00", False))  # ссылка разрывает «слово + метка»
                case Styled(style=st, children=c):
                    walk(c, sup or st == "sup")
                case Link(children=c):
                    walk(c, sup)
                case _:
                    flat.append((plain([x]), sup))

    walk(inlines, False)
    n, end, before = 0, False, ""
    for i, (t, sup) in enumerate(flat):
        if sup and _MARK.fullmatch(t.strip()):
            # слово от трёх букв (возможно, с кавычкой): «πr³», «(5x−5)²» — степени,
            # «sin² x», «log₂» — функции
            m = re.search(r"(?:^|[\s(«“\"])([^\W\d_]{3,})[»”\")]?$", before)
            if m and m.group(1).lower() not in _FUNCS:
                n += 1
                rest = "".join(x for x, _ in flat[i + 1 :]).strip()
                end = not rest
        before = (before + t)[-40:]
    return n, end


def _paras(kind: str, paras: list[Para]) -> Iterator[Piece]:
    for i, p in enumerate(paras):
        n, end = _sup_marks(p.inlines)
        last = i == len(paras) - 1
        yield Piece(kind, inline_text(p.inlines), list(p.sources), end, n, last, i == 0)


def _blocks(kind: str, blocks) -> Iterator[Piece]:
    for b in blocks:
        match b:
            case Section():
                yield from section_pieces(b)
            case Para():
                code = (
                    len(b.inlines) == 1
                    and isinstance(b.inlines[0], Styled)
                    and (b.inlines[0].style == "code")
                )
                k = "subtitle" if b.subtitle else ("code" if code and kind == "para" else kind)
                n, end = _sup_marks(b.inlines)
                yield Piece(k, inline_text(b.inlines), b.sources, end, n)
            case EmptyLine():
                yield Piece("empty", "", b.sources)
            case Image():
                yield Piece("formula" if b.formula else "image", b.title, b.sources)
            case Table():
                text = " ".join(inline_text(c.inlines) for row in b.rows for c in row)
                # строки — по ячейкам, как в тексте: перенос слова внутри ячейки склеен, и
                # покрытие должно видеть «представле-|ние» подряд, а не через соседнюю ячейку
                cells = [i for row in b.rows for c in row for i in c.sources]
                same = len(cells) == len(b.sources) and set(cells) == set(b.sources)
                yield Piece("table", text, cells if same else b.sources)
            case Cite():
                yield Piece("cite", "", b.sources)
                yield from _paras("cite", b.paras + b.author)
            case Poem():
                yield Piece("poem", "", b.sources)
                yield from _paras("poem", b.title + [p for st in b.stanzas for p in st])


def section_pieces(s: Section) -> Iterator[Piece]:
    """Куски раздела по порядку: заголовок, эпиграфы, содержимое, вложенные разделы."""
    yield from _paras("title", s.title)
    for ep in s.epigraphs:
        yield Piece("epigraph", "", ep.sources)
        yield from _paras("epigraph", ep.texts())
    yield from _blocks("para", s.content)


def pieces(book: Book) -> Iterator[Piece]:
    for s in book.sections:
        yield from section_pieces(s)
    for n in book.notes:
        yield from _blocks("note", n.content)


def note_refs(book: Book) -> list[str]:
    out: list[str] = []

    def inl(xs: list[Inline]) -> None:
        for x in xs:
            match x:
                case NoteRef(note_id=i):
                    out.append(i)
                case Styled(children=c) | Link(children=c):
                    inl(c)

    def blocks(bs) -> None:
        for b in bs:
            match b:
                case Section():
                    sec(b)
                case Para():
                    inl(b.inlines)
                case Table():
                    for row in b.rows:
                        for c in row:
                            inl(c.inlines)
                case Cite() | Poem():
                    for p in (
                        b.paras + b.author
                        if isinstance(b, Cite)
                        else [p for st in b.stanzas for p in st]
                    ):
                        inl(p.inlines)

    def sec(s: Section) -> None:
        for p in s.title:
            inl(p.inlines)
        for ep in s.epigraphs:
            for p in ep.texts():
                inl(p.inlines)
        blocks(s.content)

    for s in book.sections:
        sec(s)
    for n in book.notes:  # сноски на сноски бывают
        blocks(n.content)
    return out


# --- слова -----------------------------------------------------------------------------

_HYPHENS = "-\u2010\u2011\u00ad\u00ac"  # и «¬» FineReader


_OPTIONAL = "\x00"


def _optional_labels(text: str) -> tuple[str, list[str]]:
    """Вынуть из текста надстрочные метки (помечены \x00): их слова необязательны —
    маркер сноски в книге становится ссылкой (без текста), а степень x² остаётся <sup>."""
    labels = re.findall(r"\x00(\S+)", text)
    return re.sub(r"\x00\S+", " ", text), [w for lb in labels for w in words(lb)]


_LABEL = re.compile(r"^\s*(\d{1,3}|[*∗]{1,3}|[†‡§])\s*$")


def _line_text(ln: Line) -> str:
    """Текст строки для сверки: надстрочные метки сносок выкинуты (в книге это ссылки),
    прочий надстрочный текст отделён пробелами (в книге он в <sup>). Метка сноски отдельной
    строкой («2» левее текста сноски) уходит в заголовок сноски — тоже необязательна."""
    if _LABEL.match(ln.text):
        return f" \x00{ln.text.strip()} "
    out: list[str] = []
    for s in ln.spans:
        # знак переноса «¬» мелким span — не надстрочный (сборка тоже так считает)
        sup = (bool(s.flags & 1) or s.size < 0.8 * ln.size) and s.text.strip() != "\u00ac"
        if sup and _LABEL.match(s.text):
            out.append(f" \x00{s.text.strip()} ")  # метка: в книге ссылка или <sup>
        elif sup:
            out.append(f" {s.text} ")
        else:
            out.append(s.text)
    return "".join(out)


def _line_tokens(lines: list[Line]) -> list[tuple[int, list[str]]]:
    """Слова подряд идущих строк: (страница, варианты). Перенос в конце строки даёт два
    варианта: слитный «вообще» и раздельный «по|видимому» (если в книге дефис сохранён)."""
    out: list[tuple[int, list[str]]] = []
    carry: tuple[int, str] | None = None
    for ln in lines:
        text, opt = _optional_labels(_line_text(ln))
        text = text.rstrip()
        out.extend((ln.page, [_OPTIONAL + w]) for w in opt)
        ws = words(text)
        if carry is not None and ws:
            out.append((carry[0], [carry[1] + ws[0], f"{carry[1]}|{ws[0]}"]))
            ws = ws[1:]
            carry = None
        elif carry is not None:
            out.append((carry[0], [carry[1]]))
            carry = None
        if ws and text and text[-1] in _HYPHENS and len(text) > 1 and text[-2].isalpha():
            carry = (ln.page, ws.pop())
        out.extend((ln.page, [w]) for w in ws)
    if carry is not None:
        out.append((carry[0], [carry[1]]))
    return out


def _take(pool: Counter[str], options: list[str]) -> bool:
    for opt in options:
        parts = opt.split("|")
        need = Counter(parts)
        if all(pool[w] >= c for w, c in need.items()):
            pool.subtract(need)
            return True
    return False


# --- проверки ----------------------------------------------------------------------------


def check_provenance(doc: Doc, book: Book, extra_dropped: dict[str, str]) -> Check:
    seen: Counter[str] = Counter()
    for p in pieces(book):
        seen.update(p.sources)
    expected = [ln.id for ln in doc.lines if ln.role not in DROPPED and ln.id not in extra_dropped]
    exp_set = set(expected)
    by_id = {ln.id: ln for ln in doc.lines}
    missing = [i for i in expected if seen[i] == 0]
    dup = [i for i in expected if seen[i] > 1]
    unknown = [i for i in seen if i not in exp_set and i in by_id]
    bogus = [i for i in seen if i not in by_id and not i.startswith("img:")]
    details = [f"нет в книге: {i} «{by_id[i].text.strip()[:70]}»" for i in missing]
    details += [f"дважды ({seen[i]}): {i} «{by_id[i].text.strip()[:70]}»" for i in dup]
    details += [f"выброшенная строка в книге: {i} «{by_id[i].text.strip()[:70]}»" for i in unknown]
    details += [f"неизвестный источник: {i}" for i in bogus]
    status = FAIL if missing or dup or bogus else (WARN if unknown else OK)
    summary = (
        f"{len(expected) - len(missing)}/{len(expected)} строк на месте"
        f", пропущено {len(missing)}, задвоено {len(dup)}"
        f", выброшено правилами {sum(ln.role in DROPPED for ln in doc.lines)}"
        f" + этапами {len(extra_dropped)}"
    )
    return Check("происхождение", status, summary, details)


def check_coverage(
    doc: Doc, book: Book, extra_dropped: dict[str, str]
) -> tuple[Check, Check, dict]:
    book_words: list[str] = []
    in_images: set[str] = set()
    for p in pieces(book):
        if p.kind in ("image", "formula"):
            in_images.update(p.sources)  # текст рисунка ушёл в книгу картинкой
        book_words += words(p.text)
    # метка примечания «12.» — в <title> сноски, ссылка «[12]» в тексте — <a>: в книге они
    # есть, но не текстом абзаца (23g, концевые примечания Gutenberg и Lessig)
    nrefs = Counter(note_refs(book))
    for n in book.notes:
        book_words += words(n.label) * (1 + nrefs[n.id])
    pool: Counter[str] = Counter(book_words)
    # дефисы внутри слов книги тоже режем: «по-видимому» → «по», «видимому» (как и в источнике).
    # Три прохода: однозначные слова всего документа; переносы раздельно («по|видимому» —
    # части остаются в пуле, только если в книге дефис сохранён); переносы слитно. Иначе
    # жадный слитный вариант заберёт чужое слово («воз|можно» съест «возможно» из «не|возможно»).
    # порядок строк для склейки переносов — как в книге (абзац может перейти через страницу
    # и сноски); строки, которых в книге нет, — по порядку страниц
    by_id = {ln.id: ln for ln in doc.lines}
    keep = {
        ln.id
        for ln in doc.lines
        if ln.role not in DROPPED and ln.id not in extra_dropped and ln.id not in in_images
    }
    groups: list[list[Line]] = []
    used: set[str] = set()
    for p in pieces(book):
        seq = [by_id[i] for i in p.sources if i in keep and i not in used]
        used.update(ln.id for ln in seq)
        if seq:
            groups.append(seq)
    rest: dict[int, list[Line]] = {}
    for ln in doc.lines:
        if ln.id in keep and ln.id not in used:
            rest.setdefault(ln.page, []).append(ln)
    groups += list(rest.values())
    toks = [t for g in groups for t in _line_tokens(g)]
    hit = [False] * len(toks)
    for ti, (_, opts) in enumerate(toks):
        if len(opts) == 1 and not opts[0].startswith(_OPTIONAL):
            hit[ti] = _take(pool, opts)
    for _, opts in toks:  # необязательные метки — из того, что осталось
        if opts[0].startswith(_OPTIONAL):
            _take(pool, [opts[0][1:]])
    for variant in (1, 0):  # сначала раздельный вариант переноса, потом слитный
        for ti, (_, opts) in enumerate(toks):
            if len(opts) > 1 and not hit[ti]:
                hit[ti] = _take(pool, [opts[variant]])
    acc: dict[int, list[int]] = {}
    for ti, (pno, opts) in enumerate(toks):
        if opts[0].startswith(_OPTIONAL):
            continue
        n = len(opts[0].replace("|", ""))
        a = acc.setdefault(pno, [0, 0])
        a[1] += n
        a[0] += n if hit[ti] else 0
    per_page = [(p, f, t) for p, (f, t) in sorted(acc.items()) if t]  # в буквах
    found = sum(f for _, f, _ in per_page)
    total = sum(t for _, _, t in per_page)
    ratio = found / total if total else 1.0
    low = [(p, f / t) for p, f, t in per_page if f / t < PAGE_WARN]
    details = [f"стр. {p + 1}: {r:.1%}" for p, r in sorted(low, key=lambda x: x[1])]
    worst = min((r for _, r in low), default=1.0)
    status = FAIL if ratio < TOTAL_FAIL or worst < PAGE_FAIL else (WARN if low else OK)
    cov = Check(
        "покрытие слов",
        status,
        f"{ratio:.2%} букв источника есть в книге; страниц ниже {PAGE_WARN:.0%}: {len(low)}",
        details,
        {"coverage": round(ratio, 5), "low_pages": len(low), "worst_page": round(worst, 4)},
    )
    extra = [w for w, c in pool.items() if c > 0 for _ in range(c)]
    extra_letters = sum(len(w) for w in extra)
    book_letters = sum(len(w) for w in book_words) or 1
    eratio = extra_letters / book_letters
    top = Counter(extra).most_common(20)
    ext = Check(
        "лишний текст",
        WARN if eratio > EXTRA_WARN else OK,
        f"{eratio:.2%} букв книги нет в источнике",
        [f"«{w}» ×{c}" for w, c in top] if eratio > EXTRA_WARN else [],
        {"extra": round(eratio, 5)},
    )
    return cov, ext, {"coverage": round(ratio, 5), "extra": round(eratio, 5)}


STRUCTURE_FAIL = 0.1  # доля пунктов источника, не ставших заголовками


def _odd_title(t: str) -> bool:
    letters = re.findall(r"[^\W\d_]", t)
    return len(letters) < 2 or t[:1].islower() or t.rstrip().endswith((",", ";", "-", "("))


def check_structure(book: Book, structure: dict | None) -> tuple[Check, str]:
    """Структура: пункты источника (закладки или печатное оглавление) — среди заголовков
    книги по порядку; заголовки без признаков беды. Возвращает проверку и скелет книги."""
    from pdf2fb2.checks.outline import Entry, compare, from_book, render

    structure = structure or {}
    got = from_book(book)
    total = sum(e.chars for e in got if e.level == 1) or 0
    text = sum(len(p.text) for p in pieces(book) if p.kind == "para")
    parts = [f"{len(got)} заголовков, глубина {max((e.level for e in got), default=0)}"]
    if structure.get("why"):
        parts.append(f"источник — {structure['why']}")
    details: list[str] = []
    status = OK
    numbers: dict = {
        "headings": len(got),
        "depth": max((e.level for e in got), default=0),
        "source": structure.get("source") or "",
    }
    want = [tuple(x) for x in structure.get("expected") or []]
    if want:
        # заголовок из двух абзацев («Глава 1» / «Экскурс…») — это и две закладки подряд
        split = [
            Entry(e.level, t, e.page, e.chars, e.children)
            for e in got
            for t in ([e.title] + (e.title.split(" / ") if " / " in e.title else []))
        ]
        sc = compare(split, want)
        numbers.update(expected=sc.expected, matched=sc.matched)
        what = (
            "пунктов источника с правками модели"
            if structure.get("revised")
            else ("пунктов источника")
        )
        parts.append(f"{what} найдено {sc.matched}/{sc.expected}")
        details += [f"нет заголовка: «{t}»" for t in sc.missing]
        if sc.missing:
            status = FAIL if len(sc.missing) > STRUCTURE_FAIL * sc.expected else WARN
    if not got and text > 30_000:
        status = max(status, WARN, key=_RANK.__getitem__)
        details.append("заголовков нет: книга одним куском")
    odd = [e for e in got if _odd_title(e.title)]
    empty = [e for e in got if e.chars == 0 and e.children == 0]
    big = [e for e in got if e.children == 0 and total > 100_000 and e.chars > 0.6 * total]
    if len(got) >= 5 and big:
        details += [
            f"одна глава — {e.chars / total:.0%} книги: «{e.title[:60]}» (стр. {e.page})"
            for e in big
        ]
    details += [f"странный заголовок: «{e.title[:60]}» (стр. {e.page})" for e in odd]
    details += [f"пустой раздел: «{e.title[:60]}» (стр. {e.page})" for e in empty]
    if (len(got) >= 5 and big) or len(odd) + len(empty) > max(2, 0.1 * len(got)):
        status = max(status, WARN, key=_RANK.__getitem__)
    numbers.update(odd=len(odd), empty=len(empty))
    check = Check("структура", status, "; ".join(parts), details, numbers)
    return check, render(got, max_level=3, limit=60)


def check_notes(book: Book) -> Check:
    refs = note_refs(book)
    ids = [n.id for n in book.notes]
    idset = set(ids)
    rc = Counter(refs)
    dangling = sorted({r for r in refs if r not in idset})
    orphan = [i for i in ids if rc[i] == 0]
    dup_ids = [i for i, c in Counter(ids).items() if c > 1]
    empty = [
        n.id for n in book.notes if not any(p.text.strip() for p in _blocks("note", n.content))
    ]
    details = [f"ссылка без сноски: {r}" for r in dangling]
    details += [f"сноска без ссылки: {i}" for i in orphan]
    details += [f"повтор id сноски: {i}" for i in dup_ids]
    details += [f"пустая сноска: {i}" for i in empty]
    # надстрочные цифры после слова, не ставшие ссылкой: сноски внизу страницы, вероятно,
    # не распознаны (их текст остался в потоке) — сверять пары тогда не с чем
    marked = [p for p in pieces(book) if p.sup_marks and p.kind in ("para", "cite", "subtitle")]
    marks = sum(p.sup_marks for p in marked)
    unlinked = marks >= SUP_MIN and (not ids or marks > SUP_SHARE * len(refs))
    status = FAIL if dangling or dup_ids or empty else (WARN if orphan or unlinked else OK)
    short = f"сносок {len(ids)}, ссылок {len(refs)}"
    if marks:
        short += f"; надстрочных цифр без ссылки {marks}"
    if unlinked:
        short += " — сноски, вероятно, не распознаны"
        details = [f"{_page_of(p)}«…{p.text.strip()[:60]}»" for p in marked[:5]] + details
    numbers = {
        "notes": len(ids),
        "refs": len(refs),
        "dangling": len(dangling),
        "orphan": len(orphan),
        "empty": len(empty),
        "sup_marks": marks,
    }
    return Check("сноски", status, short, details, numbers)


SUP_MIN = 5  # меньше — степени и случайности
SUP_SHARE = 0.3  # меток без ссылки больше этой доли от ссылок — часть сносок потеряна


def check_headers(doc: Doc, book: Book) -> Check:
    # текст колонтитула -> (высота, кегль), где и каким он стоит
    places: dict[str, set[tuple[int, float]]] = {}
    for ln in doc.lines:
        if ln.role == HEADER:
            places.setdefault(norm_key(ln.text), set()).add((round(ln.bbox[1]), ln.size))
    keys = {k for k in places if len(k) > 3}
    lines = {ln.id: ln for ln in doc.lines}
    leaked: list[tuple[str, bool]] = []  # (текст, стоит ли на месте колонтитула)
    for p in pieces(book):
        k = norm_key(p.text) if p.text else ""
        if p.kind in ("para", "subtitle") and k in keys:
            ln = lines.get(p.sources[0]) if p.sources else None
            # на месте колонтитула и его кеглем; заголовок главы вверху страницы — крупнее
            at_place = ln is not None and any(
                abs(ln.bbox[1] - h) <= 3 and abs(ln.size - sz) < 1 for h, sz in places[k]
            )
            leaked.append((p.text.strip()[:70], at_place))
    # название статьи на её первой странице совпадает с колонтитулом — это нормально;
    # подозрительно, если таких абзацев много или один и тот же текст повторяется на месте
    # колонтитула (OpenStax: «Access for free at openstax.org» 19 раз на 987 страниц —
    # меньше 5%; заголовок раздела, совпавший с колонтитулом, стоит в другом месте)
    same = Counter(norm_key(t) for t, at in leaked if at)
    repeated = [(k, n) for k, n in same.most_common() if n >= HEADER_REPEAT]
    bad = len(leaked) > max(5, 0.05 * len(doc.pages)) or bool(repeated)
    first = {norm_key(t): t for t, _ in reversed(leaked)}
    rep = {k for k, _ in repeated}
    details = [f"«{first[k]}» — {n} раз на месте колонтитула" for k, n in repeated]
    details += [f"«{t}»" for t, at in leaked if not (at and norm_key(t) in rep)]
    return Check(
        "колонтитулы",
        WARN if bad else OK,
        f"выброшено {sum(ln.role == HEADER for ln in doc.lines)}; в тексте осталось {len(leaked)}",
        details,
        {"leaked": len(leaked), "repeated": sum(n for _, n in repeated)},
    )


HEADER_REPEAT = 5  # один и тот же колонтитул столько раз в тексте — не случайность


BROKEN_WARN = 0.15  # доля абзацев, оборванных посреди предложения
HYPHEN_WARN = 0.01  # доля абзацев, кончающихся неубранным переносом
INNER_MIN = 20  # абзацев врезок и концов стихов меньше — доля обрывов случайна


_PAGE_MARK = re.compile(r"\[\s*[0-9ivxlcdm]{1,5}\s*\]$", re.I)  # «…young ladies of [241]»


def is_broken(p: Piece, nxt: Piece | None = None) -> bool:
    """Абзац оборван посреди предложения: кончается буквой, запятой, дефисом или скобкой,
    надстрочной цифрой после слова (нераспознанная ссылка на сноску внизу страницы) или
    меткой страницы оригинала «[241]», после которой абзац продолжается со строчной (метка
    на полях вклинилась в поток; подпись «Данные: Epoch AI [14]» — не обрыв)."""
    t = p.text.strip()
    if not t:
        return False
    if t[-1].isalpha() or t[-1] in ",-(" or p.mark_end:
        return True
    return _page_mark_break(p, nxt)


def _page_mark_break(p: Piece, nxt: Piece | None) -> bool:
    head = nxt.text.lstrip()[:1] if nxt is not None else ""
    return bool(_PAGE_MARK.search(p.text.strip())) and head.islower()


def check_shape(book: Book) -> Check:
    """Форма абзацев: полнота ничего не говорит о том, что абзацы собраны. Если строки не
    склеились (две колонки, странная вёрстка), абзацы кончаются посреди предложения или
    переносом «ре-». Код, списки, подписи и короткие строки (< 40 знаков) не считаются.
    Абзацы врезок (`cite`) и концы стихов считаются отдельно: внутри врезки строки рвутся
    так же, а в общей доле их не видно."""
    ps = list(pieces(book))

    def counted(i: int, p: Piece) -> bool:
        return (
            len(p.text.strip()) >= 40
            and not p.text.lstrip().startswith("•")
            # перед выключной формулой предложение и должно обрываться: «…получаем»
            and not (i + 1 < len(ps) and ps[i + 1].kind == "formula")
        )

    nxt = {id(p): ps[i + 1] if i + 1 < len(ps) else None for i, p in enumerate(ps)}
    paras = [p for i, p in enumerate(ps) if p.kind == "para" and counted(i, p)]
    # строки стихов кончаются как угодно, оборвано только стихотворение целиком
    inner = [
        p
        for i, p in enumerate(ps)
        # шапка врезки («The Aztec Predict the Coming of the Spanish») точкой не кончается
        if (p.kind == "cite" and counted(i, p) and not (p.first and len(p.text.strip()) <= 120))
        or (p.kind == "poem" and p.last and p.text)
    ]
    ib = [p for p in inner if is_broken(p, nxt[id(p)])]
    ri = len(ib) / len(inner) if inner else 0.0
    numbers: dict = {"paras": len(paras), "inner": len(inner), "broken_inner": round(ri, 4)}
    if len(paras) < 20:
        short = f"абзацев для оценки мало ({len(paras)})"
        return Check("форма абзацев", OK, short, [], numbers)
    broken = [p for p in paras if is_broken(p, nxt[id(p)])]
    hyph = [p for p in paras if re.search(r"[^\W\d_][-\u2010]$", p.text.strip())]
    rb, rh = len(broken) / len(paras), len(hyph) / len(paras)
    inner_bad = len(inner) >= INNER_MIN and ri > BROKEN_WARN
    status = WARN if rb > BROKEN_WARN or rh > HYPHEN_WARN or inner_bad else OK
    short = (
        f"оборваны посреди предложения {rb:.0%}, кончаются переносом {rh:.1%}"
        f" (из {len(paras)} абзацев)"
    )
    marks = sum(_page_mark_break(p, nxt[id(p)]) for p in broken)
    sups = sum(p.mark_end for p in broken)
    if marks or sups:
        why = []
        if marks:
            why.append(f"на метке страницы «[N]» — {marks}")
        if sups:
            why.append(f"на надстрочной цифре — {sups}")
        short += "; из оборванных " + ", ".join(why)
    if inner:
        short += f"; во врезках и стихах оборваны {len(ib)} из {len(inner)}"
    details = []
    if status != OK:
        bad = hyph + broken + (ib if inner_bad else [])
        details = [f"{_page_of(p)}…{p.text.strip()[-70:]}" for p in bad[:12]]
    numbers.update(broken=round(rb, 4), hyphen=round(rh, 4), broken_marks=marks, broken_sup=sups)
    return Check("форма абзацев", status, short, details, numbers)


def _page_of(p: Piece) -> str:
    """«стр. 12: » по последней строке абзаца (id вида p0011l005)."""
    m = re.match(r"p(\d+)l", p.sources[-1]) if p.sources else None
    return f"стр. {int(m.group(1)) + 1}: " if m else ""


def check_text_layer(doc: Doc) -> Check | None:
    """Скан или испорченный текстовый слой: правилами не собрать — нужен OCR (этап 9)."""
    st = doc.stats
    if st.get("scanned"):
        return Check("текстовый слой", FAIL, "скан без текстового слоя — нужна ветка OCR")
    if st.get("garbled"):
        return Check(
            "текстовый слой",
            FAIL,
            f"текстовый слой испорчен (шрифты без Unicode) на {st.get('garbled_pages')} стр."
            " — нужна ветка OCR",
        )
    return None


def check_format(fb2_path: Path | None) -> Check:
    if fb2_path is None:
        return Check("формат FB2", OK, "файл не собирался — не проверялось")
    from pdf2fb2.output.fb2 import validate

    errors = validate(fb2_path)
    return Check(
        "формат FB2",
        FAIL if errors else OK,
        "XSD и ссылки в порядке" if not errors else f"ошибок: {len(errors)}",
        errors,
    )


def run(
    doc: Doc,
    book: Book,
    fb2_path: Path | None = None,
    extra_dropped: dict[str, str] | None = None,
    extra_checks: list[Check] | None = None,
    structure: dict | None = None,
    pdf: Path | None = None,
    witness_cache: Path | None = None,
) -> Report:
    """Все проверки. Свидетели (`witness`) — с независимой правдой; сверка с картинкой —
    только если передан `pdf` (распознавание кэшируется в `witness_cache`).
    `extra_dropped` — строки, выброшенные этапами после разведки, с причиной
    (например, печатное оглавление, заменённое навигацией FB2); они перечисляются в отчёте."""
    extra_dropped = extra_dropped or {}
    prov = check_provenance(doc, book, extra_dropped)
    cov, ext, metrics = check_coverage(doc, book, extra_dropped)
    layer = check_text_layer(doc)
    checks = [layer] if layer else []
    struct, skeleton = check_structure(book, structure)
    checks += [prov, cov, ext, check_shape(book), struct, check_notes(book)]
    checks.append(check_headers(doc, book))
    from pdf2fb2.checks import witness

    checks += witness.run(doc, book, pdf, witness_cache)
    if extra_dropped:
        reasons = Counter(extra_dropped.values())
        checks.append(
            Check(
                "выброшено этапами",
                OK,
                ", ".join(f"{r}: {c}" for r, c in reasons.most_common()),
            )
        )
    checks += extra_checks or []
    checks.append(check_format(fb2_path))
    status = verdict(checks)
    metrics["lines"] = len(doc.lines)
    metrics["pages"] = len(doc.pages)
    metrics["notes"] = len(book.notes)
    kinds = Counter(p.kind for p in pieces(book))
    for k in ("para", "subtitle", "table", "image", "formula", "cite", "epigraph", "poem"):
        metrics[f"blocks_{k}"] = kinds.get(k, 0)
    return Report(status, checks, metrics, skeleton)
