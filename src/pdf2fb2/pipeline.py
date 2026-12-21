"""Конвейер: этапы по порядку, результат каждого — в work/<job>/<этап>/."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pdf2fb2.extract import Doc, extract

# версия этапа: меняется вместе с логикой — старый кэш тогда не используется
EXTRACT_VERSION = "1"


def job_id(pdf: Path) -> str:
    """Задание определяется содержимым PDF: тот же файл — тот же кэш."""
    h = hashlib.sha256()
    with pdf.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


class Job:
    def __init__(self, pdf: Path, work_root: Path) -> None:
        self.pdf = pdf
        self.dir = work_root / job_id(pdf)
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, stage: str, name: str) -> Path:
        return self.dir / stage / name

    def extract(self, force: bool = False) -> Doc:
        cache = self.path("extract", f"ir.v{EXTRACT_VERSION}.json")
        if cache.exists() and not force:
            return Doc.load(cache)
        doc = extract(self.pdf)
        doc.save(cache)
        return doc


def convert(pdf: Path, output: Path, work_root: Path) -> None:
    job = Job(pdf, work_root)
    job.extract()
    raise NotImplementedError("этапы после разведки ещё не реализованы (docs/plan.md)")
