"""Конвейер: этапы по порядку, результат каждого — в work/<job>/<этап>/."""

from __future__ import annotations

import hashlib
import json
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pdf2fb2.build.rules import Built, build
from pdf2fb2.checks import report as checks
from pdf2fb2.extract import accents, glyphs
from pdf2fb2.extract.ocr import (
    MERGE_VERSION,
    LayerCheck,
    finish,
    foreign_layer,
    ocr_doc,
    pages_to_ocr,
)
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.ir import BODY, Doc
from pdf2fb2.output.fb2 import write

# версия этапа: меняется вместе с логикой — старый кэш тогда не используется
EXTRACT_VERSION = "10"

# быстрый просмотр начала книги (профиль при загрузке): столько страниц текстового слоя;
# сканы — tesseract пачками по QUICK_OCR_BATCH страниц (параллельно), пока не наберётся
# QUICK_OCR_CHARS знаков текста: титул скана бывает и на 11-й странице, после уведомления
# оцифровщика, штампов и пустых листов
QUICK_PAGES = 15
QUICK_OCR_BATCH = 6
QUICK_OCR_CHARS = 2000

# прогресс конвейера: (этап, сделано, всего); всего 0 — этап без счёта, только начался
Progress = Callable[[str, int, int], None]

_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
_locks_guard = threading.Lock()


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks[key]


def job_id(pdf: Path) -> str:
    """Задание определяется содержимым PDF: тот же файл — тот же кэш."""
    h = hashlib.sha256()
    with pdf.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def unrotated(pdf: Path, dest: Path) -> Path:
    """PDF, из которого читает конвейер: у повёрнутых страниц (`/Rotate`) поворот перенесён в
    содержимое (`remove_rotation`), вид страницы тот же. Иначе текстовый слой приходит в
    координатах неповёрнутой страницы, а картинка страницы — повёрнутой: вырезки областей
    пустеют (`FzErrorArgument`, 23a), строки идут вертикально, подсветка «PDF рядом» съезжает.
    Без повёрнутых страниц — сам `pdf`."""
    import pymupdf

    with pymupdf.open(pdf) as d:
        if not any(pg.rotation for pg in d):
            return pdf
        with _lock(str(dest)):
            if not dest.exists():
                for pg in d:
                    if pg.rotation:
                        pg.remove_rotation()
                tmp = dest.with_suffix(".tmp")
                d.save(tmp, garbage=1, deflate=True)
                tmp.replace(dest)
    return dest


class Job:
    def __init__(self, pdf: Path, work_root: Path) -> None:
        self.pdf = pdf  # исходный файл: по нему id задания и имя книги
        self.dir = work_root / job_id(pdf)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.src = unrotated(pdf, self.dir / "source.unrotated.pdf")  # из него читают этапы
        # кэш IR повёрнутой книги — под своим именем: старый, с вертикальными строками, не годен
        self._ir = "" if self.src == pdf else ".unrotated"

    def path(self, stage: str, name: str) -> Path:
        return self.dir / stage / name

    def _extract(self, **kw) -> Doc:
        doc = extract(self.src, **kw)
        doc.source = str(self.pdf)
        return doc

    def extract(self, force: bool = False, progress: Callable | None = None) -> Doc:
        cache = self.path("extract", f"ir.v{EXTRACT_VERSION}{self._ir}.json")
        if cache.exists() and not force:
            doc = Doc.load(cache)
            # IR, извлечённый до починки символов (23f), чинится при загрузке: новая версия
            # этапа выбросила бы и оплаченное распознавание; так же — диакритика (23h)
            glyphs.repair(doc, self.src)
            accents.repair(doc, self.src)
            return doc
        doc = self._extract(progress=progress)
        doc.save(cache)
        return doc

    def quick(self) -> Doc:
        """Начало книги за секунды: текстовый слой первых страниц без модели разметки, для
        сканов — tesseract нескольких страниц. Только для профиля (название, авторы)."""
        cache = self.path("quick", f"ir.v{EXTRACT_VERSION}{self._ir}.json")
        with _lock(str(cache)):  # сервис зовёт это из двух потоков: при загрузке и в сборке
            if cache.exists():
                return Doc.load(cache)
            doc = self._extract(max_pages=QUICK_PAGES, layout=False)
            scans = pages_to_ocr(doc)
            for i in range(0, len(scans), QUICK_OCR_BATCH):
                ocr_doc(doc, self.src, None, pages=scans[i : i + QUICK_OCR_BATCH])
                if (
                    sum(len(ln.text.strip()) for ln in doc.lines if ln.role == BODY)
                    >= QUICK_OCR_CHARS
                ):
                    break
            tmp = cache.with_suffix(".tmp")
            doc.save(tmp)
            tmp.replace(cache)
            return doc

    def ocr(
        self,
        doc: Doc,
        client,
        force: bool = False,
        progress: Callable | None = None,
        pages: list[int] | None = None,
    ) -> tuple[Doc, checks.Check]:
        """Этап 9: распознать сканы и испорченные страницы (`pages`, по умолчанию —
        `pages_to_ocr`); IR с распознанным текстом — в кэш. Если в кэше распознаны не все
        нужные страницы (правило выбора страниц изменилось), распознаются только
        недостающие — уже оплаченное не повторяется."""
        # сведение строк с VLM менялось (MERGE_VERSION) — кэш под новым именем; без VLM
        # сводить нечего, и кэш tesseract прежний
        mode = f"m{MERGE_VERSION}.vlm" if client is not None else "tess"
        base = set(pages_to_ocr(doc))
        want = sorted(set(base if pages is None else pages))
        # страницы сверх `pages_to_ocr` (чужой слой) — кэш под своим именем, чтобы прежний
        # кэш остался тем, чем был; начинаем с него — оплаченные страницы не повторяются
        tag = ".layer" if set(want) - base else ""

        def name(tag: str, mode: str) -> Path:
            return self.path("ocr", f"ir.v{EXTRACT_VERSION}{self._ir}{tag}.{mode}.json")

        cache = name(tag, mode)
        meta = cache.with_suffix(".check.json")
        # с чего начать: свой кэш, кэш прежнего сведения, кэш без чужого слоя
        modes = [mode, "vlm"] if client is not None else [mode]
        starts = [name(t, m) for t in dict.fromkeys([tag, ""]) for m in modes]
        start = next((p for p in starts if p.with_suffix(".check.json").exists()), None)
        old: checks.Check | None = None
        if start is not None and start.exists() and not force:
            old = checks.Check(**json.loads(start.with_suffix(".check.json").read_text("utf-8")))
            cached = Doc.load(start)
            glyphs.repair(cached, self.src)  # кэш до починки символов (23f)
            accents.repair(cached, self.src)  # и до сведения диакритики (23h)
            have = {p.index for p in cached.pages if p.ocr}
            if start.name.endswith(".vlm.json") and f".{mode}." not in start.name:
                # кэш прежнего сведения: строки сводятся заново по ответам VLM из кэша
                # моделей, без оплаты; страница без ответа в кэше остаётся как была
                vlm_pages = sorted(p.index for p in cached.pages if p.ocr == "vlm")
                ocr_doc(
                    cached, self.src, client, progress=progress, pages=vlm_pages, cache_only=True
                )
            need = [p for p in want if p not in have]
            if not need:
                finish(cached)  # правила после распознавания могли измениться — OCR не повторяем
                if start != cache:
                    cached.save(cache)
                    meta.write_text(json.dumps(old.__dict__, ensure_ascii=False), "utf-8")
                return cached, old
            doc, want = cached, need
        res = ocr_doc(doc, self.src, client, progress=progress, pages=want)
        if client is None:
            status, summary = checks.WARN, f"{len(res.pages)} стр. только tesseract (без VLM)"
        else:
            ok = res.matched / res.words if res.words else 1.0
            status = checks.WARN if res.weak_pages or res.errors else checks.OK
            summary = (
                f"{len(res.pages)} стр.; слов tesseract подтверждено VLM {ok:.1%};"
                f" строк только с текстом tesseract {res.tess_only}; ${res.cost:.4f}"
            )
        details = res.errors + res.weak_pages
        if old is not None:  # дораспознаны недостающие страницы
            summary = f"{old.summary}; ещё {summary}"
            status = checks.WARN if checks.WARN in (old.status, status) else old.status
            details = old.details + details
        check = checks.Check("распознавание", status, summary, details)
        doc.save(cache)
        meta.write_text(json.dumps(check.__dict__, ensure_ascii=False), encoding="utf-8")
        return doc, check

    def layer(self, doc: Doc) -> LayerCheck:
        """Чужой плохой OCR-слой скана: какие страницы распознать заново (`foreign_layer`).
        tesseract выборки — в кэше свидетеля «сверка с картинкой»."""
        return foreign_layer(doc, self.src, self.dir / "witness")


def _client(job: Job, llm: bool):
    """Клиент моделей; None и причина, если моделей нет."""
    from pdf2fb2.llm.client import Client

    if not llm:
        return None, ""
    client = Client(job_dir=job.dir)
    if not client.key_file.exists():
        return None, f"нет ключа {client.key_file} — без них"
    return client, ""


def quick_profile(job: Job, client, doc: Doc | None = None):
    """Профиль по началу книги. При загрузке и в сборке запрос к модели один и тот же —
    второй раз ответ берётся из кэша. `doc` — полный IR скана, распознанный VLM: по нему
    профиль точнее, чем по tesseract, и это стоит ещё одного дешёвого вызова."""
    from pdf2fb2.stages.profile import make_profile

    quick = job.quick()
    if doc is not None and any(p.ocr for p in quick.pages):
        if any(p.ocr == "vlm" for p in doc.pages[: len(quick.pages)]):
            return make_profile(doc, client)
    return make_profile(quick, client)


def quick_info(pdf: Path, work_root: Path, llm: bool = True) -> tuple[str, str]:
    """Название и авторы сразу после загрузки (этап 13): модель по началу книги, без
    модели или без бюджета — метаданные PDF. Пустая строка — не нашлось."""
    from pdf2fb2.build.rules import doc_authors, doc_title
    from pdf2fb2.llm.client import BudgetExceeded

    job = Job(pdf, work_root)
    doc = job.quick()
    title = doc_title(doc)
    title = "" if title == Path(doc.source).stem else title
    authors = [a for a in doc_authors(doc) if a.nickname != "Неизвестный автор"]
    client, _ = _client(job, llm)
    if client is not None:
        try:
            prof = quick_profile(job, client)
            title = prof.title or title
            authors = prof.authors or authors
        except BudgetExceeded:
            pass
    names = [" ".join(p for p in (a.first_name, a.last_name) if p) or a.nickname for a in authors]
    return title, ", ".join(n for n in names if n)


def _review(job: Job, doc: Doc, book, report: checks.Report, pdf: Path, client, structure, stage):
    """Этап 18: замечания модели-рецензента. Без моделей — пропуск; книгу не меняет."""
    from pdf2fb2.llm.client import BudgetExceeded
    from pdf2fb2.stages.review import review

    if client is None:
        return checks.Check("рецензент", checks.OK, "пропущен: без моделей"), [], []
    stage("рецензент")
    try:
        rv = review(doc, book, report.checks, pdf, client, structure)
    except BudgetExceeded as e:
        return checks.Check("рецензент", checks.WARN, f"не выполнен: {e}"), [], []
    rv.save(job.path("review", "review.json"))
    return rv.check(), rv.lines(), rv.notes


def _repair(job: Job, doc: Doc, book, pdf: Path, client, built, notes, stage):
    """Этап 19: переделка разорванных таблиц (VLM + проверка кодом + откат). Без моделей —
    пропуск с замечанием в отчёте."""
    from pdf2fb2.stages import repair

    if client is None:
        return repair.Result(skipped="без моделей")
    stage("переделка")
    res = repair.repair(doc, book, pdf, client, built.cell, notes)
    res.save(job.path("repair", "repair.json"))
    return res


def _judge(job: Job, doc: Doc, book, pdf: Path, client, pages: int | None, stage):
    """Этап 23d: судья по выборке страниц — строка «разрывы абзацев на N стр. из M» в шапке
    отчёта (решение 0064). Без моделей или с `pages=0` — пропуск; книгу не меняет."""
    from pdf2fb2.stages import judge

    if client is None:
        return judge.Result(skipped="без моделей")
    if pages is None:
        pages = judge.settings(client)[0]
    if pages <= 0:
        return judge.Result(skipped="выключен")
    stage("судья")
    res = judge.judge_book(doc, book, pdf, client, pages=pages)
    res.save(job.path("judge", "judge.json"))
    return res


def _worse(before: checks.Report, after: checks.Report) -> str:
    """Чем проверки полноты после переделки хуже, чем до; пусто — не хуже."""
    rank = {checks.OK: 0, checks.WARN: 1, checks.FAIL: 2}
    b = {c.name: c for c in before.checks}
    for c in after.checks:
        old = b.get(c.name)
        if c.name in ("происхождение", "покрытие слов", "лишний текст", "формат FB2") and old:
            if rank[c.status] > rank[old.status]:
                return f"«{c.name}» стала {c.status}"
            for k in ("coverage", "low_pages", "extra"):
                o, n = old.numbers.get(k), c.numbers.get(k)
                if o is not None and n is not None and (n < o if k == "coverage" else n > o):
                    return f"«{c.name}»: {k} {o} → {n}"
    return ""


@dataclass
class Assembled:
    """Книга после сборки и вычитки и проверки этих этапов (для отчёта)."""

    built: Built
    checks: list[checks.Check]
    srev: object  # structure.Result

    def rules_check(self) -> checks.Check:
        rules = ", ".join(f"{k}: {v}" for k, v in sorted(self.built.stats.items()))
        return checks.Check("правила сборки", checks.OK, rules)


def assemble(doc: Doc, pdf: Path, client=None, prof=None, stage=None) -> Assembled:
    """Сборка (с правкой заголовков и видами блоков), профиль и вычитка — то, что `convert`
    делает между распознаванием и проверками. Без клиента — только правила (бесплатно);
    так же собирает книгу `mutate` для мутационного тестирования проверок."""
    from pdf2fb2.build.rules import doc_title
    from pdf2fb2.llm.client import BudgetExceeded
    from pdf2fb2.stages import blocks, structure
    from pdf2fb2.stages.profile import apply_profile
    from pdf2fb2.stages.proofread import proofread

    def mark(name: str):
        return stage(name) if stage is not None else None

    mark("сборка")
    srev = structure.Result()
    out: list[checks.Check] = []

    def revise(doc, by_page, found, body_size) -> None:
        nonlocal srev
        title = (prof.title if prof and prof.title else "") or doc_title(doc)
        srev = structure.revise(doc, by_page, found, body_size, client, title)

    def classify(groups, pdf_doc):
        title = (prof.title if prof and prof.title else "") or doc_title(doc)
        body = f"{doc.stats.get('body_font', '?')} {doc.stats.get('body_size', '?')}"
        return blocks.classify(client, groups, pdf_doc, title, doc.stats.get("lang", "?"), body)

    built = build(doc, pdf, revise=revise, classify=classify)
    book = built.book
    if prof is not None:
        apply_profile(book, prof)
        got = [k for k in ("title", "authors", "year", "genre", "annotation") if getattr(prof, k)]
        st = checks.WARN if prof.rejected else checks.OK
        msg = f"из модели: {', '.join(got) or 'ничего'}; ${prof.cost:.4f}"
        out.append(checks.Check("профиль", st, msg, prof.rejected))
    out.append(structure.check(srev))
    if built.blocks is not None:
        out.append(blocks.check(built.blocks))
    try:
        pr = proofread(book, built.hyphen_guesses, client, progress=mark("вычитка"))
        st = checks.WARN if pr.errors else checks.OK
        summary = ", ".join(f"{k}: {v}" for k, v in sorted(pr.stats.items()))
        out.append(checks.Check("вычитка", st, f"{summary}; ${pr.cost:.4f}", pr.errors))
    except BudgetExceeded as e:
        out.append(checks.Check("вычитка", checks.WARN, f"не выполнена: {e}"))
    return Assembled(built, out, srev)


def convert(
    pdf: Path,
    output: Path,
    work_root: Path,
    force: bool = False,
    llm: bool = True,
    progress: Progress | None = None,
    pages: Path | None = None,
    judge_pages: int | None = None,
) -> checks.Report:
    """PDF -> FB2 + отчёт проверок (`<output>.report.md` рядом и в папке задания).
    `progress` получает этап и счёт по страницам или вызовам модели; `pages` — куда записать
    карту «элемент FB2 → места в PDF» для просмотра книги рядом с PDF (`pdfview`);
    `judge_pages` — страниц выборки судьи (None — из конфига, 0 — без судьи)."""

    def stage(name: str):
        if progress is None:
            return None
        progress(name, 0, 0)
        return lambda done, total: progress(name, done, total)

    job = Job(pdf, work_root)
    pdf = job.src  # дальше этапы читают PDF без поворота страниц
    doc = job.extract(force=force, progress=stage("разметка"))
    extra = []
    from pdf2fb2.llm.client import BudgetExceeded

    client, why = _client(job, llm)
    if why:
        extra.append(checks.Check("модели", checks.WARN, why))
    # чужой слой заменяется только распознаванием VLM: tesseract по дореформенному скану
    # бывает хуже чужого слоя (справочный набор: пропущено 25% со слоем, 60% с tesseract)
    lay = job.layer(doc) if client is not None else LayerCheck()
    base = pages_to_ocr(doc)
    if base or lay.pages:
        tick = stage("распознавание")
        try:
            scans = sorted(set(base) | set(lay.pages))
            doc, ocr_check = job.ocr(doc, client, force=force, progress=tick, pages=scans)
        except BudgetExceeded as e:
            lay = LayerCheck()
            doc, ocr_check = job.ocr(doc, None, force=force, progress=tick, pages=base)
            ocr_check.summary += f"; VLM не вызван: {e}"
            ocr_check.status = checks.WARN
        if lay.pages:
            ocr_check.summary += (
                f"; чужой слой скана: со своим распознаванием tesseract совпадает"
                f" {lay.agreement:.0%} слов (медиана {lay.sampled} стр.) — {len(lay.pages)} стр."
                " распознаны заново"
            )
        extra.append(ocr_check)
    # профиль — до сборки: название книги нужно и модели структуры
    prof = None
    if client:
        stage("профиль")
        try:
            prof = quick_profile(job, client, doc)
        except BudgetExceeded as e:
            extra.append(checks.Check("профиль", checks.WARN, f"не выполнен: {e}"))
    asm = assemble(doc, pdf, client, prof, stage)
    built, book, stats = asm.built, asm.built.book, asm.built.stats
    (job.dir / "build").mkdir(exist_ok=True)
    job.path("build", "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1))
    job.path("build", "structure.json").write_text(
        json.dumps(asm.srev.__dict__, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    if built.blocks is not None:
        job.path("build", "blocks.json").write_text(
            json.dumps(built.blocks.__dict__, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    extra += asm.checks
    stage("проверки")
    output.parent.mkdir(parents=True, exist_ok=True)
    write(book, output, (doc, pages) if pages else None)
    rules_check = asm.rules_check()

    def run_checks() -> checks.Report:
        return checks.run(
            doc,
            book,
            fb2_path=output,
            extra_dropped=built.dropped,
            extra_checks=[rules_check, *extra],
            structure=built.structure,
            pdf=pdf,
            witness_cache=job.dir / "witness",
        )

    report = run_checks()
    rv_check, rv_lines, rv_notes = _review(
        job, doc, book, report, pdf, client, built.structure, stage
    )
    fix = _repair(job, doc, book, pdf, client, built, rv_notes, stage)
    if fix.changed:
        # книга изменилась: FB2 и проверки кода — заново; рецензент видел книгу до переделки
        write(book, output, (doc, pages) if pages else None)
        after = run_checks()
        why = _worse(report, after)
        if why:  # полнота пострадала — все переделки назад
            fix.undo(f"откат всех переделок: {why}")
            write(book, output, (doc, pages) if pages else None)
        else:
            report = after
            rv_check.summary += "; смотрел книгу до переделки"
        fix.save(job.path("repair", "repair.json"))
    report.add(fix.check())
    report.add(rv_check, rv_lines)
    jr = _judge(job, doc, book, pdf, client, judge_pages, stage)
    report.add(jr.check())
    report.judge = jr.line()
    report.save(job.path("report", "report.json"))
    output.with_suffix(".report.md").write_text(report.markdown(), encoding="utf-8")
    return report
