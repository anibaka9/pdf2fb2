"""Регрессионный набор: `pdf2fb2-lab bench` прогоняет образцы обычным конвейером и сравнивает
ключевые цифры отчёта и скелет книги с эталоном — с прошлым прогоном.

Книги идут последовательно: модель разметки и tesseract сами занимают все ядра, а траты
на модели считаются по журналу задания до и после книги. Кэш этапов и ответов модели —
общий с `convert`, повторный прогон без правок кода почти бесплатный.

По умолчанию берётся только рабочий набор `~/books/samples`; невиденные наборы
(`~/books/holdout*`) — лишь если их передать явно.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path

from pdf2fb2.checks.report import ADVISORY
from pdf2fb2_lab import assertions, blockref, refeval

SAMPLES = Path("~/books/samples").expanduser()
RUNS = Path("~/books/bench-runs").expanduser()

RANK = {"ok": 0, "warn": 1, "fail": 2}
MARK = {"ok": "✅", "warn": "⚠️", "fail": "❌", None: "—"}

# метрика: (подпись, лучше больше? None — не оценивается, только показывается)
METRICS: dict[str, tuple[str, bool | None]] = {
    "coverage": ("покрытие", True),
    "low_pages": ("стр. <99%", False),
    "extra": ("лишний текст", False),
    "broken": ("абзацы оборваны", False),
    "hyphen": ("абзацы с переносом", False),
    "broken_inner": ("врезки и стихи оборваны", False),
    "broken_marks": ("оборваны на метке страницы", False),
    "broken_sup": ("оборваны на надстрочной цифре", False),
    "headings": ("заголовков", None),
    "depth": ("глубина", None),
    "struct_matched": ("пунктов источника найдено", True),
    "struct_expected": ("пунктов источника", None),
    "outline_recall": ("скелет: полнота", True),
    "outline_precision": ("скелет: точность", True),
    "outline_levels": ("скелет: уровни", True),
    "struct_model_added": ("модель: заголовков добавлено", None),
    "struct_model_removed": ("модель: заголовков снято", None),
    "struct_model_rejected": ("модель: правок отклонено", None),
    "blocks_hit": ("блоки: примеров эталона на месте", True),
    "blocks_false": ("блоки: обычный текст ушёл в блок", False),
    "ref_text_dist": ("эталон: расхождение текста", False),
    "ref_missing": ("эталон: пропущено", False),
    "ref_missing_layer": ("эталон: пропущено, есть в слое PDF", False),
    "ref_extra": ("эталон: лишнее", False),
    "ref_order": ("эталон: не на месте", False),
    "ref_service": ("эталон: служебное", False),
    "ref_para_f1": ("эталон: абзацы F1", True),
    "ref_para_broken": ("эталон: абзацы разорваны", False),
    "ref_para_glued": ("эталон: абзацы склеены", False),
    "ref_head_recall": ("эталон: заголовки, полнота", True),
    "ref_head_precision": ("эталон: заголовки, точность", True),
    "ref_head_levels": ("эталон: заголовки, уровни", True),
    "ref_notes_f1": ("эталон: сноски F1", True),
    "assert_passed": ("утверждений выполнено", True),
    "assert_total": ("утверждений", None),
    "notes": ("сносок", None),
    "note_refs": ("ссылок на сноски", None),
    "notes_dangling": ("ссылок без сноски", False),
    "notes_orphan": ("сносок без ссылки", False),
    "sup_marks": ("надстрочных цифр без ссылки", False),
    "tables": ("таблиц", None),
    "images": ("рисунков", None),
    "formulas": ("формул", None),
    "review_notes": ("рецензент: замечаний", None),
    "review_dropped": ("рецензент: отброшено", None),
    # переделка таблиц: больше переделанных — лучше, только если проверки не хуже
    "repair_changed": ("переделка: переделано", None),
    "repair_rolled_back": ("переделка: откат", None),
    # траты падают до нуля, когда ответы уже в кэше, — это не улучшение: только показываем
    "cost": ("траты, $", None),
    "seconds": ("время, с", None),
}


def find_pdfs(paths: Iterable[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        p = p.expanduser()
        if p.is_dir():
            out += sorted(x for x in p.rglob("*") if x.suffix.lower() == ".pdf")
        elif p.suffix.lower() == ".pdf" and p.is_file():
            out.append(p)
    return out


def find_reference(directory: Path, stem: str, suffix: str = ".txt") -> Path | None:
    """Эталон книги: файл с тем же именем, иначе самый длинный, чьё имя — начало имени PDF
    (эталоны скелетов назывались короче: `Brayant_Kompyuternye-sistemy-a.txt`)."""
    if not directory.is_dir():
        return None
    exact = directory / f"{stem}{suffix}"
    if exact.is_file():
        return exact
    cands = [f for f in directory.glob(f"*{suffix}") if stem.startswith(f.stem)]
    return max(cands, key=lambda f: len(f.stem)) if cands else None


# Эталоны других видов (`<samples>/<папка>/<имя>.txt`) → оценщик (FB2, файл эталона) →
# словарь цифр. Виды блоков (`blocks/`) — `blockref.score`, утверждения о страницах
# (`assertions/`) — `assertions.score`; без оценщика (None) в итоге отмечается только, что
# эталон есть.
SCORERS: dict[str, Callable[[Path, Path], dict] | None] = {
    "blocks": blockref.score,
    "assertions": assertions.score,
    "gold": refeval.score,
}
# расширение файла эталона, если не .txt: эталон справочного набора (`refgold.py`) — JSON
SUFFIX = {"gold": ".json"}
REF_KEYS = (
    "text_dist",
    "missing",
    "missing_layer",
    "extra",
    "order",
    "service",
    "para_f1",
    "para_broken",
    "para_glued",
    "head_recall",
    "head_precision",
    "head_levels",
    "notes_f1",
)


def revision() -> str:
    """Короткий коммит; `-dirty`, если код конвейера или лаборатории правлен поверх него."""
    import pdf2fb2

    here = Path(__file__).parent
    # правки смотрим в обоих пакетах: мерится код `pdf2fb2` (до 24f это был весь пакет,
    # после 24f по ошибке — только папка лаборатории)
    code = [str(Path(pdf2fb2.__file__).parent), str(here)]
    try:
        rev = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(here), "status", "--porcelain", "--", *code],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        return rev + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "norev"


def _spend(path: Path) -> tuple[int, float]:
    """Число записей и сумма в журнале трат задания."""
    if not path.exists():
        return 0, 0.0
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return len(lines), sum(json.loads(ln).get("cost", 0.0) for ln in lines)


def summarize(report: dict) -> dict:
    """Ключевые цифры из `report.json`."""
    by = {c["name"]: c for c in report.get("checks", [])}

    def num(check: str, key: str, default=None):
        return (by.get(check) or {}).get("numbers", {}).get(key, default)

    m = report.get("metrics", {})
    return {
        "status": report.get("status"),
        "checks": {c["name"]: c["status"] for c in report.get("checks", [])},
        "coverage": m.get("coverage"),
        "low_pages": num("покрытие слов", "low_pages"),
        "extra": m.get("extra"),
        "broken": num("форма абзацев", "broken"),
        "hyphen": num("форма абзацев", "hyphen"),
        "broken_inner": num("форма абзацев", "broken_inner"),
        "broken_marks": num("форма абзацев", "broken_marks"),
        "broken_sup": num("форма абзацев", "broken_sup"),
        "headings": num("структура", "headings"),
        "depth": num("структура", "depth"),
        "struct_source": num("структура", "source"),
        "struct_matched": num("структура", "matched"),
        "struct_expected": num("структура", "expected"),
        "struct_model_added": num("заголовки: модель", "added"),
        "struct_model_removed": num("заголовки: модель", "removed"),
        "struct_model_rejected": num("заголовки: модель", "rejected"),
        "notes": m.get("notes"),
        "note_refs": num("сноски", "refs"),
        "notes_dangling": num("сноски", "dangling"),
        "notes_orphan": num("сноски", "orphan"),
        "sup_marks": num("сноски", "sup_marks"),
        "tables": m.get("blocks_table"),
        "images": m.get("blocks_image"),
        "formulas": m.get("blocks_formula"),
        "pages": m.get("pages"),
        # рецензент — мнение модели: число замечаний показываем, но не оцениваем
        "review_notes": num("рецензент", "notes"),
        "review_dropped": num("рецензент", "dropped"),
        "review_kinds": num("рецензент", "kinds"),
        "review_cost": num("рецензент", "cost"),
        "repair_targets": num("переделка", "targets"),
        "repair_changed": num("переделка", "changed"),
        "repair_rolled_back": num("переделка", "rolled_back"),
        "repair_cost": num("переделка", "cost"),
    }


def run_book(pdf: Path, work: Path, llm: bool, samples: Path, force: bool = False) -> dict:
    from pdf2fb2.checks import outline
    from pdf2fb2.pipeline import Job, convert

    job = Job(pdf, work)
    out = job.dir / "bench" / "book.fb2"
    spend_log = job.dir / "llm" / "spend.jsonl"
    n0, c0 = _spend(spend_log)
    t0 = time.monotonic()
    row: dict = {"name": pdf.stem, "pdf": str(pdf), "job": job.dir.name}
    try:
        # судья отчёта (этап 23d) — платный и для живых книг; у лаборатории свой судья
        convert(pdf, out, work_root=work, force=force, llm=llm, judge_pages=0)
    except Exception as e:  # noqa: BLE001 — книга упала, набор идёт дальше
        row.update(status="error", error=f"{type(e).__name__}: {e}")
        row["seconds"] = round(time.monotonic() - t0, 1)
        return row
    row["seconds"] = round(time.monotonic() - t0, 1)
    n1, c1 = _spend(spend_log)
    row["llm_calls"] = n1 - n0
    row["cost"] = round(c1 - c0, 5)
    report = json.loads(job.path("report", "report.json").read_text(encoding="utf-8"))
    row.update(summarize(report))
    ref = find_reference(samples / "outlines", pdf.stem)
    if ref is not None:
        sc = outline.compare(outline.read(out), outline.load_expected(ref))
        row.update(
            outline_ref=ref.name,
            outline_recall=round(sc.recall, 4),
            outline_precision=round(sc.precision, 4),
            outline_levels=round(sc.levels, 4),
            outline_matched=sc.matched,
            outline_expected=sc.expected,
            outline_found=sc.found,
            outline_missing=sc.missing[:20],
            outline_extra=sc.extra[:20],
        )
    for kind, scorer in SCORERS.items():
        ref = find_reference(samples / kind, pdf.stem, SUFFIX.get(kind, ".txt"))
        if ref is None:
            continue
        if scorer is None:
            row[kind] = {"reference": ref.name, "scored": False}
        elif kind == "gold":  # эталону нужен и PDF: пропущенное есть ли в слое
            row[kind] = refeval.score(out, ref, pdf)
        else:
            row[kind] = scorer(out, ref)
    sc = row.get("blocks") or {}
    if sc.get("scored"):
        row.update(blocks_hit=sc["hit"], blocks_found=sc["found"], blocks_false=sc["false"])
    sc = row.get("assertions") or {}
    if sc.get("scored"):
        row.update(assert_passed=sc["passed"], assert_total=sc["total"])
    sc = row.get("gold") or {}
    if sc.get("scored"):
        row.update({f"ref_{k}": sc.get(k) for k in REF_KEYS})
    return row


def run(
    pdfs: list[Path],
    work: Path,
    llm: bool = True,
    samples: Path = SAMPLES,
    force: bool = False,
    log: Callable[[str], None] = print,
) -> dict:
    books = []
    for i, pdf in enumerate(pdfs, 1):
        log(f"[{i}/{len(pdfs)}] {pdf.name} …")
        row = run_book(pdf, work, llm, samples, force)
        log(f"[{i}/{len(pdfs)}] {pdf.name}: {row.get('status')}, {row.get('seconds')} с")
        books.append(row)
    return {
        "time": datetime.now().isoformat(timespec="seconds"),
        "revision": revision(),
        "llm": llm,
        "work": str(work),
        "books": books,
    }


# --- сохранение и сравнение -------------------------------------------------------------


def save(result: dict, runs: Path = RUNS) -> Path:
    runs.mkdir(parents=True, exist_ok=True)
    stamp = result["time"].replace(":", "").replace("-", "")[:15]
    mode = "" if result.get("llm", True) else "-nollm"
    path = runs / f"{stamp}-{result['revision']}{mode}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def on_main(rev: str) -> bool:
    """Ревизия прогона — коммит из `main` (origin/main или локальный), без правок поверх."""
    if not rev or rev.endswith("-dirty") or rev == "norev":
        return False
    here = Path(__file__).parent
    for ref in ("origin/main", "main"):
        r = subprocess.run(
            ["git", "-C", str(here), "merge-base", "--is-ancestor", rev, ref],
            capture_output=True,
            check=False,
        )
        if r.returncode == 0:
            return True
    return False


def previous(
    runs: Path,
    llm: bool,
    exclude: Path | None = None,
    is_main: Callable[[str], bool] = on_main,
) -> Path | None:
    """С чем сравнивать: последний прогон в том же режиме (с моделями или без) на ревизии из
    `main`; если таких нет — просто последний. В `bench-runs` пишут параллельные сессии со
    своих веток, и «последний вообще» может оказаться чужой незавершённой работой."""
    if not runs.is_dir():
        return None
    cands = []
    for f in sorted(runs.glob("*.json")):
        if exclude is not None and f.resolve() == exclude.resolve():
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if d.get("llm", True) == llm and "books" in d:
            cands.append((d.get("time", ""), f, d.get("revision", "")))
    if not cands:
        return None
    main = [c for c in cands if is_main(c[2])]
    return max(main or cands)[1]


PERCENT = ("coverage", "extra", "broken", "hyphen", "broken_inner")


def _fmt(key: str, v, precise: bool = False) -> str:
    if v is None:
        return "—"
    if key.startswith("ref_") and key not in ("ref_para_broken", "ref_para_glued"):
        return f"{v:.2%}" if precise else f"{v:.1%}"
    if key in PERCENT or key.startswith("outline_"):
        if precise:
            return f"{v:.3%}"
        return f"{v:.2%}" if key in ("coverage", "extra") else f"{v:.0%}"
    if key == "cost":
        return f"{v:.4f}"
    return str(v)


def table(result: dict) -> str:
    cols = [
        ("книга", lambda b: b["name"][:28]),
        ("итог", lambda b: MARK.get(b.get("status"), "💥")),
        ("покрытие", lambda b: _fmt("coverage", b.get("coverage"))),
        ("лишнее", lambda b: _fmt("extra", b.get("extra"))),
        ("обрыв", lambda b: _fmt("broken", b.get("broken"))),
        ("загол.", lambda b: _fmt("headings", b.get("headings"))),
        (
            "источник",
            lambda b: (
                f"{b.get('struct_source') or '—'} {b['struct_matched']}/{b['struct_expected']}"
                if b.get("struct_expected") is not None
                else (b.get("struct_source") or "—")
            ),
        ),
        (
            "скелет П/Т/У",
            lambda b: (
                "/".join(
                    _fmt("outline_", b[k])
                    for k in ("outline_recall", "outline_precision", "outline_levels")
                )
                if "outline_recall" in b
                else "—"
            ),
        ),
        (
            "блоки",
            lambda b: f"{b['blocks_hit']}/{b['blocks_found']}" if "blocks_hit" in b else "—",
        ),
        (
            "утв.",
            lambda b: f"{b['assert_passed']}/{b['assert_total']}" if "assert_total" in b else "—",
        ),
        ("эталон: текст/абз./загол./сноски", _ref_cell),
        (
            "сноски",
            lambda b: (
                f"{b.get('notes', '—')}/{b.get('note_refs', '—')}"
                if b.get("notes") is not None
                else "—"
            ),
        ),
        (
            "рецензент",
            lambda b: (
                f"{b['review_notes']} (−{b.get('review_dropped') or 0})"
                if b.get("review_notes") is not None
                else "—"
            ),
        ),
        (
            "переделка",
            lambda b: (
                f"{b['repair_changed']}/{b['repair_targets']}"
                if b.get("repair_targets") is not None
                else "—"
            ),
        ),
        ("табл.", lambda b: _fmt("tables", b.get("tables"))),
        ("рис.", lambda b: _fmt("images", b.get("images"))),
        ("$", lambda b: _fmt("cost", b.get("cost"))),
        ("с", lambda b: _fmt("seconds", b.get("seconds"))),
    ]
    rows = [[h for h, _ in cols]] + [[f(b) for _, f in cols] for b in result["books"]]
    lines = ["| " + " | ".join(r) + " |" for r in rows]
    lines.insert(1, "|" + "|".join("---" for _ in cols) + "|")
    return "\n".join(lines)


def _ref_cell(b: dict) -> str:
    if b.get("ref_text_dist") is None:
        return "—"

    def pc(k: str) -> str:
        v = b.get(k)
        return "—" if v is None else f"{v:.0%}"

    return (
        f"{b['ref_text_dist']:.1%} / {pc('ref_para_f1')} / {pc('ref_head_recall')}"
        f" / {pc('ref_notes_f1')}"
    )


def slices(result: dict) -> str:
    """Эталонные метрики справочного набора по срезам (средние по книгам)."""
    rows = refeval.by_slice([b.get("gold") or {} for b in result["books"]])
    if not rows:
        return ""
    head = ["срез", "книг"] + [label for _, label, _ in refeval.SUMMARY]
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    for name in sorted(rows, key=lambda n: (n == "все", n)):
        r = rows[name]
        cells = [name, str(r["books"])]
        for key, _, _ in refeval.SUMMARY:
            v = r.get(key)
            cells.append("—" if v is None else f"{v:.1%}")
        lines.append("| " + " | ".join(cells) + " |")
    return "Эталон по срезам:\n" + "\n".join(lines)


def classes(result: dict) -> str:
    """Утверждения о страницах по классам дефектов, по всем книгам: «класс: прошло/всего»."""
    by: dict[str, list[int]] = {}
    for b in result["books"]:
        for cls, (ok, total) in ((b.get("assertions") or {}).get("by_class") or {}).items():
            row = by.setdefault(cls, [0, 0])
            row[0] += ok
            row[1] += total
    if not by:
        return ""
    ok = sum(v[0] for v in by.values())
    total = sum(v[1] for v in by.values())
    parts = ", ".join(f"{c} {v[0]}/{v[1]}" for c, v in sorted(by.items()))
    return f"Утверждения: {ok}/{total} — {parts}"


def _better(key: str, old, new) -> int:
    """+1 — стало лучше, −1 — хуже, 0 — не изменилось или не оценивается."""
    if old == new or old is None or new is None:
        return 0
    up = METRICS.get(key, ("", None))[1]
    if up is None:
        return 0
    return 1 if (new > old) == up else -1


def diff(old: dict, new: dict) -> str:
    """Что изменилось по каждой книге: статусы проверок и цифры; ↑ — лучше, ↓ — хуже."""
    prev = {b["name"]: b for b in old.get("books", [])}
    out: list[str] = []
    totals = [0, 0]
    for b in new["books"]:
        o = prev.get(b["name"])
        if o is None:
            out.append(f"- {b['name']}: новая книга в наборе")
            continue
        changes: list[str] = []
        if o.get("status") != b.get("status"):
            s = RANK.get(b.get("status"), 3) < RANK.get(o.get("status"), 3)
            totals[0 if s else 1] += 1
            changes.append(
                f"{'↑' if s else '↓'} итог {MARK.get(o.get('status'), o.get('status'))}"
                f" → {MARK.get(b.get('status'), b.get('status'))}"
            )
        oc, nc = o.get("checks") or {}, b.get("checks") or {}
        for name in sorted(set(oc) | set(nc)):
            a, z = oc.get(name), nc.get(name)
            if a == z:
                continue
            if a is None or z is None:
                changes.append(f"· {name}: {MARK.get(a, a)} → {MARK.get(z, z)}")
                continue
            if name in ADVISORY:  # мнение модели: показываем, не оцениваем
                changes.append(f"· {name}: {MARK[a]} → {MARK[z]}")
                continue
            s = RANK[z] < RANK[a]
            totals[0 if s else 1] += 1
            changes.append(f"{'↑' if s else '↓'} {name}: {MARK[a]} → {MARK[z]}")
        for key, (label, _) in METRICS.items():
            a, z = o.get(key), b.get(key)
            if a == z or (a is None and z is None):
                continue
            if key == "seconds":  # время шумное: только заметные изменения
                if a is None or z is None or abs(z - a) < max(5, 0.25 * a):
                    continue
            if key == "cost" and a is not None and z is not None and abs(z - a) < 1e-4:
                continue
            s = _better(key, a, z)
            if s:
                totals[0 if s > 0 else 1] += 1
            mark = {1: "↑", -1: "↓", 0: "·"}[s]
            changes.append(f"{mark} {label}: {_fmt(key, a, True)} → {_fmt(key, z, True)}")
        fixed, broke = assertions.changes(o.get("assertions"), b.get("assertions"))
        for word, rows in (("сломалось", broke), ("стало выполняться", fixed)):
            if rows:
                changes.append(f"  утверждений {word} {len(rows)}:")
                changes += [f"    [{r['cls']}] {r['key']} — {r['detail']}" for r in rows[:15]]
                if len(rows) > 15:
                    changes.append(f"    … ещё {len(rows) - 15}")
        for key, word in (("outline_missing", "пропал из скелета"), ("outline_extra", "лишний")):
            gone = [t for t in b.get(key) or [] if t not in (o.get(key) or [])]
            if gone:
                changes.append(f"  {word}: " + "; ".join(f"«{t[:50]}»" for t in gone[:5]))
        if changes:
            out.append(f"- {b['name']}:\n" + "\n".join(f"    {c}" for c in changes))
    for name in prev.keys() - {b["name"] for b in new["books"]}:
        out.append(f"- {name}: нет в этом прогоне")
    head = (
        f"Сравнение с {old.get('time')} ({old.get('revision')}):"
        f" лучше {totals[0]}, хуже {totals[1]}"
    )
    return head + ("\n" + "\n".join(out) if out else "\nбез изменений")
