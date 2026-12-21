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
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from pdf2fb2.book import (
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
    plain,
)
from pdf2fb2.extract import DROPPED, HEADER, Doc, Line, norm_key

OK, WARN, FAIL = "ok", "warn", "fail"
_RANK = {OK: 0, WARN: 1, FAIL: 2}

PAGE_WARN = 0.99  # покрытие страницы ниже — замечание
PAGE_FAIL = 0.90  # ниже — провал
TOTAL_FAIL = 0.98  # покрытие всей книги ниже — провал
EXTRA_WARN = 0.01  # доля слов книги, которых нет в источнике


@dataclass
class Check:
    name: str
    status: str
    summary: str
    details: list[str] = field(default_factory=list)


@dataclass
class Report:
    status: str
    checks: list[Check]
    metrics: dict = field(default_factory=dict)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")
        path.with_suffix(".md").write_text(self.markdown(), encoding="utf-8")

    def markdown(self, max_details: int = 15) -> str:
        mark = {OK: "✅", WARN: "⚠️", FAIL: "❌"}
        out = [f"# Отчёт проверок: {mark[self.status]} {self.status}", ""]
        for c in self.checks:
            out.append(f"- {mark[c.status]} **{c.name}** — {c.summary}")
            for d in c.details[:max_details]:
                out.append(f"  - {d}")
            if len(c.details) > max_details:
                out.append(f"  - … ещё {len(c.details) - max_details}")
        return "\n".join(out) + "\n"


# --- обход книги -------------------------------------------------------------------


@dataclass
class Piece:
    """Кусок книги с текстом и происхождением."""

    kind: str  # title, para, note, image, table, cite, poem, empty
    text: str
    sources: list[str]


def _inline_text(inlines: list[Inline]) -> str:
    """Текст без меток сносок: метка «1» — не слово источника, а ссылка."""
    out: list[str] = []
    for x in inlines:
        match x:
            case NoteRef():
                pass
            case Styled(children=c) | Link(children=c):
                out.append(_inline_text(c))
            case _:
                out.append(plain([x]))
    return "".join(out)


def _paras(kind: str, paras: list[Para]) -> Iterator[Piece]:
    for p in paras:
        yield Piece(kind, _inline_text(p.inlines), list(p.sources))


def _blocks(kind: str, blocks) -> Iterator[Piece]:
    for b in blocks:
        match b:
            case Section():
                yield from _section(b)
            case Para():
                yield Piece("subtitle" if b.subtitle else kind, _inline_text(b.inlines), b.sources)
            case EmptyLine():
                yield Piece("empty", "", b.sources)
            case Image():
                yield Piece("image", b.title, b.sources)
            case Table():
                text = " ".join(_inline_text(c.inlines) for row in b.rows for c in row)
                yield Piece("table", text, b.sources)
            case Cite():
                yield Piece("cite", "", b.sources)
                yield from _paras("cite", b.paras + b.author)
            case Poem():
                yield Piece("poem", "", b.sources)
                yield from _paras("poem", b.title + [p for st in b.stanzas for p in st])


def _section(s: Section) -> Iterator[Piece]:
    yield from _paras("title", s.title)
    for ep in s.epigraphs:
        yield Piece("epigraph", "", ep.sources)
        yield from _paras("epigraph", ep.paras + ep.author)
    yield from _blocks("para", s.content)


def pieces(book: Book) -> Iterator[Piece]:
    for s in book.sections:
        yield from _section(s)
    for n in book.notes:
        yield from _blocks("note", n.content)


def section_titles(book: Book) -> list[str]:
    out: list[str] = []

    def walk(s: Section) -> None:
        if s.title:
            out.append(" ".join(_inline_text(p.inlines) for p in s.title))
        for b in s.content:
            if isinstance(b, Section):
                walk(b)
            elif isinstance(b, Para) and b.subtitle:
                out.append(_inline_text(b.inlines))

    for s in book.sections:
        walk(s)
    return out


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
            for p in ep.paras + ep.author:
                inl(p.inlines)
        blocks(s.content)

    for s in book.sections:
        sec(s)
    for n in book.notes:  # сноски на сноски бывают
        blocks(n.content)
    return out


# --- слова -----------------------------------------------------------------------------

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_HYPHENS = "-\u2010\u2011\u00ad"


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower().replace("ё", "е").replace("\u00ad", "")
    return s


def words(s: str) -> list[str]:
    return _WORD.findall(norm_text(s))


def _line_tokens(lines: list[Line]) -> list[list[str]]:
    """Слова строк страницы. Перенос в конце строки даёт два варианта: «вооб|ще» → «вообще»
    или «по|видимому» (если в книге дефис сохранён). Вариант — список альтернатив через «|»."""
    out: list[list[str]] = []
    carry: str | None = None
    for ln in lines:
        text = ln.text.rstrip()
        ws = words(text)
        if carry is not None and ws:
            out.append([carry + ws[0], f"{carry}|{ws[0]}"])
            ws = ws[1:]
            carry = None
        elif carry is not None:
            out.append([carry])
            carry = None
        if ws and text and text[-1] in _HYPHENS and len(text) > 1 and text[-2].isalpha():
            carry = ws.pop()
        out.extend([w] for w in ws)
    if carry is not None:
        out.append([carry])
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
        if p.kind == "image":
            in_images.update(p.sources)  # текст рисунка ушёл в книгу картинкой
        book_words += words(p.text)
    pool: Counter[str] = Counter(book_words)
    # дефисы внутри слов книги тоже режем: «по-видимому» → «по», «видимому» (как и в источнике).
    # Три прохода: однозначные слова всего документа; переносы раздельно («по|видимому» —
    # части остаются в пуле, только если в книге дефис сохранён); переносы слитно. Иначе
    # жадный слитный вариант заберёт чужое слово («воз|можно» съест «возможно» из «не|возможно»).
    pages: list[tuple[int, list[list[str]]]] = []
    for pno, lines in sorted(doc.page_lines().items()):
        keep = [
            ln
            for ln in lines
            if ln.role not in DROPPED and ln.id not in extra_dropped and ln.id not in in_images
        ]
        pages.append((pno, _line_tokens(keep)))
    hit: dict[tuple[int, int], bool] = {}
    for pi, (_, toks) in enumerate(pages):
        for ti, opts in enumerate(toks):
            if len(opts) == 1:
                hit[(pi, ti)] = _take(pool, opts)
    for variant in (1, 0):  # сначала раздельный вариант переноса, потом слитный
        for pi, (_, toks) in enumerate(pages):
            for ti, opts in enumerate(toks):
                if len(opts) > 1 and not hit.get((pi, ti)):
                    hit[(pi, ti)] = _take(pool, [opts[variant]])
    per_page: list[tuple[int, int, int]] = []  # (страница, найдено, всего) — в буквах
    for pi, (pno, toks) in enumerate(pages):
        found = total = 0
        for ti, opts in enumerate(toks):
            n = len(opts[0].replace("|", ""))
            total += n
            found += n if hit[(pi, ti)] else 0
        if total:
            per_page.append((pno, found, total))
    found = sum(f for _, f, _ in per_page)
    total = sum(t for _, _, t in per_page) or 1
    ratio = found / total
    low = [(p, f / t) for p, f, t in per_page if f / t < PAGE_WARN]
    details = [f"стр. {p + 1}: {r:.1%}" for p, r in sorted(low, key=lambda x: x[1])]
    worst = min((r for _, r in low), default=1.0)
    status = FAIL if ratio < TOTAL_FAIL or worst < PAGE_FAIL else (WARN if low else OK)
    cov = Check(
        "покрытие слов",
        status,
        f"{ratio:.2%} букв источника есть в книге; страниц ниже {PAGE_WARN:.0%}: {len(low)}",
        details,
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
    )
    return cov, ext, {"coverage": round(ratio, 5), "extra": round(eratio, 5)}


def _tnorm(s: str) -> str:
    return " ".join(words(s))


def check_toc(doc: Doc, book: Book) -> Check:
    if not doc.toc:
        return Check("оглавление", OK, "в PDF нет закладок — сверять не с чем")
    titles = [_tnorm(t) for t in section_titles(book)]
    pos = 0
    missing: list[str] = []
    order: list[str] = []
    for t in doc.toc:
        want = _tnorm(t.title)
        if not want:
            continue
        hit = _find_title(titles, want, pos)
        if hit is None:
            anywhere = _find_title(titles, want, 0)
            if anywhere is None:
                missing.append(f"нет заголовка: «{t.title}» (стр. {t.page + 1})")
            else:
                order.append(f"не по порядку: «{t.title}»")
            continue
        pos = hit + 1
    n = len(doc.toc)
    status = OK
    if missing or order:
        status = FAIL if len(missing) > 0.1 * n else WARN
    return Check(
        "оглавление",
        status,
        f"{n - len(missing)}/{n} пунктов закладок найдены среди {len(titles)} заголовков",
        missing + order,
    )


def _find_title(titles: list[str], want: str, start: int) -> int | None:
    """Заголовок книги совпадает с пунктом закладки, содержит его, или почти равен ему.

    Закладка «Глава 1» + «Экскурс…» и заголовок «Глава 1 Экскурс…» — тоже совпадение.
    """
    for i in range(start, len(titles)):
        t = titles[i]
        if not t:
            continue
        if want == t or want in t or (len(t) > 8 and t in want):
            return i
        if SequenceMatcher(None, want, t).ratio() > 0.85:
            return i
    return None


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
    status = FAIL if dangling or dup_ids or empty else (WARN if orphan else OK)
    return Check("сноски", status, f"сносок {len(ids)}, ссылок {len(refs)}", details)


def check_headers(doc: Doc, book: Book) -> Check:
    keys = {norm_key(ln.text) for ln in doc.lines if ln.role == HEADER}
    keys = {k for k in keys if len(k) > 3}
    leaked = [
        p.text.strip()[:70]
        for p in pieces(book)
        if p.kind in ("para", "subtitle") and p.text and norm_key(p.text) in keys
    ]
    return Check(
        "колонтитулы",
        WARN if leaked else OK,
        f"выброшено {sum(ln.role == HEADER for ln in doc.lines)}; в тексте осталось {len(leaked)}",
        [f"«{t}»" for t in leaked],
    )


def check_format(fb2_path: Path | None) -> Check:
    if fb2_path is None:
        return Check("формат FB2", OK, "файл не собирался — не проверялось")
    from pdf2fb2.fb2 import validate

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
) -> Report:
    """Все проверки. `extra_dropped` — строки, выброшенные этапами после разведки, с причиной
    (например, печатное оглавление, заменённое навигацией FB2); они перечисляются в отчёте."""
    extra_dropped = extra_dropped or {}
    prov = check_provenance(doc, book, extra_dropped)
    cov, ext, metrics = check_coverage(doc, book, extra_dropped)
    checks = [prov, cov, ext, check_toc(doc, book), check_notes(book), check_headers(doc, book)]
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
    status = max((c.status for c in checks), key=_RANK.__getitem__)
    metrics["lines"] = len(doc.lines)
    metrics["notes"] = len(book.notes)
    return Report(status, checks, metrics)
