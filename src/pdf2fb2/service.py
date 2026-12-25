"""Сервис: загрузка PDF через веб, очередь конвертации, отчёты, OPDS-каталог готовых книг.

Только стандартная библиотека: сервис для одного человека внутри tailnet, за Caddy, который
снимает префикс пути (`/pdf2fb2/…` → `/…`), поэтому все ссылки на страницах — относительные.

Данные (`--data`, в контейнере `/data`):
    jobs/<id>.json       задание: имя, статус, этап и прогресс, итог проверок, ошибка
    inbox/<id>.pdf       загруженный PDF
    books/<id>.fb2       результат, рядом <id>.report.md и <id>.pages.json (места в PDF)
    books/<id>.read/     HTML для чтения в браузере и картинки (делается при первом просмотре),
                         pdf/ — картинки страниц PDF для просмотра рядом (по запросу)
    work/                кэш этапов конвейера
    labels/<задание>/    разметка человеком для калибровки судьи (`labels.py`): пары,
                         картинки, labels.json — отметки
    notes/<id>.json      вычитка (`notes.py`): замечания человека к книге, просмотренные
                         страницы PDF
    review/<имя>.json    задание вычитки: книги и страницы
    judge/<id>.json      находки судьи к книге слоем в вычитке (ответы человека — в notes/)
"""

from __future__ import annotations

import gzip
import hashlib
import html
import json
import mimetypes
import queue
import re
import tarfile
import threading
import time
import traceback
import urllib.parse
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lxml import etree

from pdf2fb2.client import progress_text

MAX_UPLOAD = 512 * 1024 * 1024  # 512 МБ
_ID = re.compile(r"^[0-9a-f]{16}$")
FB2_NS = "{http://www.gribuser.ru/xml/fictionbook/2.0}"


@dataclass
class JobInfo:
    id: str
    name: str  # имя загруженного файла
    status: str = "queued"  # queued, running, done, failed
    added: str = ""
    finished: str = ""
    seconds: float = 0.0
    report: str = ""  # ok / warn / fail
    title: str = ""
    authors: str = ""
    error: str = ""
    profiled: bool = False  # название и авторы по началу книги уже искали
    # прогресс идущего задания: этап, сделано из всего (страниц или запросов к модели),
    # оценка оставшегося времени этапа в секундах (-1 — пока не оценить)
    stage: str = ""
    done: int = 0
    total: int = 0
    eta: float = -1
    # пересборка готовой книги новой версией конвейера: прежние FB2 и отчёт остаются
    # доступны, пока не готовы новые; `before` — итог проверок прежней сборки
    rebuild: bool = False
    before: str = ""


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root
        for d in ("jobs", "inbox", "books", "work"):
            (root / d).mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.render_lock = threading.Lock()

    def path(self, kind: str, job_id: str, ext: str) -> Path:
        return self.root / kind / f"{job_id}{ext}"

    def save(self, job: JobInfo) -> None:
        with self.lock:
            p = self.path("jobs", job.id, ".json")
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(job), ensure_ascii=False, indent=1), "utf-8")
            tmp.replace(p)

    def update(self, job_id: str, when=None, **fields) -> JobInfo | None:
        """Поменять поля задания: перечитать, изменить, записать — под замком. Задание пишут
        два потока (профиль при загрузке и сборка), целиком сохранять нельзя: затрут друг друга.
        `when(job)` — условие, проверяемое под тем же замком."""
        with self.lock:
            job = self.get(job_id)
            if job is None or (when is not None and not when(job)):
                return None
            for k, v in fields.items():
                setattr(job, k, v)
            p = self.path("jobs", job.id, ".json")
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(job), ensure_ascii=False, indent=1), "utf-8")
            tmp.replace(p)
            return job

    def get(self, job_id: str) -> JobInfo | None:
        p = self.path("jobs", job_id, ".json")
        if not _ID.match(job_id) or not p.exists():
            return None
        return JobInfo(**json.loads(p.read_text("utf-8")))

    def reader(self, job_id: str) -> Path:
        """Папка просмотра книги в браузере; перерисовывается, если FB2 или разметка новее."""
        from pdf2fb2 import reader

        fb2 = self.path("books", job_id, ".fb2")
        out = self.root / "books" / f"{job_id}.read"
        with self.render_lock:
            ids = out / "ids.json"
            fresh = (
                ids.exists()
                and ids.stat().st_mtime >= fb2.stat().st_mtime
                and json.loads(ids.read_text("utf-8")).get("version") == reader.VERSION
            )
            if not fresh:
                reader.render(fb2, out, self.pages(job_id))
        return out

    def pages(self, job_id: str) -> dict | None:
        """Места элементов в PDF для просмотра рядом; у книг, собранных до карты, — только
        размеры страниц (листание по якорям страниц). None — PDF не сохранился."""
        from pdf2fb2 import pdfview

        m = self.path("books", job_id, ".pages.json")
        if m.exists():
            return json.loads(m.read_text("utf-8"))
        pdf = self.path("inbox", job_id, ".pdf")
        if not pdf.exists():
            return None
        try:
            return {"pages": pdfview.page_sizes(pdf)}
        except Exception:  # noqa: BLE001 — без PDF рядом книга всё равно читается
            return None

    def has_book(self, job: JobInfo) -> bool:
        """Есть что читать: книга готова или собрана прежде и сейчас пересобирается."""
        if job.status == "done":
            return True
        return (
            self.path("books", job.id, ".fb2").exists()
            and self.path("books", job.id, ".report.md").exists()
        )

    def rebuild(self, job_id: str) -> JobInfo | None:
        """Поставить собранную (или упавшую) книгу в очередь заново: тот же PDF, новый код.
        Кэш разметки и OCR берётся по версии (`EXTRACT_VERSION`), ответы моделей — из общего
        кэша, остальные этапы считаются заново. Идущее или ждущее задание не трогаем."""
        if not self.path("inbox", job_id, ".pdf").exists():
            return None
        has_fb2 = self.path("books", job_id, ".fb2").exists()
        with self.lock:
            job = self.get(job_id)
            if job is None or job.status not in ("done", "failed"):
                return None
            job.rebuild = has_fb2
            job.before = job.report if job.status == "done" else job.before
            job.status, job.error, job.stage = "queued", "", ""
            job.done = job.total = 0
            job.eta = -1
            p = self.path("jobs", job.id, ".json")
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(job), ensure_ascii=False, indent=1), "utf-8")
            tmp.replace(p)
            return job

    def all(self) -> list[JobInfo]:
        jobs = [
            JobInfo(**json.loads(p.read_text("utf-8"))) for p in (self.root / "jobs").glob("*.json")
        ]
        return sorted(jobs, key=lambda j: j.added, reverse=True)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _fb2_meta(path: Path) -> tuple[str, str]:
    """Название и авторы из готового FB2 — для списка и OPDS."""
    try:
        tree = etree.parse(str(path))
    except (OSError, etree.XMLSyntaxError):
        return "", ""
    ti = tree.find(f".//{FB2_NS}title-info")
    if ti is None:
        return "", ""
    title = ti.findtext(f"{FB2_NS}book-title") or ""
    names = []
    for a in ti.findall(f"{FB2_NS}author"):
        parts = [a.findtext(f"{FB2_NS}{k}") or "" for k in ("first-name", "last-name")]
        name = " ".join(p for p in parts if p) or a.findtext(f"{FB2_NS}nickname") or ""
        if name:
            names.append(name)
    return title, ", ".join(names)


# --- очередь ---------------------------------------------------------------------------


class Tracker:
    """Прогресс конвейера -> поля задания. Пишет не чаще раза в секунду (кроме смены этапа);
    оставшееся время этапа — по средней скорости с его начала."""

    def __init__(self, store: Store, job_id: str, every: float = 1.0) -> None:
        self.store, self.job_id, self.every = store, job_id, every
        self.stage = ""
        self.t0 = self.last = 0.0

    def __call__(self, stage: str, done: int, total: int) -> None:
        now = time.monotonic()
        if stage != self.stage:
            self.stage, self.t0 = stage, now
        elif now - self.last < self.every and done < total:
            return
        self.last = now
        eta = (now - self.t0) / done * (total - done) if done and total else -1
        self.store.update(
            self.job_id, stage=stage, done=done, total=total, eta=round(eta, 1) if eta >= 0 else -1
        )


class Profiler(threading.Thread):
    """Название и авторы через секунды после загрузки, не дожидаясь очереди сборки: начало
    книги без модели разметки + один запрос к модели (сборка потом возьмёт его из кэша)."""

    def __init__(self, store: Store, llm: bool = True) -> None:
        super().__init__(daemon=True)
        self.store = store
        self.llm = llm
        self.q: queue.Queue[str] = queue.Queue()
        for job in sorted(store.all(), key=lambda j: j.added):
            if not job.profiled and job.status in ("queued", "running"):
                self.q.put(job.id)

    def submit(self, job_id: str) -> None:
        self.q.put(job_id)

    def run(self) -> None:
        while True:
            self.process(self.q.get())

    def process(self, job_id: str) -> None:
        from pdf2fb2.pipeline import quick_info

        job = self.store.get(job_id)
        if job is None or job.profiled or job.status in ("done", "failed"):
            return
        try:
            title, authors = quick_info(
                self.store.path("inbox", job_id, ".pdf"), self.store.root / "work", llm=self.llm
            )
        except Exception:  # noqa: BLE001 — без раннего профиля задание всё равно соберётся
            traceback.print_exc()
            title = authors = ""
        fields: dict = {"profiled": True}
        if title:
            fields["title"] = title
        if authors:
            fields["authors"] = authors
        # сборка успела раньше — её название из FB2 точнее
        self.store.update(job_id, when=lambda j: j.status != "done", **fields)


class Worker(threading.Thread):
    """Одно задание за раз: этапы и так занимают все ядра."""

    def __init__(self, store: Store, llm: bool = True) -> None:
        super().__init__(daemon=True)
        self.store = store
        self.llm = llm
        self.q: queue.Queue[str] = queue.Queue()
        # после перезапуска — недоделанные задания снова в очередь
        for job in sorted(store.all(), key=lambda j: j.added):
            if job.status in ("queued", "running"):
                job.status = "queued"
                store.save(job)
                self.q.put(job.id)

    def submit(self, job_id: str) -> None:
        self.q.put(job_id)

    def run(self) -> None:
        while True:
            job_id = self.q.get()
            job = self.store.get(job_id)
            if job is None or job.status != "queued":
                continue
            self.process(job)

    def process(self, job: JobInfo) -> None:
        from pdf2fb2.pipeline import convert

        self.store.update(job.id, status="running", stage="", done=0, total=0, eta=-1)
        start = time.monotonic()
        out = self.store.path("books", job.id, ".fb2")
        fields: dict = {}
        try:
            report = convert(
                self.store.path("inbox", job.id, ".pdf"),
                out,
                work_root=self.store.root / "work",
                llm=self.llm,
                progress=Tracker(self.store, job.id),
                pages=self.store.path("books", job.id, ".pages.json"),
            )
            title, authors = _fb2_meta(out)
            fields = {"report": report.status, "title": title, "authors": authors}
            fields["status"] = "done"
        except Exception as e:  # noqa: BLE001 — задание падает, сервис живёт
            fields = {"status": "failed", "error": f"{type(e).__name__}: {e}"}
            (self.store.root / "jobs" / f"{job.id}.trace.txt").write_text(
                traceback.format_exc(), "utf-8"
            )
        self.store.update(
            job.id,
            **fields,
            seconds=round(time.monotonic() - start, 1),
            finished=_now(),
            stage="",
            eta=-1,
            rebuild=False,
        )


# --- веб -------------------------------------------------------------------------------

PAGE = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>pdf2fb2</title>
<style>
body {{ font: 16px/1.45 system-ui, sans-serif; max-width: 860px; margin: 2em auto; padding: 0 1em; color: #222; }}
h1 {{ font-size: 1.4em; }}
table {{ border-collapse: collapse; width: 100%; }}
td, th {{ text-align: left; padding: .35em .5em; border-bottom: 1px solid #ddd; vertical-align: top; }}
.muted {{ color: #777; font-size: .9em; }}
progress {{ width: 12em; }}
#drop {{ border: 2px dashed #aaa; border-radius: 8px; padding: 1.5em; text-align: center; margin: 1em 0; }}
#drop.over {{ border-color: #36c; background: #f3f7ff; }}
button.link {{ background: none; border: none; padding: 0; color: #36c; font: inherit; cursor: pointer; text-decoration: underline; }}
</style></head><body>
<h1>PDF → FB2</h1>
<div id="drop">Перетащите PDF сюда или <input type="file" id="file" accept=".pdf,application/pdf" multiple>
<div id="msg" class="muted"></div></div>
<p class="muted">Каталог для читалки (OPDS): <a href="opds">opds</a>{review}{labels}{rebuild_all}</p>
<table><tr><th>Книга</th><th>Статус</th><th></th></tr>
{rows}
</table>
<script>
const msg = document.getElementById('msg');
async function send(files) {{
  for (const f of files) {{
    msg.textContent = 'Загружаю ' + f.name + '…';
    const r = await fetch('api/upload', {{method: 'POST', body: f,
      headers: {{'X-Filename': encodeURIComponent(f.name), 'Content-Type': 'application/pdf'}}}});
    msg.textContent = r.ok ? 'Готово: ' + f.name : 'Ошибка: ' + await r.text();
  }}
  setTimeout(() => location.reload(), 500);
}}
async function rebuild(btn, id) {{
  const all = !id;
  if (all && !confirm('Пересобрать все готовые книги текущей версией?')) return;
  btn.disabled = true;
  const r = await fetch(all ? 'api/rebuild' : 'api/rebuild/' + id, {{method: 'POST'}});
  if (!r.ok) {{ alert('Не вышло: ' + await r.text()); btn.disabled = false; return; }}
  location.reload();
}}
document.getElementById('file').onchange = e => send(e.target.files);
const drop = document.getElementById('drop');
drop.ondragover = e => {{ e.preventDefault(); drop.classList.add('over'); }};
drop.ondragleave = () => drop.classList.remove('over');
drop.ondrop = e => {{ e.preventDefault(); drop.classList.remove('over'); send(e.dataTransfer.files); }};
{refresh}
</script></body></html>"""

STATUS = {"queued": "в очереди", "running": "идёт…", "done": "готово", "failed": "ошибка"}
REPORT = {"ok": "✅", "warn": "⚠️", "fail": "❌"}


def _row(j: JobInfo, has_book: bool = False) -> str:
    e = html.escape
    name = e(j.title or j.name)
    sub = e(j.authors) if j.authors else e(j.name) if j.title else ""
    status = STATUS.get(j.status, j.status)
    if j.status == "running" and j.stage:
        status = f"идёт: {e(progress_text(j.stage, j.done, j.total, j.eta))}"
        if j.total:
            status += f"<br><progress value={j.done} max={j.total}></progress>"
    links = ""
    if has_book:
        links = (
            f'<a href="books/{j.id}/read">читать</a> · <a href="books/{j.id}.fb2">FB2</a>'
            f' · <a href="books/{j.id}/report">отчёт</a>'
        )
    if j.status == "done":
        status = f"{REPORT.get(j.report, '')} {status} <span class=muted>{j.seconds:.0f} с</span>"
        if j.before and j.before != j.report:
            status += f" <span class=muted>(было {REPORT.get(j.before, j.before)})</span>"
    elif j.status == "failed":
        status += f"<br><span class=muted>{e(j.error[:200])}</span>"
    elif j.rebuild:
        status += " <span class=muted>(пересборка; пока — прежняя версия)</span>"
    if j.status in ("done", "failed"):
        btn = (
            f"<button class=link onclick=\"rebuild(this, '{j.id}')\""
            ' title="собрать заново текущей версией">пересобрать</button>'
        )
        links = f"{links} · {btn}" if links else btn
    return f"<tr><td>{name}<br><span class=muted>{sub}</span></td><td>{status}</td><td>{links}</td></tr>"


def _opds(jobs: list[JobInfo]) -> str:
    """OPDS 1.2: один acquisition-фид со всеми готовыми книгами."""
    e = html.escape
    entries = []
    for j in jobs:
        authors = "".join(
            f"<author><name>{e(a.strip())}</name></author>"
            for a in j.authors.split(",")
            if a.strip()
        )
        entries.append(
            f"""<entry><title>{e(j.title or j.name)}</title><id>urn:pdf2fb2:{j.id}</id>
<updated>{e(j.finished or j.added)}</updated>{authors}
<link rel="http://opds-spec.org/acquisition" href="books/{j.id}.fb2" type="application/fb2+xml"/>
</entry>"""
        )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<id>urn:pdf2fb2:catalog</id><title>pdf2fb2</title><updated>{_now()}</updated>
<link rel="self" href="opds" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>
<link rel="start" href="opds" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>
{"".join(entries)}
</feed>"""


def _safe_name(name: str) -> str:
    stem = Path(name).stem
    stem = re.sub(r"[^\w\-. ]+", "_", stem, flags=re.UNICODE).strip(" ._") or "book"
    return stem[:120]


def make_handler(store: Store, worker: Worker, profiler: Profiler | None = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pdf2fb2"

        def log_message(self, fmt: str, *args) -> None:  # тише: только ошибки
            if args and str(args[1])[:1] in "45":
                super().log_message(fmt, *args)

        def _send(self, code: int, body: bytes | str, ctype: str, headers: dict | None = None):
            data = body.encode() if isinstance(body, str) else body
            headers = dict(headers or {})
            # Caddy не сжимает: страница книги — мегабайты HTML, карта мест в PDF — сотни КБ
            if (
                len(data) > 4096
                and ctype.startswith(("text/", "application/json"))
                and "gzip" in (self.headers.get("Accept-Encoding") or "")
            ):
                data = gzip.compress(data, 5)
                headers["Content-Encoding"] = "gzip"
                headers["Vary"] = "Accept-Encoding"
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            if path == "/healthz":
                return self._send(200, "ok", "text/plain")
            if path in ("/", ""):
                jobs = store.all()
                busy = any(j.status in ("queued", "running") for j in jobs)
                page = PAGE.format(
                    rows="\n".join(_row(j, store.has_book(j)) for j in jobs)
                    or "<tr><td colspan=3 class=muted>пока пусто</td></tr>",
                    refresh="setTimeout(() => location.reload(), 5000);" if busy else "",
                    review=' · <a href="review/">вычитка</a>'
                    if any((store.root / "review").glob("*.json"))
                    else "",
                    labels=' · <a href="label/">разметка</a>'
                    if any((store.root / "labels").glob("*/set.json"))
                    else "",
                    rebuild_all=' · <button class=link onclick="rebuild(this)">'
                    "пересобрать все</button>"
                    if any(j.status in ("done", "failed") for j in jobs)
                    else "",
                )
                return self._send(200, page, "text/html; charset=utf-8")
            if path == "/api/jobs":
                body = json.dumps([asdict(j) for j in store.all()], ensure_ascii=False)
                return self._send(200, body, "application/json; charset=utf-8")
            if path == "/opds":
                return self._send(
                    200,
                    _opds([j for j in store.all() if store.has_book(j)]),
                    "application/atom+xml;profile=opds-catalog;charset=utf-8",
                )
            m = re.fullmatch(r"/books/([0-9a-f]{16})\.(fb2|report)", path)
            if m:
                job = store.get(m[1])
                if job is None or not store.has_book(job):
                    return self._send(404, "нет такой книги", "text/plain; charset=utf-8")
                if m[2] == "fb2":
                    data = store.path("books", job.id, ".fb2").read_bytes()
                    fname = _safe_name(job.title or job.name) + ".fb2"
                    cd = "attachment; filename*=UTF-8''" + urllib.parse.quote(fname)
                    return self._send(200, data, "application/fb2+xml", {"Content-Disposition": cd})
                rep = store.path("books", job.id, ".report.md").read_text("utf-8")
                return self._send(200, rep, "text/plain; charset=utf-8")
            if path == "/label" or path.startswith("/label/"):
                return self._label_get(path)
            if path == "/review" or path.startswith("/review/"):
                return self._review_get(path)
            m = re.fullmatch(r"/books/([0-9a-f]{16})/notes\.json", path)
            if m:
                from pdf2fb2 import notes

                if store.get(m[1]) is None:
                    return self._send(404, "нет такой книги", "text/plain; charset=utf-8")
                body = json.dumps(notes.book_state(store.root, m[1]), ensure_ascii=False)
                return self._send(
                    200, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"}
                )
            m = re.fullmatch(
                r"/books/([0-9a-f]{16})/(read|report|report\.md|fb2|pages\.json|img/[\w.\-]+"
                r"|pdf/\d{1,5}/\d{1,4})",
                path,
            )
            if m:
                return self._book(m[1], m[2])
            return self._send(404, "не найдено", "text/plain; charset=utf-8")

        def _book(self, job_id: str, what: str) -> None:
            """Просмотр в браузере: `read` — книга, `report` — отчёт со ссылками на страницы."""
            from pdf2fb2 import reader

            job = store.get(job_id)
            if job is None or not store.has_book(job):
                return self._send(404, "нет такой книги", "text/plain; charset=utf-8")
            if what == "fb2":
                return self._send(302, "", "text/plain", {"Location": f"../{job_id}.fb2"})
            if what == "report.md":
                return self._send(302, "", "text/plain", {"Location": f"../{job_id}.report"})
            out = store.reader(job_id)
            if what == "read":
                return self._send(
                    200, (out / "index.html").read_bytes(), "text/html; charset=utf-8"
                )
            if what == "report":
                ids = set(json.loads((out / "ids.json").read_text("utf-8"))["ids"])
                md = store.path("books", job_id, ".report.md").read_text("utf-8")
                page = reader.report_html(md, ids, job.title or job.name)
                return self._send(200, page, "text/html; charset=utf-8")
            if what == "pages.json":
                pj = out / "pages.json"
                if not pj.exists():
                    return self._send(404, "нет PDF", "text/plain; charset=utf-8")
                return self._send(200, pj.read_bytes(), "application/json")
            if what.startswith("pdf/"):
                return self._pdf_page(job_id, out, what)
            img = out / what  # img/<имя>: имя проверено регулярным выражением
            if not img.is_file() or img.name.startswith("."):
                return self._send(404, "нет картинки", "text/plain; charset=utf-8")
            ctype = mimetypes.guess_type(img.name)[0] or "application/octet-stream"
            cache = {"Cache-Control": "max-age=86400"}
            return self._send(200, img.read_bytes(), ctype, cache)

        def _label_get(self, path: str) -> None:
            """Разметка человеком (`labels.py`): `label/` — задания, `label/<имя>/` — список
            показов, `label/<имя>/<n>` — пара, картинки и `labels.json`."""
            from pdf2fb2 import labels

            root = store.root / "labels"
            if path in ("/label", "/label/"):
                if path == "/label":
                    return self._send(302, "", "text/plain", {"Location": "label/"})
                return self._send(200, labels.index_html(root), "text/html; charset=utf-8")
            m = re.fullmatch(
                r"/label/([\w\-]{1,64})(/|/\d{1,4}|/labels\.json|/(?:pages|img)/[\w.\-]{1,120})?",
                path,
            )
            meta = labels.load_set(root / m[1]) if m else None
            if meta is None:
                return self._send(404, "нет такого задания", "text/plain; charset=utf-8")
            folder, what = root / m[1], m[2] or ""
            if what == "":
                return self._send(302, "", "text/plain", {"Location": f"{m[1]}/"})
            if what == "/":
                page = labels.overview_html(folder, meta)
                return self._send(200, page, "text/html; charset=utf-8")
            if what == "/labels.json":
                body = json.dumps(
                    {"items": labels.load_labels(folder), "set": meta["name"]},
                    ensure_ascii=False,
                    indent=1,
                )
                return self._send(200, body, "application/json; charset=utf-8")
            if what[1:].isdigit():
                n = int(what[1:])
                if not 1 <= n <= len(meta["items"]):
                    return self._send(404, "нет такой пары", "text/plain; charset=utf-8")
                page = labels.page_html(folder, meta, n)
                return self._send(
                    200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"}
                )
            f = folder / what[1:]
            if not f.is_file() or f.name.startswith("."):
                return self._send(404, "нет картинки", "text/plain; charset=utf-8")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            return self._send(200, f.read_bytes(), ctype, {"Cache-Control": "max-age=86400"})

        def _review_get(self, path: str) -> None:
            """Вычитка (`notes.py`): `review/` — задания, `review/<имя>/` — книги и страницы
            задания со ссылками «читать с этого места», `review/<имя>/notes.json` — замечания."""
            from pdf2fb2 import notes

            if path == "/review":
                return self._send(302, "", "text/plain", {"Location": "review/"})
            if path == "/review/":
                return self._send(200, notes.index_html(store.root), "text/html; charset=utf-8")
            m = re.fullmatch(r"/review/([\w\-]{1,64})(/|/notes\.json)?", path)
            task = notes.load_task(store.root, m[1]) if m else None
            if task is None:
                return self._send(404, "нет такого задания", "text/plain; charset=utf-8")
            if not m[2]:
                return self._send(302, "", "text/plain", {"Location": f"{m[1]}/"})
            if m[2] == "/notes.json":
                body = json.dumps(notes.export(store.root, m[1]), ensure_ascii=False, indent=1)
                return self._send(
                    200, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"}
                )
            page = notes.task_html(store.root, task)
            return self._send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})

        def _notes_post(self, path: str) -> None:
            """`books/<id>/notes` — замечание (сохранить, удалить, страница просмотрена);
            `api/review/<имя>` — загрузить задание вычитки (JSON из `notes.make`);
            `api/judge/<id>` — слой находок судьи к книге (JSON из `notes.layer`)."""
            from pdf2fb2 import notes

            size = int(self.headers.get("Content-Length") or 0)
            if size <= 0 or size > 1 << 20:
                return self._send(413, "пусто или больше 1 МБ", "text/plain; charset=utf-8")
            try:
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("ждали объект JSON")
                m = re.fullmatch(r"/api/review/([\w\-]{1,64})", path)
                if m:
                    for b in data.get("books") or []:
                        if store.get(str(b.get("id"))) is None:
                            raise ValueError(f"книги {b.get('id')} нет в сервисе")
                    task = notes.save_task(store.root, m[1], data)
                    body = {"url": f"review/{m[1]}/", "books": len(task["books"])}
                    return self._send(201, json.dumps(body), "application/json")
                m = re.fullmatch(r"/api/judge/([0-9a-f]{16})", path)
                if m:
                    if store.get(m[1]) is None:
                        raise ValueError(f"книги {m[1]} нет в сервисе")
                    lay = notes.save_layer(store.root, m[1], data)
                    body = {"url": f"books/{m[1]}/read?review=1", "findings": len(lay["findings"])}
                    return self._send(201, json.dumps(body), "application/json")
                m = re.fullmatch(r"/books/([0-9a-f]{16})/notes", path)
                if m is None or store.get(m[1]) is None:
                    return self._send(404, "нет такой книги", "text/plain; charset=utf-8")
                out = notes.apply(store.root, m[1], data)
            except (ValueError, AttributeError, TypeError) as e:
                return self._send(400, f"не сохранено: {e}", "text/plain; charset=utf-8")
            return self._send(200, json.dumps(out, ensure_ascii=False), "application/json")

        def _label_post(self, path: str) -> None:
            from pdf2fb2 import labels

            root = store.root / "labels"
            size = int(self.headers.get("Content-Length") or 0)
            if size <= 0 or size > MAX_UPLOAD:
                return self._send(413, "пусто или больше 512 МБ", "text/plain; charset=utf-8")
            data = self.rfile.read(size)
            m = re.fullmatch(r"/api/labels/([\w\-]{1,64})", path)
            if m:
                try:
                    labels.unpack(data, root, m[1])
                except (ValueError, OSError, KeyError, tarfile.TarError) as e:
                    return self._send(400, f"не принято: {e}", "text/plain; charset=utf-8")
                return self._send(201, json.dumps({"url": f"label/{m[1]}/"}), "application/json")
            m = re.fullmatch(r"/label/([\w\-]{1,64})/(\d{1,4})", path)
            meta = labels.load_set(root / m[1]) if m else None
            if meta is None:
                return self._send(404, "нет такого задания", "text/plain; charset=utf-8")
            try:
                lab = labels.save_label(root / m[1], meta, int(m[2]), json.loads(data))
            except (ValueError, AttributeError) as e:
                return self._send(400, f"не сохранено: {e}", "text/plain; charset=utf-8")
            return self._send(200, json.dumps(lab, ensure_ascii=False), "application/json")

        def _pdf_page(self, job_id: str, out: Path, what: str) -> None:
            """Картинка страницы PDF: `pdf/<страница с единицы>/<ширина>`."""
            from pdf2fb2 import pdfview

            _, n, w = what.split("/")
            pdf = store.path("inbox", job_id, ".pdf")
            img = None
            if pdf.exists() and int(n) >= 1:
                width = pdfview.width_bucket(int(w))
                img = pdfview.render_page(pdf, int(n) - 1, width, out / "pdf")
            if img is None:
                return self._send(404, "нет страницы", "text/plain; charset=utf-8")
            ctype = "image/png" if img.suffix == ".png" else "image/jpeg"
            # PDF задания не меняется: картинку можно не перезапрашивать
            cache = {"Cache-Control": "max-age=31536000, immutable"}
            return self._send(200, img.read_bytes(), ctype, cache)

        def _rebuild(self, path: str) -> None:
            """Пересборка новой версией: `api/rebuild/<id>` — одна книга, `api/rebuild` — все
            готовые и упавшие. Ответ — список поставленных в очередь."""
            m = re.fullmatch(r"/api/rebuild(?:/([0-9a-f]{16}))?", path)
            if m is None:
                return self._send(404, "не найдено", "text/plain; charset=utf-8")
            if m[1]:
                if store.get(m[1]) is None:
                    return self._send(404, "нет такой книги", "text/plain; charset=utf-8")
                ids = [m[1]]
            else:  # старые — первыми, как при загрузке
                ids = [j.id for j in sorted(store.all(), key=lambda j: j.added)]
            queued = []
            for job_id in ids:
                job = store.rebuild(job_id)
                if job is not None:
                    worker.submit(job_id)
                    queued.append(job_id)
            if m[1] and not queued:
                return self._send(
                    409, "книга уже в очереди или нет PDF", "text/plain; charset=utf-8"
                )
            return self._send(202, json.dumps({"queued": queued}), "application/json")

        def do_POST(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            if path.startswith(("/api/labels/", "/label/")):
                return self._label_post(path)
            if path.startswith(("/api/review/", "/api/judge/")) or re.fullmatch(
                r"/books/[0-9a-f]{16}/notes", path
            ):
                return self._notes_post(path)
            if path == "/api/rebuild" or path.startswith("/api/rebuild/"):
                return self._rebuild(path)
            if path != "/api/upload":
                return self._send(404, "не найдено", "text/plain; charset=utf-8")
            size = int(self.headers.get("Content-Length") or 0)
            if size <= 0 or size > MAX_UPLOAD:
                return self._send(413, "файл пустой или больше 512 МБ", "text/plain; charset=utf-8")
            name = urllib.parse.unquote(self.headers.get("X-Filename") or "book.pdf")
            data = self.rfile.read(size)
            if not data.startswith(b"%PDF"):
                return self._send(415, "это не PDF", "text/plain; charset=utf-8")
            job_id = hashlib.sha256(data).hexdigest()[:16]
            existing = store.get(job_id)
            if existing and existing.status in ("queued", "running", "done"):
                return self._send(
                    200, json.dumps(asdict(existing), ensure_ascii=False), "application/json"
                )
            store.path("inbox", job_id, ".pdf").write_bytes(data)
            job = JobInfo(job_id, Path(name).name, added=_now())
            store.save(job)
            if profiler is not None:
                profiler.submit(job_id)
            worker.submit(job_id)
            return self._send(202, json.dumps(asdict(job), ensure_ascii=False), "application/json")

    return Handler


def serve(data: Path, host: str = "0.0.0.0", port: int = 8000, llm: bool = True) -> None:
    store = Store(data)
    worker = Worker(store, llm=llm)
    profiler = Profiler(store, llm=llm)
    profiler.start()
    worker.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(store, worker, profiler))
    print(f"pdf2fb2: http://{host}:{port}/ данные {data}", flush=True)
    httpd.serve_forever()
