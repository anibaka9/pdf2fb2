"""`pdf2fb2 submit`: отправить PDF в сервис, дождаться конвертации, показать отчёт.

Для навыка Claude и для командной строки: Claude не читает книгу сам (подписку на массовую
обработку не тратим) — только отправляет файл и пересказывает отчёт проверок."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

POLL = 10.0  # с между опросами


# единица счёта этапа: страницы или запросы к модели
UNITS = {"разметка": "стр.", "распознавание": "стр.", "вычитка": "запрос"}


def _duration(sec: float) -> str:
    if sec < 60:
        return "меньше минуты"
    m = round(sec / 60)
    return f"~{m} мин" if m < 60 else f"~{m // 60} ч {m % 60:02d} мин"


def progress_text(stage: str, done: int, total: int, eta: float) -> str:
    """«разметка, стр. 120 из 400, ещё ~3 мин» — для страницы сервиса и `submit`."""
    out = stage
    if total:
        unit = UNITS.get(stage)
        out += f", {unit} {done} из {total}" if unit else f", {done} из {total}"
        if eta >= 0 and done < total:
            out += f", ещё {_duration(eta)}"
    return out


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def _show(job: dict, shown: dict) -> None:
    """Название — как только нашлось, прогресс — когда изменился."""
    title = " — ".join(x for x in (job.get("authors"), job.get("title")) if x)
    if title and title != shown["title"]:
        shown["title"] = title
        print(f"книга: {title}", flush=True)
    if job["status"] == "queued":
        line = "в очереди"
    elif job["status"] == "running" and job.get("stage"):
        line = progress_text(
            job["stage"], job.get("done", 0), job.get("total", 0), job.get("eta", -1)
        )
    else:
        return
    if line != shown["progress"]:
        shown["progress"] = line
        print(line, flush=True)


def submit(pdf: Path, server: str, output: Path | None, timeout: int, shelf: str = "") -> int:
    """`shelf="eval"` — книга для вычитки и оценок: в сервисе на отдельной полке, не в OPDS
    и не в «пересобрать все». Полка ставится только новому заданию (уже загруженную книгу
    переносит `api/shelf/<id>`)."""
    base = server.rstrip("/") + "/"
    if not pdf.is_file():
        print(f"нет файла: {pdf}", file=sys.stderr)
        return 2
    req = urllib.request.Request(
        base + "api/upload",
        data=pdf.read_bytes(),
        headers={
            "X-Filename": urllib.parse.quote(pdf.name),
            "Content-Type": "application/pdf",
            **({"X-Shelf": shelf} if shelf else {}),
        },
        method="POST",
    )
    try:
        job = json.loads(urllib.request.urlopen(req, timeout=300).read())
    except (urllib.error.URLError, OSError) as e:
        print(f"сервис недоступен ({base}): {e}", file=sys.stderr)
        return 3
    print(f"задание {job['id']}: {job['status']}", flush=True)
    deadline = time.monotonic() + timeout
    shown = {"title": "", "progress": ""}
    while job["status"] in ("queued", "running"):
        if time.monotonic() > deadline:
            print(f"не дождался за {timeout} с; статус — {base}", file=sys.stderr)
            return 4
        time.sleep(POLL)
        jobs = json.loads(_get(base + "api/jobs"))
        job = next((j for j in jobs if j["id"] == job["id"]), job)
        _show(job, shown)
    if job["status"] != "done":
        print(f"ошибка: {job.get('error')}", file=sys.stderr)
        return 1
    link = f"{base}books/{job['id']}.fb2"
    print(f"готово за {job['seconds']:.0f} с: {job.get('title') or job['name']}")
    print(f"FB2: {link}")
    if output:
        output.write_bytes(_get(link))
        print(f"сохранено: {output}")
    print(_get(f"{base}books/{job['id']}.report").decode("utf-8"))
    return 0 if job.get("report") != "fail" else 1
