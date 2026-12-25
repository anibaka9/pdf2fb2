"""Вычитка человеком: свободные замечания в просмотре книги, раскладка по классам моделью,
замер судьи и отчёта по замечаниям (`docs/reports/2026-12-24-human-review.md`).

Разметка парами с кнопками классов (бывший `labels.py`, задание judge-2; удалена) оказалась
неудобной:
человек вычитывает, потом ищет беду в списке классов со сложными описаниями. Поэтому — два
этапа, как open coding → axial coding в качественных исследованиях:

1. **Вычитка** (`service/server.py`, `service/static/reader_notes.js`): человек читает книгу
   в обычном просмотре «читать» с PDF рядом, выделяет место (или тапает по абзацу) и пишет
   замечание своими словами; отмечает страницы PDF «просмотрено». Замечание сразу уходит на сервер
   (`notes/<книга>.json` в данных сервиса). Задание вычитки — подряд по 8–10 страниц из 6–8
   книг (`make`), страница задания в сервисе — `review/<имя>/`.
2. **Раскладка** (`classify`): модель (та же, что у судьи) по паре картинок места и тексту
   замечания называет класс каталога или «новый класс»; спорное — в список вопросов
   человеку «да/нет».
3. **Замер** (`score`): находки судьи и проверок отчёта против разложенных замечаний — по
   месту (страница, тот же или соседний блок) и семье класса; на просмотренных страницах
   полнота и точность по классам; находки судьи без замечания — «возможно, пропустил
   человек».

Здесь же — хранение замечаний на стороне сервиса (без тяжёлых зависимостей: модуль
загружается сервисом).
"""

from __future__ import annotations

import html
import json
import random
import re
import secrets
import threading
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

VERSION = 1
NAME = re.compile(r"^[\w\-]{1,64}$")
BOOK_ID = re.compile(r"^[0-9a-f]{16}$")
NOTE_ID = re.compile(r"^[0-9a-z]{6,16}$")
TEXT_MAX = 2000
QUOTE_MAX = 600
SEVERITY = ("blocker", "minor", "")  # «мешает читать», «мелочь», не сказано
VERDICTS = ("yes", "no", "unsure", "")  # ответ человека на находку судьи: верно, неверно, не уверен
FINDING_ID = re.compile(r"^[0-9a-f]{8,16}$")
LAYER_MAX = 5000  # находок судьи на книгу

WINDOW = 8  # страниц подряд на книгу
WINDOW_MAX = 10  # страниц-кандидатов: не прошедшие проверку показа выпадают
BOOKS = 7


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --- что говорит отчёт о странице и правда эталона (перенесено из бывшего `labels.py`) ---------

# проверка отчёта → классы, о которых её ⚠️ на странице говорит (страницы — из подробностей)
REPORT_CLASSES = {
    "происхождение": {"T1", "T2"},
    "покрытие слов": {"T1"},
    "лишний текст": {"T2", "T5"},
    "форма абзацев": {"P1", "P2", "P4", "P6"},
    "структура": {"S1", "S2", "S5", "S6", "S7", "S8"},
    "сноски": {"N1", "N3"},
    "колонтитулы": {"T5"},
    "сверка с картинкой": {"T1", "T2", "T3"},
    "колонтитулы без разметки": {"T5"},
    "символы": {"T3", "T6"},
    "обрывки": {"P1", "P2"},
    "виды блоков": {"B1", "B2", "B3"},
    "переделка (детектор)": {"F2", "F3"},
}
# группа правды эталона (judgeeval.page_truth) → класс, которым её назвал бы человек
REF_CLASS = {"broken": "P1", "glued": "P3", "missing": "T1", "extra": "T2"}


def family(cls: str) -> set[str]:
    from pdf2fb2.lab.judgeeval import FAMILY

    return FAMILY.get(cls, {cls})


_CHECK = re.compile(r"^- (✅|⚠️|❌) \*\*(.+?)\*\*")
_PAGES = re.compile(
    r"стр\.\s*(\d+(?:\s*[–-]\s*\d+)?(?:\s*\(\d+\))?(?:\s*,\s*\d+(?:\s*[–-]\s*\d+)?(?:\s*\(\d+\))?)*)"
)


def report_pages(md: str) -> dict[int, set[str]]:
    """Отчёт проверок (markdown) → страница → классы, о которых говорят ⚠️/❌ проверки,
    упомянувшие эту страницу."""
    out: dict[int, set[str]] = defaultdict(set)
    cur: set[str] = set()
    for ln in md.splitlines():
        if ln.startswith("## "):
            break
        m = _CHECK.match(ln)
        if m:
            cur = REPORT_CLASSES.get(m[2], set()) if m[1] != "✅" else set()
        elif not ln.startswith("  "):
            cur = set()
        if not cur:
            continue
        for pm in _PAGES.finditer(ln):
            for part in pm[1].split(","):
                part = re.sub(r"\(\d+\)", "", part).strip()
                ab = re.split(r"\s*[–-]\s*", part, maxsplit=1)
                lo = int(ab[0])
                hi = int(ab[1]) if len(ab) > 1 and ab[1].isdigit() else lo
                for p in range(lo, min(hi, lo + 20) + 1):
                    out[p] |= cur
    return dict(out)


# --- хранение замечаний (сервис) ---------------------------------------------------------------

_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)


def _book_file(root: Path, book: str) -> Path:
    return root / "notes" / f"{book}.json"


def load_book(root: Path, book: str) -> dict:
    """Замечания и просмотренные страницы книги: {"notes": [...], "viewed": {стр: время}}."""
    p = _book_file(root, book)
    if not p.exists():
        return {"notes": [], "viewed": {}, "verdicts": {}}
    data = json.loads(p.read_text(encoding="utf-8"))
    data.setdefault("notes", [])
    data.setdefault("viewed", {})
    data.setdefault("verdicts", {})
    return data


def _write(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(p)


def _int(v, lo: int = 0, hi: int = 10**7) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None


def apply(root: Path, book: str, op: dict) -> dict:
    """Изменение замечаний книги: `save` (новое или правка), `delete`, `viewed`. Возвращает
    сохранённое замечание или состояние страницы."""
    if not BOOK_ID.match(book):
        raise ValueError("нет такой книги")
    kind = op.get("op")
    with _locks[book]:
        data = load_book(root, book)
        out: dict
        if kind == "save":
            n = op.get("note") or {}
            text = str(n.get("text") or "").strip()[:TEXT_MAX]
            if not text:
                raise ValueError("пустое замечание")
            sev = n.get("severity") or ""
            if sev not in SEVERITY:
                raise ValueError("severity: blocker, minor или пусто")
            nid = str(n.get("id") or "")
            old = next((x for x in data["notes"] if x["id"] == nid), None) if nid else None
            if nid and old is None and not NOTE_ID.match(nid):
                raise ValueError("id замечания")
            now = _now()
            if old is not None:  # правка: место не меняется, только текст и важность
                old.update(text=text, severity=sev, updated=now)
                out = old
            else:
                s = _int(n.get("s"))
                start, end = _int(n.get("start")), _int(n.get("end"))
                if start is not None and end is not None and end < start:
                    start, end = end, start
                out = {
                    "id": nid or secrets.token_hex(4),
                    "s": s,  # data-s элемента в просмотре (номер в pages.json книги)
                    "k": _int(n.get("k")),  # номер блока в странице — если data-s нет
                    "quote": str(n.get("quote") or "")[:QUOTE_MAX],
                    "start": start,  # смещение выделения в тексте элемента (знаки)
                    "end": end,
                    "page": _int(n.get("page"), 1),  # страница PDF по карте просмотра
                    "anchor": str(n.get("anchor") or "")[:40],  # ближайший якорь page-N выше
                    "text": text,
                    "severity": sev,
                    "created": now,
                    "updated": now,
                }
                data["notes"].append(out)
        elif kind == "delete":
            nid = str(op.get("id") or "")
            before = len(data["notes"])
            data["notes"] = [x for x in data["notes"] if x["id"] != nid]
            if len(data["notes"]) == before:
                raise ValueError("нет такого замечания")
            out = {"id": nid, "deleted": True}
        elif kind == "viewed":
            page = _int(op.get("page"), 1)
            if page is None:
                raise ValueError("страница")
            if op.get("on", True):
                data["viewed"][str(page)] = _now()
            else:
                data["viewed"].pop(str(page), None)
            out = {"page": page, "on": str(page) in data["viewed"]}
        elif kind == "verdict":
            fid = str(op.get("id") or "")
            if not FINDING_ID.match(fid):
                raise ValueError("id находки")
            lay = load_layer(root, book)
            if lay is None or not any(f["id"] == fid for f in lay["findings"]):
                raise ValueError("нет такой находки судьи")
            v = op.get("verdict") or ""
            if v not in VERDICTS:
                raise ValueError("verdict: yes, no, unsure или пусто")
            comment = str(op.get("comment") or "").strip()[:TEXT_MAX]
            if not v and not comment:
                data["verdicts"].pop(fid, None)
                out = {"id": fid, "verdict": "", "comment": ""}
            else:
                out = {"verdict": v, "comment": comment, "time": _now()}
                data["verdicts"][fid] = out
                out = {"id": fid, **out}
        else:
            raise ValueError("op: save, delete, viewed или verdict")
        data["updated"] = _now()
        _write(_book_file(root, book), data)
    return out


# --- задания вычитки (сервис) --------------------------------------------------------------


def load_task(root: Path, name: str) -> dict | None:
    if not NAME.match(name):
        return None
    p = root / "review" / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def tasks(root: Path) -> list[dict]:
    d = root / "review"
    return (
        [json.loads(p.read_text("utf-8")) for p in sorted(d.glob("*.json"))] if d.exists() else []
    )


def save_task(root: Path, name: str, data: dict) -> dict:
    """Задание вычитки (из `make`): {"version", "name", "books": [{"id", "title", "pages"}]}.
    Замечания хранятся по книгам, а не в задании: повторная загрузка их не трогает."""
    if not NAME.match(name):
        raise ValueError("имя задания: буквы, цифры, - и _")
    if data.get("version") != VERSION or not isinstance(data.get("books"), list):
        raise ValueError("задание не того вида")
    books = []
    for b in data["books"]:
        if not BOOK_ID.match(str(b.get("id"))):
            raise ValueError(f"id книги: {b.get('id')!r}")
        pages = sorted({p for p in (_int(x, 1) for x in b.get("pages") or []) if p})
        if not pages:
            raise ValueError(f"у книги {b['id']} нет страниц")
        books.append(
            {
                "id": b["id"],
                "title": str(b.get("title") or "")[:200],
                "pages": pages,
                "note": str(b.get("note") or "")[:300],
            }
        )
    out = {"version": VERSION, "name": name, "made": data.get("made") or _now(), "books": books}
    _write(root / "review" / f"{name}.json", out)
    return out


def task_pages(root: Path, book: str) -> list[int]:
    """Страницы книги во всех заданиях вычитки."""
    out: set[int] = set()
    for t in tasks(root):
        for b in t["books"]:
            if b["id"] == book:
                out |= set(b["pages"])
    return sorted(out)


# --- находки судьи слоем в просмотре (сервис) ----------------------------------------------------


def _layer_file(root: Path, book: str) -> Path:
    return root / "judge" / f"{book}.json"


def load_layer(root: Path, book: str) -> dict | None:
    """Находки судьи к книге (`judge/<id>.json`, из `layer` лаборатории) или None."""
    p = _layer_file(root, book)
    return (
        json.loads(p.read_text(encoding="utf-8")) if BOOK_ID.match(book) and p.is_file() else None
    )


def _str(v, n: int) -> str:
    return str(v or "")[:n]


def save_layer(root: Path, book: str, data: dict) -> dict:
    """Слой находок судьи (из `layer`): {"version", "fb2_sha", "model", "pages", "findings":
    [{"id", "s", "start", "end", "page", "cls", "name", "note", "where", "pdf"}]}. Ответы
    человека хранятся в замечаниях книги (`verdicts`) и при перезаливке слоя не теряются."""
    if not BOOK_ID.match(book):
        raise ValueError("нет такой книги")
    if data.get("version") != VERSION or not isinstance(data.get("findings"), list):
        raise ValueError("слой не того вида")
    if len(data["findings"]) > LAYER_MAX:
        raise ValueError(f"больше {LAYER_MAX} находок")
    found, seen = [], set()
    for f in data["findings"]:
        fid = str(f.get("id") or "")
        if not FINDING_ID.match(fid) or fid in seen:
            raise ValueError(f"id находки: {fid!r}")
        seen.add(fid)
        start, end = _int(f.get("start")), _int(f.get("end"))
        if start is None or end is None or end <= start:
            start = end = None
        found.append(
            {
                "id": fid,
                "s": _int(f.get("s")),
                "start": start,
                "end": end,
                "page": _int(f.get("page"), 1),
                "cls": _str(f.get("cls"), 8),
                "name": _str(f.get("name"), 80),
                "note": _str(f.get("note"), 600),
                "where": _str(f.get("where"), QUOTE_MAX),
                "pdf": bool(f.get("pdf")),
            }
        )
    out = {
        "version": VERSION,
        "book": book,
        "fb2_sha": _str(data.get("fb2_sha"), 64),
        "model": _str(data.get("model"), 80),
        "made": data.get("made") or _now(),
        "pages": sorted({p for p in (_int(x, 1) for x in data.get("pages") or []) if p}),
        "findings": found,
    }
    _write(_layer_file(root, book), out)
    return out


_sha_cache: dict[Path, tuple[float, str]] = {}


def _fb2_sha(root: Path, book: str) -> str:
    """Отпечаток FB2 книги сервиса (как `_sha`), с кэшем по времени файла."""
    p = root / "books" / f"{book}.fb2"
    if not p.exists():
        return ""
    t = p.stat().st_mtime
    hit = _sha_cache.get(p)
    if hit is None or hit[0] != t:
        hit = (t, _sha(p))
        _sha_cache[p] = hit
    return hit[1]


def book_state(root: Path, book: str) -> dict:
    """Для просмотра: замечания, просмотренные страницы, страницы заданий и находки судьи с
    ответами человека. Слой судьи, собранный на другой сборке книги, не показывается
    (`judge_stale`): его data-s и смещения указывали бы не туда."""
    data = load_book(root, book)
    out = {"notes": data["notes"], "viewed": data["viewed"], "task_pages": task_pages(root, book)}
    lay = load_layer(root, book)
    if lay is not None:
        if lay.get("fb2_sha") and lay["fb2_sha"] != _fb2_sha(root, book):
            out["judge_stale"] = True
        else:
            v = data["verdicts"]
            out["judge"] = [{**f, **v.get(f["id"], {})} for f in lay["findings"]]
            out["judge_pages"] = lay.get("pages") or []
    return out


def export(root: Path, name: str) -> dict | None:
    """Задание с замечаниями и просмотренными страницами всех его книг (для `classify`)."""
    t = load_task(root, name)
    if t is None:
        return None
    return {
        **t,
        "state": {b["id"]: load_book(root, b["id"]) for b in t["books"]},
        "exported": _now(),
    }


# --- страницы сервиса ----------------------------------------------------------------------

E = html.escape
STYLE = """
body { font: 16px/1.45 system-ui, sans-serif; max-width: 860px; margin: 1.5em auto;
  padding: 0 1em; color: #222; }
a { color: #06c; } .muted { color: #777; font-size: .9em; }
.book { border-top: 1px solid #ddd; padding: .6em 0; }
.pages { display: flex; flex-wrap: wrap; gap: .3em; margin: .4em 0; }
.pages a { min-width: 2.8em; text-align: center; padding: .3em .2em; border: 1px solid #bbb;
  border-radius: .4em; text-decoration: none; color: #222; background: #fff; }
.pages a.done { background: #bfe5c0; border-color: #3a3; }
.go { display: inline-block; margin: .2em 0; padding: .45em .9em; background: #36c; color: #fff;
  border-radius: .4em; text-decoration: none; }
progress { width: 10em; }
"""


def _page(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="ru"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{E(title)}</title><style>{STYLE}</style></head><body>\n{body}</body></html>\n"
    )


def index_html(root: Path) -> str:
    rows = []
    for t in tasks(root):
        total = sum(len(b["pages"]) for b in t["books"])
        done = sum(
            len(set(map(str, b["pages"])) & set(load_book(root, b["id"])["viewed"]))
            for b in t["books"]
        )
        rows.append(
            f'<li><a href="{E(t["name"])}/">{E(t["name"])}</a> — просмотрено {done} из {total}'
            " страниц</li>"
        )
    body = "<ul>" + "".join(rows) + "</ul>" if rows else "<p>Заданий пока нет.</p>"
    return _page("Вычитка", f'<p><a href="../">← pdf2fb2</a></p><h1>Вычитка</h1>{body}')


HELP = """<details open><summary>Как вычитывать</summary>
<p>Откройте книгу ссылкой «читать с этого места»: включится режим <b>вычитки</b> и PDF рядом.
Читайте текст книги, сверяясь со страницей PDF. Где что-то не так — <b>выделите</b> это место
(на телефоне удобнее просто <b>тапнуть по абзацу</b>) и напишите своими словами, что не так:
«курсив потерялся», «абзац разорван», «колонтитул в тексте». Классы искать не надо — их
разложит Claude. Кнопки «мешает читать» / «мелочь» — по желанию.</p>
<p>Дочитав страницу PDF, нажмите <b>«стр. N просмотрена»</b> в полосе вверху — даже если
замечаний нет: «здесь чисто» тоже нужно знать. Замечания подсвечены в тексте, по ним можно
тапнуть — поправить или удалить. Всё сохраняется сразу.</p>
<p>Не беда: другие переносы строк, нет колонтитулов и номеров страниц, сноски в конце книги,
формулы и рисунки картинками.</p></details>"""


def task_html(root: Path, t: dict) -> str:
    total = sum(len(b["pages"]) for b in t["books"])
    parts = []
    done_all = 0
    for b in t["books"]:
        st = load_book(root, b["id"])
        viewed = set(st["viewed"])
        done = sum(str(p) in viewed for p in b["pages"])
        done_all += done
        notes = Counter(n.get("page") for n in st["notes"])
        n_notes = sum(notes[p] for p in b["pages"])
        first = next((p for p in b["pages"] if str(p) not in viewed), None)
        cells = "".join(
            f'<a href="../../books/{b["id"]}/read?review=1#pdf-{p}"'
            f' class="{"done" if str(p) in viewed else ""}"'
            f' title="{notes[p]} замеч.">{p}{"·" * min(notes[p], 3)}</a>'
            for p in b["pages"]
        )
        go = (
            f'<a class="go" href="../../books/{b["id"]}/read?review=1#pdf-{first}">'
            f"{'Продолжить' if done else 'Читать'} с этого места (стр. {first})</a>"
            if first
            else "<b>Просмотрено ✓</b>"
        )
        parts.append(
            f'<div class="book"><b>{E(b["title"] or b["id"])}</b>'
            f'<br><span class="muted">страницы PDF {b["pages"][0]}–{b["pages"][-1]};'
            f" просмотрено {done} из {len(b['pages'])}, замечаний {n_notes}</span>"
            f'<div class="pages">{cells}</div>{go}</div>'
        )
    body = (
        f'<p><a href="../">← задания вычитки</a> · <a href="../../">pdf2fb2</a></p>'
        f"<h1>Вычитка: {E(t['name'])}</h1>"
        f'<p>Просмотрено <progress value="{done_all}" max="{total}"></progress>'
        f" {done_all} из {total} страниц.</p>{HELP}{''.join(parts)}"
        f'<p class="muted"><a href="notes.json">notes.json</a> — все замечания задания</p>'
    )
    return _page(f"Вычитка: {t['name']}", body)


# --- задание: выбор книг и страниц (лаборатория) ------------------------------------------------

SAMPLES = Path("~/books/samples").expanduser()
REFERENCE = Path("~/books/reference").expanduser()
JUDGE_RUN = Path("~/books/judge/runs/full3-gemini-3.8-flash-low.json").expanduser()
WORK = Path("~/books/bench-runs/work").expanduser()

# срезы рабочего и справочного наборов (holdout6 не берётся: его не читают). По книге из
# среза, потом ещё одна из случайного среза. Сканы без своего текстового слоя не берутся:
# карта мест (проверка показа) строится по тексту PDF.
STRATA = {
    "ru-книга": [
        "ru-mccme-mathematica",
        "ru-uspensky-trudy-kn1",
        "ru-gindikin-rasskazy",
        "ru-mccme-zvonkin-malyshi",
        "ru-novokreshenov",
        "ru-matpros-37",
        "Brayant_Kompyuternye-sistemy-arhitektura-i-programmirovanie.684264",
        "51996537",
    ],
    "ru-викитека": ["ws-nizovoy-yazychniki-1922-p21-60", "ws-istochniki-malorossii-1859-p244-259"],
    "en-книга": [
        "gut-33283-calculus-made-easy",
        "gut-41572-golden-bough-4",
        "en-lessig-free-culture",
        "en-grinstead-snell-probability",
        "gut-35434-above-the-snow-line",
        "gut-55225-victor-serenus",
        "gut-30155-einstein-relativity",
    ],
    "учебник": ["openstax-intro-philosophy"],
    "статья": [
        "arxiv-1706.03762",
        "arxiv-1502.03167-batchnorm",
        "arxiv-1905.07812",
        "arxiv-2003.10935",
        "arxiv-1801.04109",
        "arxiv-1501.04715",
    ],
    "gutenberg-эталон": [
        "gut-39273-european-morals-1",
        "gut-36227-der-fremde",
        "gut-25623-barbarians",
        "gut-26373-non-euclidean",
        "gut-69914-electricity",
        "gut-19237-divine-civilization",
        "gut-39573-germania",
        "gut-7825-archimedes-method",
        "gut-19153-antient-mythology-1",
    ],
}
KINDS = ("judge", "bad", "random")  # где судья нашёл беды; где эталон или проверки; случайно
MAX_MB = 60
MAX_PAGES = 700


def find_pdf(book: str) -> Path | None:
    for base in (SAMPLES, REFERENCE / "pdf"):
        found = sorted(base.rglob(f"{book}.pdf"))
        if found:
            return found[0]
    return None


def signals(book: str, pdf: Path, run_rows: list[dict], work: Path = WORK) -> dict[int, set[str]]:
    """Страница → что о ней известно плохого: `judge` (судья что-то назвал в полном замере),
    `truth` (эталон справочного набора: разрывы, склейки, пропуски), `assert` (утверждение о
    странице), `report` (⚠️/❌-проверка отчёта упоминает страницу)."""
    out: dict[int, set[str]] = defaultdict(set)
    for r in run_rows:
        s = r["sample"]
        if s["book"] != book or s["kind"] not in ("base", "ref", "assert"):
            continue
        if r["verdict"].get("findings"):
            out[s["page"]].add("judge")
    gold = REFERENCE / "gold" / f"{book}.json"
    fb2 = Path("~/books/judge/ref").expanduser() / f"{book}.fb2"
    if gold.exists() and fb2.exists():
        from pdf2fb2.lab import judgeeval as je

        g = json.loads(gold.read_text(encoding="utf-8"))
        for p, t in je.page_truth(fb2, g).items():
            if p > 0 and t["words"] >= je.MIN_PAGE_WORDS:
                bad, _ = je.truth_groups(t, g.get("slice", ""))
                if bad:
                    out[p].add("truth")
        for (bk, p), _ in je.ASSERTED.items():
            if bk == book:
                out[p].add("assert")
    for a in (SAMPLES / "assertions", REFERENCE / "assertions"):
        f = a / f"{book}.txt"
        if f.exists():
            for ln in f.read_text(encoding="utf-8").splitlines():
                m = re.match(r"^(\d+)(?:-(\d+))?\s", ln)
                if m:
                    for p in range(int(m[1]), int(m[2] or m[1]) + 1):
                        out[p].add("assert")
    from pdf2fb2.pipeline import job_id

    rep = work / job_id(pdf) / "bench" / "book.report.md"
    if rep.exists():
        for p in report_pages(rep.read_text(encoding="utf-8")):
            out[p].add("report")
    return dict(out)


def best_window(
    n_pages: int, score: dict[int, int], rng: random.Random, size: int = WINDOW_MAX
) -> tuple[int, int]:
    """Начало окна из `size` страниц с наибольшей суммой `score` (равные — случайно) и сумма.
    Первая страница книги не берётся (обложка, титул)."""
    lo = 2
    hi = max(lo, n_pages - size + 1)
    best: list[int] = []
    top = -1
    for a in range(lo, hi + 1):
        v = sum(score.get(p, 0) for p in range(a, a + size))
        if v > top:
            best, top = [a], v
        elif v == top:
            best.append(a)
    return rng.choice(best), top


def choose(seed: int = 2026122415, books: int = BOOKS, run: Path = JUDGE_RUN) -> list[dict]:
    """Книги и окна страниц задания (без проверки показа: её делает `prepare` по книге
    сервиса). По книге из каждого среза и ещё одна; вид окна — по кругу из KINDS (если у книги
    нет нужных сигналов — следующий вид)."""
    import pymupdf

    rng = random.Random(seed)
    rows = json.loads(run.read_text(encoding="utf-8")) if run.exists() else []
    strata = list(STRATA)
    order = strata + [rng.choice([s for s in strata if len(STRATA[s]) > 1])]
    order = order[:books]
    kinds = [KINDS[i % len(KINDS)] for i in range(len(order))]
    rng.shuffle(kinds)
    used: set[str] = set()
    out = []
    for stratum, kind in zip(order, kinds, strict=True):
        cands = []
        for b in STRATA[stratum]:
            pdf = find_pdf(b)
            if b in used or pdf is None or pdf.stat().st_size > MAX_MB * 1e6:
                continue
            cands.append((b, pdf))
        rng.shuffle(cands)
        infos = []
        for b, pdf in cands:
            with pymupdf.open(pdf) as d:
                n = len(d)
            if n > MAX_PAGES or n < WINDOW + 1:
                continue
            infos.append((b, pdf, n, signals(b, pdf, rows)))
        if not infos:
            continue
        # книга, у которой есть сигналы нужного вида, — первой
        want_of = {"judge": {"judge"}, "bad": {"truth", "assert", "report"}, "random": set()}
        fit = [
            x for x in infos if kind == "random" or any(s & want_of[kind] for s in x[3].values())
        ]
        b, pdf, n, sig = (fit or infos)[0]
        got = None
        for k in KINDS[KINDS.index(kind) :] + KINDS[: KINDS.index(kind)]:
            if k == "random":
                got = (k, rng.randint(2, max(2, n - WINDOW_MAX + 1)))
                break
            score = {p: len(s & want_of[k]) for p, s in sig.items() if s & want_of[k]}
            if score:
                got = (k, best_window(n, score, rng)[0])
                break
        assert got is not None
        k, a = got
        pages = list(range(a, min(n, a + WINDOW_MAX - 1) + 1))
        used.add(b)
        out.append(
            {
                "book": b,
                "pdf": str(pdf),
                "stratum": stratum,
                "kind": k,
                "candidates": pages,
                "signals": {str(p): sorted(sig.get(p, ())) for p in pages if sig.get(p)},
                "n_pages": n,
            }
        )
    return out


# --- задание: проверка показа, судья, правда (лаборатория) ---------------------------------------

FB = "{http://www.gribuser.ru/xml/fictionbook/2.0}"
DATA = Path("/srv/pdf2fb2/data")  # данные выложенного сервиса (читать можно, писать — нет)
AGREE_MIN = 0.6  # доля блоков страницы, у которых PDF рядом показывает ту же страницу
NOTE_NEAR = 1  # замечание и находка — один блок карты мест или соседние


def reader_paths(fb2: Path, smap: dict) -> list[str]:
    """`data-s` просмотра → путь элемента в FB2 — тот же обход, что в `reader.render`."""
    from lxml import etree

    want = {p for p, _ in smap.get("els") or []}
    tree = etree.parse(str(fb2), etree.XMLParser(huge_tree=True))
    return [tree.getpath(el) for el in tree.getroot().iter(f"{FB}*") if tree.getpath(el) in want]


class BookIndex:
    """Книга сервиса в лаборатории: карта мест (`placemap`) и соответствие `data-s` просмотра
    блокам карты — чтобы замечание (data-s, смещение) знало свой блок и страницу PDF."""

    def __init__(self, pdf: Path, fb2: Path, smap: dict | None, pm) -> None:
        self.pdf, self.fb2, self.pm = pdf, fb2, pm
        self.smap = smap or {"els": []}
        tree = pm.tree
        self.unit_of_path: dict[str, int] = {}
        for i, u in enumerate(pm.units):
            path = tree.getpath(u.el)
            self.unit_of_path[path] = i
            if u.title:  # data-s заголовка может стоять на любом его <p>
                for p in u.el.getparent():
                    self.unit_of_path.setdefault(tree.getpath(p), i)
        self.paths = reader_paths(fb2, self.smap) if smap else []
        self.texts = [
            " ".join("".join(p.itertext()) for p in u.el.getparent() if p.tag == f"{FB}p")
            if u.title
            else "".join(u.el.itertext())
            for u in pm.units
        ]

    def unit(self, s: int | None) -> int | None:
        if s is None or not 0 <= s < len(self.paths):
            return None
        return self.unit_of_path.get(self.paths[s])

    def reader_pages(self, s: int) -> set[int]:
        rs = self.smap["els"][s][1] if 0 <= s < len(self.smap["els"]) else []
        return {r[0] + 1 for r in rs}

    def page_at(self, i: int, offset: int | None) -> int | None:
        """Страница PDF знака `offset` блока `i` по карте мест (None — не знаем)."""
        u = self.pm.units[i]
        if not u.tokens:
            ps = sorted(self.pm.pages_of(i))
            return ps[0] if ps else None
        k = 0
        if offset is not None:
            k = max((j for j, o in enumerate(u.offsets) if o <= offset), default=0)
        for d in range(len(u.pages)):
            for j in (k - d, k + d):
                if 0 <= j < len(u.pages) and u.pages[j] is not None:
                    return u.pages[j]
        ps = sorted(self.pm.pages_of(i))
        return ps[0] if ps else None

    def locate(self, quote: str, idx: list[int]) -> int | None:
        """Блок места `idx`, в тексте которого есть цитата (без пробелов и знаков)."""
        from pdf2fb2.text import squash

        q = squash(quote)
        if len(q) < 4:
            return None
        for i in idx:
            if q in squash(self.texts[i]):
                return i
        frags = [f for f in (squash(x) for x in re.split(r"…|\.\.\.|\|", quote)) if len(f) >= 4]
        for i in idx:
            if frags and all(f in squash(self.texts[i]) for f in frags):
                return i
        return None

    def agree(self, page: int, idx: list[int]) -> tuple[float | None, int]:
        """Доля блоков страницы `page`, у которых карта просмотра (PDF рядом) тоже
        показывает эту страницу; сколько блоков проверено."""
        by_unit: dict[int, set[int]] = defaultdict(set)
        for s, path in enumerate(self.paths):
            i = self.unit_of_path.get(path)
            if i is not None:
                by_unit[i] |= self.reader_pages(s)
        own = [i for i in idx if page in self.pm.pages_of(i) and i in by_unit]
        if not own:
            return None, 0
        return round(sum(page in by_unit[i] for i in own) / len(own), 3), len(own)


def service_book(data: Path, book_id: str) -> tuple[Path, Path, dict | None, Path]:
    """FB2, PDF, карта просмотра и отчёт книги из папки данных сервиса."""
    fb2 = data / "books" / f"{book_id}.fb2"
    pdf = data / "inbox" / f"{book_id}.pdf"
    m = data / "books" / f"{book_id}.pages.json"
    smap = json.loads(m.read_text(encoding="utf-8")) if m.exists() else None
    return fb2, pdf, smap, data / "books" / f"{book_id}.report.md"


def _truth(book: str, fb2: Path) -> dict[int, list[str]]:
    """Классы правды эталона по страницам книги сервиса (только справочный набор)."""
    from pdf2fb2.lab import judgeeval as je

    gold = REFERENCE / "gold" / f"{book}.json"
    if not gold.exists():
        return {}
    g = json.loads(gold.read_text(encoding="utf-8"))
    out = {}
    for p, t in je.page_truth(fb2, g).items():
        if (
            p > 0
            and t["words"] >= je.MIN_PAGE_WORDS
            and t["matched"] >= je.MIN_MATCHED * t["words"]
        ):
            bad, known = je.truth_groups(t, g.get("slice", ""))
            out[p] = {"classes": sorted({REF_CLASS[x] for x in bad}), "known": known}
    return out


def make(
    out: Path,
    data: Path = DATA,
    seed: int = 2026122415,
    judge: bool = True,
    log=print,
) -> dict:
    """Задание вычитки в папке `out`: `task.json` (уходит в сервис: книги и страницы) и
    `key.json` (остаётся в лаборатории: сигналы выбора, проверка показа по страницам, находки
    судьи на книге сервиса, страницы отчёта, правда эталона). Книги берутся из данных сервиса
    (`data`): каждая страница проходит проверку показа — места по карте мест
    (`placemap.check_place`) и согласие с картой просмотра (PDF рядом показывает ту же
    страницу); не прошедшие в задание не идут."""
    out.mkdir(parents=True, exist_ok=True)
    return _build(out, choose(seed), data, judge, {"seed": seed}, log)


def make_book(
    out: Path,
    book_id: str,
    pages: list[int],
    label: str = "",
    data: Path = DATA,
    judge: bool = True,
    log=print,
) -> dict:
    """Задание из одной книги сервиса и страниц подряд (человек читает книгу с начала, судья
    смотрит те же страницы): та же проверка показа и судья, что у `make`. `label` — имя книги
    для судьи (порядок картинок и кэш запросов зависят от него)."""
    out.mkdir(parents=True, exist_ok=True)
    fb2, pdf, _, _ = service_book(data, book_id)
    b = {
        "book": label or book_id,
        "pdf": str(pdf),
        "stratum": "",
        "kind": "book",
        "candidates": sorted(pages),
        "signals": {},
        "n_pages": 0,
        "id": book_id,
    }
    return _build(out, [b], data, judge, {"book": book_id}, log, window=len(pages))


def _build(
    out: Path, plan: list[dict], data: Path, judge: bool, meta: dict, log, window: int = WINDOW
) -> dict:
    from pdf2fb2.lab import judge as jg
    from pdf2fb2.llm.client import Client
    from pdf2fb2.pipeline import job_id

    client = Client() if judge else None
    classes = jg.class_list()
    books, key = [], {**meta, "made": _now(), "data": str(data), "books": {}}
    with jg.Renderer() as r:
        for b in plan:
            bid = b.get("id") or job_id(Path(b["pdf"]))
            fb2, pdf, smap, rep = service_book(data, bid)
            if not fb2.exists() or not pdf.exists():
                log(f"{b['book']}: книги {bid} в сервисе нет — пропуск (загрузите PDF)")
                continue
            texts = r.texts(pdf)
            pm = r.book_map(pdf, fb2)
            ix = BookIndex(pdf, fb2, smap, pm)
            report = report_pages(rep.read_text(encoding="utf-8")) if rep.exists() else {}
            truth = _truth(b["book"], fb2)
            pages: dict[str, dict] = {}
            kept: list[int] = []
            for p in b["candidates"]:
                if len(kept) >= window:
                    break
                pair = r.pair(pdf, fb2, p)
                idx = pm.place(p)
                agree, n_agree = ix.agree(p, idx)
                ok = bool(pair.blocks) and pair.check.get("ok", True)
                why = "" if pair.blocks else "места нет"
                if not pair.check.get("checked", True):
                    ok, why = False, pair.check.get("reason", "")
                elif not pair.check.get("ok", True):
                    why = pair.check.get("reason", "")
                if ok and smap and n_agree >= 2 and agree is not None and agree < AGREE_MIN:
                    ok, why = False, f"PDF рядом: блоки страницы на другой странице ({agree})"
                info = {
                    "ok": ok,
                    "why": why,
                    "check": pair.check,
                    "agree": agree,
                    "units": [idx[0], idx[-1]] if idx else None,
                    "signals": b["signals"].get(str(p), []),
                    "report": sorted(report.get(p, set())),
                    "truth": truth.get(p),
                }
                if ok and client is not None:
                    near = "\n".join(texts[i] for i in (p - 2, p - 1, p) if 0 <= i < len(texts))
                    v = jg.judge_pair(client, pair, b["book"], near, classes)
                    info["judge"] = {
                        "error": v.error,
                        "cost": v.cost,
                        "findings": [
                            {**f.__dict__, "unit": ix.locate(f.where, idx)} for f in v.findings
                        ],
                    }
                pages[str(p)] = info
                if ok:
                    kept.append(p)
                mark = "✓" if ok else f"✗ {why}"
                cls = ",".join(f["cls"] for f in info.get("judge", {}).get("findings", []))
                log(f"{b['book']} стр. {p}: {mark} {cls}")
            if not kept:
                continue
            books.append({"id": bid, "title": _title(fb2, bid) or b["book"], "pages": kept})
            key["books"][bid] = {
                **b,
                "id": bid,
                "fb2_sha": _sha(fb2),
                "pages": pages,
                "kept": kept,
            }
    task = {"version": VERSION, "name": out.name, "made": _now(), "books": books}
    (out / "task.json").write_text(json.dumps(task, ensure_ascii=False, indent=1), "utf-8")
    (out / "key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), "utf-8")
    n = sum(len(b["pages"]) for b in books)
    cost = sum(
        pg.get("judge", {}).get("cost", 0)
        for b in key["books"].values()
        for pg in b["pages"].values()
    )
    log(f"задание: {len(books)} книг, {n} страниц; судья ${cost:.3f} → {out}")
    return task


def _sha(p: Path) -> str:
    import hashlib

    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def _title(fb2: Path, bid: str = "") -> str:
    """«Название — авторы» книги сервиса; без названия (у книги — id задания) — пусто."""
    from pdf2fb2.output.fb2 import read_meta

    t, a = read_meta(fb2)
    if not t or t == bid:
        return ""
    return f"{t} — {a}" if a else t


def push(folder: Path, server: str) -> str:
    import urllib.request

    name = folder.name
    req = urllib.request.Request(
        server.rstrip("/") + f"/api/review/{name}",
        data=(folder / "task.json").read_bytes(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()
    return server.rstrip("/") + f"/review/{name}/"


def pull(folder: Path, server: str) -> Path:
    import urllib.request

    with urllib.request.urlopen(server.rstrip("/") + f"/review/{folder.name}/notes.json") as r:
        data = r.read()
    json.loads(data)
    (folder / "notes.json").write_bytes(data)
    return folder / "notes.json"


# --- находки судьи слоем: привязка к просмотру (лаборатория) ------------------------------------


def finding_id(book: str, page: int, f: dict) -> str:
    """Постоянный id находки судьи: книга, страница, класс, цитата."""
    import hashlib

    key = f"{book}|{page}|{f['cls']}|{f.get('where', '')}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def quote_span(text: str, quote: str) -> tuple[int, int] | None:
    """Место цитаты судьи в тексте элемента (знаки `itertext`, как у `textContent` просмотра):
    слова цитаты подряд, пробелы между ними любые; «…» делит цитату на куски, идущие по порядку.
    Не нашлась — None (тогда находка относится ко всему блоку)."""
    parts = [x.strip() for x in re.split(r"…|\.\.\.", quote) if len(x.strip()) >= 2]
    first, pos = None, 0
    for part in parts:
        toks = re.findall(r"\w+|[^\w\s]", part)
        if not toks:
            continue
        m = re.compile(r"\s*".join(re.escape(t) for t in toks)).search(text, pos)
        if m is None:
            return None
        first = m.start() if first is None else first
        pos = m.end()
    return (first, pos) if first is not None else None


def layer(folder: Path, data: Path = DATA) -> dict[str, dict]:
    """Находки судьи задания (`key.json`) → слой для просмотра по книгам: data-s элемента,
    смещения цитаты в нём, страница PDF, класс с русским названием. Находка без блока
    (цитата только из PDF: «потерян текст») — ко всему первому блоку своей страницы."""
    from pdf2fb2.lab import placemap
    from pdf2fb2.lab.judge import class_list, pdf_page_texts

    names = {c[0]: c[1] for c in class_list()}
    key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
    out = {}
    for bid, b in key["books"].items():
        fb2, pdf, smap, _ = service_book(data, bid)
        sha = _sha(fb2)
        if b.get("fb2_sha") and b["fb2_sha"] != sha:
            raise ValueError(f"{bid}: FB2 сервиса не тот, что при сборке задания — пересоберите")
        pm = placemap.build(fb2, pdf_page_texts(pdf))
        ix = BookIndex(pdf, fb2, smap, pm)
        first_s: dict[int, int] = {}
        for si in range(len(ix.paths)):
            u = ix.unit_of_path.get(ix.paths[si])
            if u is not None:
                first_s.setdefault(u, si)
        found = []
        for p in b["kept"]:
            j = b["pages"][str(p)].get("judge") or {}
            own = [i for i in pm.place(p) if p in pm.pages_of(i)] or pm.place(p)
            for f in j.get("findings") or []:
                u = f.get("unit")
                whole = u is None
                if whole:
                    u = own[0] if own else None
                span = None
                if not whole and not pm.units[u].title:
                    span = quote_span(ix.texts[u], f.get("where", ""))
                found.append(
                    {
                        "id": finding_id(bid, p, f),
                        "s": first_s.get(u) if u is not None else None,
                        "start": span[0] if span else None,
                        "end": span[1] if span else None,
                        "page": p,
                        "cls": f["cls"],
                        "name": names.get(f["cls"], f["cls"]),
                        "note": f.get("note", ""),
                        "where": f.get("where", ""),
                        "pdf": whole,
                    }
                )
        out[bid] = {
            "version": VERSION,
            "book": bid,
            "fb2_sha": sha,
            "model": key.get("model", ""),
            "made": _now(),
            "pages": b["kept"],
            "findings": found,
        }
    (folder / "layer.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    return out


def push_layer(folder: Path, server: str, data: Path = DATA) -> list[str]:
    """Слой находок судьи — в сервис (`POST api/judge/<книга>`); ответы человека сохраняются."""
    import urllib.request

    urls = []
    for bid, lay in layer(folder, data).items():
        req = urllib.request.Request(
            server.rstrip("/") + f"/api/judge/{bid}",
            data=json.dumps(lay, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp.read()
        urls.append(f"{server.rstrip('/')}/books/{bid}/read?review=1 ({len(lay['findings'])})")
    return urls


# --- раскладка замечаний по классам (модель) -------------------------------------------------

STAGE = "notes"
CONFIDENT = 0.7  # ниже — вопрос человеку
NEW, NONE = "NEW", "NONE"

CLS_SYSTEM = """Ты помогаешь разложить замечания корректора по классам каталога дефектов.
Программа сделала из PDF электронную книгу (FB2). Человек читал книгу рядом со страницей PDF
и своими словами записал, что не так. Твоя задача — понять, о каком дефекте он говорит, и
назвать класс каталога. Опирайся на замечание и на картинки; не придумывай беды, о которых
человек не писал."""

CLS_PROMPT = """{order}

На картинке книги место, к которому относится замечание, выделено красным (весь блок —
красной рамкой). Части абзацев с соседних страниц — серым с меткой.

Замечание человека: «{text}»{severity}
{target}

Классы каталога (поле "class" — id):
{classes}

Одно замечание может описывать несколько бед — тогда несколько классов, главный первым.
Если беда настоящая, но ни один класс не подходит, — класс "NEW" и предложение нового
класса (название и описание в стиле каталога). Если замечание не о дефекте книги (о самом
просмотрщике, вопрос, похвала) или беды на картинках не видно совсем — класс "NONE".

Верни JSON:
{{"classes": [{{"class": "id из списка, NEW или NONE", "confidence": 0.0–1.0,
  "why": "одно предложение: почему этот класс"}}],
 "new": null или {{"name": "...", "description": "..."}}}}"""


def _cls_prompt(note: dict, classes: list, order: str, unit_text: str) -> str:
    from pdf2fb2.lab.judge import ORDER

    sev = {"blocker": " (человек отметил: мешает читать)", "minor": " (человек отметил: мелочь)"}
    if note.get("start") is not None and note.get("quote"):
        target = f"Выделенный текст: «{note['quote']}»\nАбзац целиком: «{unit_text[:1500]}»"
    else:
        target = f"Замечание ко всему абзацу: «{(unit_text or note.get('quote') or '')[:1500]}»"
    return CLS_PROMPT.format(
        order=ORDER[order],
        text=note["text"],
        severity=sev.get(note.get("severity") or "", ""),
        target=target,
        classes="\n".join(f"- {i}: {n}. {d}" for i, n, d in classes),
    )


def parse_classes(raw: object, known: set[str]) -> tuple[list[dict], dict | None, list[str]]:
    """Ответ модели → [{"class", "confidence", "why"}], предложение нового класса, отброшенное."""
    if isinstance(raw, list):
        raw = {"classes": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("classes"), list):
        return [], None, ["ответ не по схеме: нет списка classes"]
    out, dropped, seen = [], [], set()
    for x in raw["classes"][:6]:
        if not isinstance(x, dict):
            dropped.append("не объект")
            continue
        c = str(x.get("class") or "").strip().upper().split(":")[0].split(" ")[0]
        if c not in known | {NEW, NONE}:
            dropped.append(f"класс не из списка: {x.get('class')!r}")
            continue
        if c in seen:
            continue
        seen.add(c)
        try:
            conf = max(0.0, min(1.0, float(x.get("confidence", 0))))
        except (TypeError, ValueError):
            conf = 0.0
        out.append({"class": c, "confidence": round(conf, 2), "why": str(x.get("why") or "")[:300]})
    new = raw.get("new") if isinstance(raw.get("new"), dict) else None
    if new is not None:
        new = {
            "name": str(new.get("name") or "")[:120],
            "description": str(new.get("description") or "")[:400],
        }
    if any(x["class"] == NEW for x in out) and not (new and new["name"]):
        dropped.append("NEW без предложения класса")
    return out, new, dropped


def is_question(item: dict) -> bool:
    cs = item.get("classes") or []
    return (
        not cs
        or any(x["class"] in (NEW, NONE) for x in cs)
        or any(x["confidence"] < CONFIDENT for x in cs)
    )


def resolve(note: dict, ix: BookIndex) -> tuple[int | None, int | None]:
    """Блок карты мест и страница PDF замечания: по data-s и смещению; если data-s нет —
    по цитате на странице просмотра."""
    i = ix.unit(note.get("s"))
    page = note.get("page")
    if i is None and note.get("quote") and page:
        i = ix.locate(note["quote"], ix.pm.place(page))
    if i is not None:
        page = ix.page_at(i, note.get("start")) or page
    return i, page


def classify(
    folder: Path,
    data: Path = DATA,
    export: dict | None = None,
    client=None,
    renderer=None,
    log=print,
) -> list[dict]:
    """Замечания задания (`notes.json` из `pull`) → классы: `classified.json` и вопросы
    человеку `questions.md`. Уже разложенные (тот же текст) не пересчитываются."""
    from pdf2fb2.lab import judge as jg
    from pdf2fb2.llm.client import Client, LLMError

    export = export or json.loads((folder / "notes.json").read_text(encoding="utf-8"))
    kp = folder / "key.json"
    key = json.loads(kp.read_text(encoding="utf-8")) if kp.exists() else {"books": {}}
    prev_path = folder / "classified.json"
    prev = {}
    if prev_path.exists():
        for x in json.loads(prev_path.read_text(encoding="utf-8")):
            prev[(x["book"], x["id"], x["text"])] = x
    classes = jg.class_list()
    known = {c[0] for c in classes}
    client = client or Client()
    own = renderer is None
    r = renderer or jg.Renderer().__enter__()
    out = []
    try:
        for b in export["books"]:
            st = export["state"].get(b["id"]) or {"notes": []}
            if not st["notes"]:
                continue
            fb2, pdf, smap, _ = service_book(data, b["id"])
            sha = key["books"].get(b["id"], {}).get("fb2_sha")
            if sha and sha != _sha(fb2):
                # книгу пересобрали после задания: data-s замечаний могли уйти к другим блокам
                log(f"{b['id']}: FB2 сервиса не тот, что при сборке задания — места сверить")
            ix = BookIndex(pdf, fb2, smap, r.book_map(pdf, fb2))
            for note in st["notes"]:
                k = (b["id"], note["id"], note["text"])
                if k in prev and not prev[k].get("error"):
                    out.append(prev[k])
                    continue
                i, page = resolve(note, ix)
                item = {
                    "book": b["id"],
                    "title": b.get("title", ""),
                    "id": note["id"],
                    "text": note["text"],
                    "quote": note.get("quote", ""),
                    "severity": note.get("severity", ""),
                    "page": page,
                    "unit": i,
                    "classes": [],
                    "new": None,
                    "dropped": [],
                    "cost": 0.0,
                    "error": "",
                }
                if not page:
                    item["error"] = "страница замечания не найдена"
                    out.append(item)
                    continue
                mark = (i, note.get("start"), note.get("end")) if i is not None else None
                pair = r.pair(pdf, fb2, page, mark)
                order = jg.order_for(b["id"], page, note["id"])
                prompt = _cls_prompt(note, classes, order, ix.texts[i] if i is not None else "")
                images = (
                    [pair.pdf_png, pair.book_png]
                    if order == "pdf-first"
                    else [pair.book_png, pair.pdf_png]
                )
                try:
                    resp = client.chat(
                        STAGE, prompt, system=CLS_SYSTEM, images=[x for x in images if x]
                    )
                    item["cost"] = resp.cost
                    item["classes"], item["new"], item["dropped"] = parse_classes(
                        resp.json(), known
                    )
                except (LLMError, json.JSONDecodeError, ValueError) as e:
                    item["error"] = f"{type(e).__name__}: {str(e)[:200]}"
                log(
                    f"{b['id']} стр. {page} «{note['text'][:50]}» → "
                    + (
                        item["error"]
                        or ", ".join(f"{x['class']} {x['confidence']}" for x in item["classes"])
                    )
                )
                out.append(item)
    finally:
        if own:
            r.__exit__(None, None, None)
    prev_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    (folder / "questions.md").write_text(questions_md(out, classes), "utf-8")
    return out


def questions_md(items: list[dict], classes: list | None = None) -> str:
    """Спорное — человеку: «да/нет» на предложенный класс."""
    names = {c[0]: c[1] for c in classes or []}
    qs = [x for x in items if is_question(x) or x.get("error")]
    lines = [
        "# Вопросы по замечаниям вычитки",
        "",
        f"Разложено {len(items)} замечаний, спорных {len(qs)}. Ответ — строка в `answers.txt`",
        "рядом: `<id> да`, `<id> нет` или `<id> <класс>` (например `a1b2c3d4 T7`).",
        "",
    ]
    for x in qs:
        cs = x.get("classes") or []
        special = {NEW: "новый класс", NONE: "не дефект книги"}
        prop = "; ".join(
            f"**{c['class']}** «{names.get(c['class'], special.get(c['class'], ''))}»"
            f" ({c['confidence']}: {c['why']})"
            for c in cs
        ) or (x.get("error") or "класс не назван")
        new = (
            f"\n  Предложение класса: «{x['new']['name']}» — {x['new']['description']}"
            if x.get("new")
            else ""
        )
        lines.append(
            f"- `{x['id']}` {x.get('title') or x['book']}, стр. {x.get('page')}: «{x['text']}»"
            f"\n  Предлагаю: {prop}. Да / нет?{new}"
        )
    return "\n".join(lines) + "\n"


def final_classes(
    items: list[dict], answers: Path | None = None
) -> dict[tuple[str, str], set[str]]:
    """Классы замечаний с ответами человека: `да` — как предложено, `нет` — без класса,
    `<класс>` — его. Без ответа на спорное — классы с уверенностью ≥ CONFIDENT."""
    ans: dict[str, str] = {}
    if answers is not None and answers.exists():
        for ln in answers.read_text(encoding="utf-8").splitlines():
            parts = ln.split("#")[0].split()
            if len(parts) >= 2:
                ans[parts[0]] = " ".join(parts[1:])
    out = {}
    for x in items:
        cs = [c for c in x.get("classes") or [] if c["class"] not in (NEW, NONE)]
        a = ans.get(x["id"], "").strip()
        if a.lower() in ("да", "yes", "y"):
            got = {c["class"] for c in cs}
        elif a.lower() in ("нет", "no", "n"):
            got = set()
        elif a:
            got = {c.strip().upper() for c in re.split(r"[,\s]+", a) if c.strip()}
        else:
            got = {c["class"] for c in cs if c["confidence"] >= CONFIDENT}
        out[(x["book"], x["id"])] = got
    return out


# --- замер: судья и отчёт против замечаний --------------------------------------------------


def score(folder: Path, answers: Path | None = None) -> dict:
    """Находки судьи и страницы отчёта против разложенных замечаний на просмотренных
    страницах задания. Совпадение — та же страница, тот же или соседний блок карты мест (у
    отчёта — страница) и класс той же семьи (`judgeeval.FAMILY`; строго — тот же класс)."""
    key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
    export = json.loads((folder / "notes.json").read_text(encoding="utf-8"))
    items = json.loads((folder / "classified.json").read_text(encoding="utf-8"))
    final = final_classes(items, answers or folder / "answers.txt")
    # правда человека: (книга, страница) → [(блок, класс, id замечания)]
    human: dict[tuple[str, int], list[tuple[int | None, str, str]]] = defaultdict(list)
    for x in items:
        for c in final.get((x["book"], x["id"]), set()):
            if x.get("page"):
                human[(x["book"], x["page"])].append((x.get("unit"), c, x["id"]))
    viewed: list[tuple[str, int]] = []
    for bid, b in key["books"].items():
        seen = set((export["state"].get(bid) or {}).get("viewed", {}))
        viewed += [(bid, p) for p in b["kept"] if str(p) in seen]

    def near(a, b) -> bool:
        return a is None or b is None or abs(a - b) <= NOTE_NEAR

    res: dict = {
        "pages_task": sum(len(b["kept"]) for b in key["books"].values()),
        "pages_viewed": len(viewed),
        "notes": len(items),
        "notes_on_viewed": sum(len(human[v]) for v in viewed),
        "human_classes": dict(Counter(c for v in viewed for _, c, _ in human[v]).most_common()),
        "pages_clean": sum(1 for v in viewed if not human[v]),
        "sources": {},
        "missed_by_human": [],
    }
    verdicts = {bid: (export["state"].get(bid) or {}).get("verdicts", {}) for bid in key["books"]}
    vcount: dict[str, Counter] = defaultdict(Counter)
    for src in ("judge", "report"):
        per: dict[str, Counter] = defaultdict(Counter)
        page_any = Counter()
        for bid, p in viewed:
            info = key["books"][bid]["pages"][str(p)]
            if src == "judge":
                if "judge" not in info or info["judge"].get("error"):
                    continue
                claims = [(f.get("unit"), f["cls"], f) for f in info["judge"]["findings"]]
            else:
                claims = [(None, c, None) for c in info.get("report") or []]
            # ответ человека на находку судьи: yes — верна (это беда, найденная судьёй), no —
            # ложная, unsure — не считается; без ответа — совпадение с замечаниями по месту
            ans = {}
            for _, c, f in claims:
                if f is not None:
                    v = verdicts[bid].get(finding_id(bid, p, f), {}).get("verdict", "")
                    ans[id(f)] = v
                    vcount[c][v or "none"] += 1
            yes = [(u, c) for u, c, f in claims if f is not None and ans[id(f)] == "yes"]
            live = [(u, c, f) for u, c, f in claims if f is None or ans[id(f)] in ("", "yes")]
            h = human[(bid, p)]
            # замечание рядом с подтверждённой находкой той же семьи — та же беда, не вторая
            h_rest = [x for x in h if not any(c in family(x[1]) and near(u, x[0]) for u, c in yes)]
            page_any["n"] += 1
            page_any["claims"] += bool(live)
            page_any["bad"] += bool(h or yes)
            page_any["tp"] += bool(live) and bool(h or yes)
            for u, c, f in claims:
                v = ans.get(id(f), "") if f is not None else ""
                if v == "unsure":
                    per[c]["unsure"] += 1
                    continue
                fam = family(c)
                per[c]["claims"] += 1
                if v:
                    per[c]["tp"] += v == "yes"
                    per[c]["tp_family"] += v == "yes"
                    if v == "yes":
                        per[c]["pos"] += 1
                        per[c]["hit"] += 1
                        per[c]["hit_family"] += 1
                    continue
                per[c]["tp"] += any(hc == c and near(u, hu) for hu, hc, _ in h)
                ok_fam = any(hc in fam and near(u, hu) for hu, hc, _ in h)
                per[c]["tp_family"] += ok_fam
                if src == "judge" and not any(near(u, hu) for hu, _, _ in h):
                    res["missed_by_human"].append(
                        {"book": bid, "page": p, "class": c, "where": f["where"], "note": f["note"]}
                    )
            for hu, hc, _ in h_rest:
                fam = family(hc)
                per[hc]["pos"] += 1
                per[hc]["hit"] += any(c == hc and near(u, hu) for u, c, _ in live)
                per[hc]["hit_family"] += any(c in fam and near(u, hu) for u, c, _ in live)

        def r(a, b):
            return round(a / b, 3) if b else None

        res["sources"][src] = {
            "pages": page_any["n"],
            "any": {
                "precision": r(page_any["tp"], page_any["claims"]),
                "recall": r(page_any["tp"], page_any["bad"]),
                "claims": page_any["claims"],
                "bad": page_any["bad"],
            },
            "classes": {
                c: {
                    "pos": v["pos"],
                    "recall": r(v["hit"], v["pos"]),
                    "recall_family": r(v["hit_family"], v["pos"]),
                    "claims": v["claims"],
                    "precision": r(v["tp"], v["claims"]),
                    "precision_family": r(v["tp_family"], v["claims"]),
                    "unsure": v["unsure"],
                }
                for c, v in sorted(per.items())
            },
        }
    res["verdicts"] = {c: dict(v) for c, v in sorted(vcount.items())}
    return res


def render(res: dict) -> str:
    lines = [
        f"страниц задания {res['pages_task']}, просмотрено {res['pages_viewed']}, чистых по"
        f" человеку {res['pages_clean']}; замечаний {res['notes']}, на просмотренных"
        f" {res['notes_on_viewed']}",
        "классы человека: "
        + (", ".join(f"{c} {k}" for c, k in res["human_classes"].items()) or "—"),
    ]
    for src, s in res["sources"].items():
        a = s["any"]
        lines.append(
            f"\n{src} (страниц {s['pages']}): «есть беда» точность {a['precision']}"
            f" (n={a['claims']}), полнота {a['recall']} (n={a['bad']})"
        )
        for c, v in s["classes"].items():
            lines.append(
                f"  {c}: полнота {v['recall']} / семьёй {v['recall_family']} (n={v['pos']}),"
                f" точность {v['precision']} / семьёй {v['precision_family']} (n={v['claims']})"
            )
    if any(k != "none" for v in res.get("verdicts", {}).values() for k in v):
        lines.append("\nответы человека на находки судьи (yes / no / unsure / без ответа):")
        for c, v in res["verdicts"].items():
            lines.append(
                f"  {c}: {v.get('yes', 0)} / {v.get('no', 0)} / {v.get('unsure', 0)}"
                f" / {v.get('none', 0)}"
            )
    if res["missed_by_human"]:
        lines.append(f"\nвозможно, пропустил человек ({len(res['missed_by_human'])}):")
        for m in res["missed_by_human"]:
            lines.append(
                f"  {m['book']} стр. {m['page']} {m['class']}: «{m['where']}» — {m['note']}"
            )
    return "\n".join(lines)
