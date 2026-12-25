"""Вычитка человеком — сторона сервиса: хранение замечаний к книге (`notes/<книга>.json` в
данных сервиса), задания вычитки (`review/<имя>.json`), слой находок судьи (`judge/<книга>.json`)
и страницы `review/` (решение 0060).

Задание и слой находок готовит лаборатория (`pdf2fb2_lab.notes`: `make`, `layer`) и загружает в
сервис (`push`, `push-judge`); сервис только проверяет их вид, хранит и показывает. Ответы
человека на находки судьи (`verdicts`) хранятся с замечаниями книги и при перезаливке слоя не
теряются. Раскладка замечаний по классам и замер — в лаборатории (`pdf2fb2_lab.notes`), сюда они не
ходят: сервис не импортирует `pdf2fb2_lab`.
"""

from __future__ import annotations

import hashlib
import html
import json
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


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def file_sha(p: Path) -> str:
    """Отпечаток файла (FB2 книги): им лаборатория помечает слой находок, а сервис сверяет,
    что слой собран на той же сборке книги."""
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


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
            now = utc_now()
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
                data["viewed"][str(page)] = utc_now()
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
                out = {"verdict": v, "comment": comment, "time": utc_now()}
                data["verdicts"][fid] = out
                out = {"id": fid, **out}
        else:
            raise ValueError("op: save, delete, viewed или verdict")
        data["updated"] = utc_now()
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
    out = {"version": VERSION, "name": name, "made": data.get("made") or utc_now(), "books": books}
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
        "made": data.get("made") or utc_now(),
        "pages": sorted({p for p in (_int(x, 1) for x in data.get("pages") or []) if p}),
        "findings": found,
    }
    _write(_layer_file(root, book), out)
    return out


_sha_cache: dict[Path, tuple[float, str]] = {}


def _fb2_sha(root: Path, book: str) -> str:
    """Отпечаток FB2 книги сервиса (`file_sha`), с кэшем по времени файла."""
    p = root / "books" / f"{book}.fb2"
    if not p.exists():
        return ""
    t = p.stat().st_mtime
    hit = _sha_cache.get(p)
    if hit is None or hit[0] != t:
        hit = (t, file_sha(p))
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
        "exported": utc_now(),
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
