"""Конвейер: этапы по порядку, результат каждого — в work/<job>/<этап>/."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pdf2fb2 import checks
from pdf2fb2.build import build
from pdf2fb2.extract import Doc, extract
from pdf2fb2.fb2 import write

# версия этапа: меняется вместе с логикой — старый кэш тогда не используется
EXTRACT_VERSION = "4"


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


def convert(pdf: Path, output: Path, work_root: Path, force: bool = False) -> checks.Report:
    """PDF -> FB2 + отчёт проверок (`<output>.report.md` рядом и в папке задания)."""
    job = Job(pdf, work_root)
    doc = job.extract(force=force)
    built = build(doc, pdf)
    book, stats = built.book, built.stats
    (job.dir / "build").mkdir(exist_ok=True)
    job.path("build", "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1))
    output.parent.mkdir(parents=True, exist_ok=True)
    write(book, output)
    rules = ", ".join(f"{k}: {v}" for k, v in sorted(stats.items()))
    stage = checks.Check("правила сборки", checks.OK, rules)
    report = checks.run(
        doc, book, fb2_path=output, extra_dropped=built.dropped, extra_checks=[stage]
    )
    report.save(job.path("report", "report.json"))
    output.with_suffix(".report.md").write_text(report.markdown(), encoding="utf-8")
    return report
