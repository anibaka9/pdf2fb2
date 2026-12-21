"""Конвейер: этапы по порядку, результат каждого — в work/<job>/<этап>/."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pdf2fb2 import checks
from pdf2fb2.build import build
from pdf2fb2.extract import Doc, extract
from pdf2fb2.fb2 import write
from pdf2fb2.ocr import finish, ocr_doc, pages_to_ocr

# версия этапа: меняется вместе с логикой — старый кэш тогда не используется
EXTRACT_VERSION = "10"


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

    def ocr(self, doc: Doc, client, force: bool = False) -> tuple[Doc, checks.Check]:
        """Этап 9: распознать сканы и испорченные страницы; IR с распознанным текстом — в кэш."""
        mode = "vlm" if client is not None else "tess"
        cache = self.path("ocr", f"ir.v{EXTRACT_VERSION}.{mode}.json")
        meta = cache.with_suffix(".check.json")
        if cache.exists() and meta.exists() and not force:
            c = json.loads(meta.read_text(encoding="utf-8"))
            doc = Doc.load(cache)
            finish(doc)  # правила после распознавания могли измениться — OCR не повторяем
            return doc, checks.Check(**c)
        res = ocr_doc(doc, self.pdf, client)
        if client is None:
            status, summary = checks.WARN, f"{len(res.pages)} стр. только tesseract (без VLM)"
        else:
            ok = res.matched / res.words if res.words else 1.0
            status = checks.WARN if res.weak_pages or res.errors else checks.OK
            summary = (
                f"{len(res.pages)} стр.; слов tesseract подтверждено VLM {ok:.1%};"
                f" строк только с текстом tesseract {res.tess_only}; ${res.cost:.4f}"
            )
        check = checks.Check("распознавание", status, summary, res.errors + res.weak_pages)
        doc.save(cache)
        meta.write_text(json.dumps(check.__dict__, ensure_ascii=False), encoding="utf-8")
        return doc, check


def convert(
    pdf: Path, output: Path, work_root: Path, force: bool = False, llm: bool = True
) -> checks.Report:
    """PDF -> FB2 + отчёт проверок (`<output>.report.md` рядом и в папке задания)."""
    job = Job(pdf, work_root)
    doc = job.extract(force=force)
    extra = []
    from pdf2fb2.llm import BudgetExceeded, Client

    client = Client(job_dir=job.dir) if llm else None
    if client is not None and not client.key_file.exists():
        extra.append(checks.Check("модели", checks.WARN, f"нет ключа {client.key_file} — без них"))
        client = None
    if pages_to_ocr(doc):
        try:
            doc, ocr_check = job.ocr(doc, client, force=force)
        except BudgetExceeded as e:
            doc, ocr_check = job.ocr(doc, None, force=force)
            ocr_check.summary += f"; VLM не вызван: {e}"
            ocr_check.status = checks.WARN
        extra.append(ocr_check)
    built = build(doc, pdf)
    book, stats = built.book, built.stats
    (job.dir / "build").mkdir(exist_ok=True)
    job.path("build", "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1))
    from pdf2fb2.profile import apply_profile, make_profile
    from pdf2fb2.proofread import proofread

    if client:
        try:
            prof = make_profile(doc, client)
            apply_profile(book, prof)
            got = [
                k for k in ("title", "authors", "year", "genre", "annotation") if getattr(prof, k)
            ]
            st = checks.WARN if prof.rejected else checks.OK
            msg = f"из модели: {', '.join(got) or 'ничего'}; ${prof.cost:.4f}"
            extra.append(checks.Check("профиль", st, msg, prof.rejected))
        except BudgetExceeded as e:
            extra.append(checks.Check("профиль", checks.WARN, f"не выполнен: {e}"))
    try:
        pr = proofread(book, built.hyphen_guesses, client)
        st = checks.WARN if pr.errors else checks.OK
        summary = ", ".join(f"{k}: {v}" for k, v in sorted(pr.stats.items()))
        extra.append(checks.Check("вычитка", st, f"{summary}; ${pr.cost:.4f}", pr.errors))
    except BudgetExceeded as e:
        extra.append(checks.Check("вычитка", checks.WARN, f"не выполнена: {e}"))
    output.parent.mkdir(parents=True, exist_ok=True)
    write(book, output)
    rules = ", ".join(f"{k}: {v}" for k, v in sorted(stats.items()))
    stage = checks.Check("правила сборки", checks.OK, rules)
    report = checks.run(
        doc, book, fb2_path=output, extra_dropped=built.dropped, extra_checks=[stage, *extra]
    )
    report.save(job.path("report", "report.json"))
    output.with_suffix(".report.md").write_text(report.markdown(), encoding="utf-8")
    return report
