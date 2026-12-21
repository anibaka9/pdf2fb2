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


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def submit(pdf: Path, server: str, output: Path | None, timeout: int) -> int:
    base = server.rstrip("/") + "/"
    if not pdf.is_file():
        print(f"нет файла: {pdf}", file=sys.stderr)
        return 2
    req = urllib.request.Request(
        base + "api/upload",
        data=pdf.read_bytes(),
        headers={"X-Filename": urllib.parse.quote(pdf.name), "Content-Type": "application/pdf"},
        method="POST",
    )
    try:
        job = json.loads(urllib.request.urlopen(req, timeout=300).read())
    except (urllib.error.URLError, OSError) as e:
        print(f"сервис недоступен ({base}): {e}", file=sys.stderr)
        return 3
    print(f"задание {job['id']}: {job['status']}", flush=True)
    deadline = time.monotonic() + timeout
    while job["status"] in ("queued", "running"):
        if time.monotonic() > deadline:
            print(f"не дождался за {timeout} с; статус — {base}", file=sys.stderr)
            return 4
        time.sleep(POLL)
        jobs = json.loads(_get(base + "api/jobs"))
        job = next((j for j in jobs if j["id"] == job["id"]), job)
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
