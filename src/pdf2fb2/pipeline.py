"""Конвейер: этапы по порядку, результат каждого — в work/<job>/<этап>/."""

from __future__ import annotations

import hashlib
from pathlib import Path


def job_id(pdf: Path) -> str:
    """Задание определяется содержимым PDF: тот же файл — тот же кэш."""
    h = hashlib.sha256()
    with pdf.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def convert(pdf: Path, output: Path, work_root: Path) -> None:
    job_dir = work_root / job_id(pdf)
    job_dir.mkdir(parents=True, exist_ok=True)
    raise NotImplementedError("этапы конвейера ещё не реализованы (docs/plan.md, этапы 2–6)")
