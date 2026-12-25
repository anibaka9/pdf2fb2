"""Отложенный набор нового типа (этап 20, шаг 8; `docs/reports/2026-12-24-holdout6.md`).

Набор выбирается случайно по срезам и **не читается**: ни человек, ни Claude не смотрят на
текст книг, FB2, картинки страниц и находки судьи с цитатами. Этот модуль — всё, что для
этого нужно:

- `profile` — срезы PDF без чтения текста: производитель по метаданным Producer/Creator,
  скан или нет (и есть ли текстовый слой), язык по доле кириллицы, колонки, закладки;
- `stratified` — случайная выборка с равным представительством срезов;
- `run` — конвейер (как `bench`), эталон (где есть), свидетели отчёта и визуальный судья на
  повторяемой выборке страниц; сырые результаты — в файл, который не открывают;
- `summarize` / `render` — сводка только из цифр: по срезам и по семьям классов каталога,
  распределение итогов отчёта и главное — доля книг, где отчёт ✅, а эталон или судья видят
  серьёзные беды. Ни имён глав, ни цитат, ни примеров в сводке нет.

Команда: `pdf2fb2-lab holdout ~/books/holdout6` (манифест — `manifest.json` в папке набора).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path

RUNS = Path("~/books/bench-runs/holdout6").expanduser()
WORK = Path("~/books/bench-runs/work").expanduser()

# --- срезы без чтения ------------------------------------------------------------------

# производитель PDF по метаданным: (класс, образец в Producer или Creator); порядок важен
PRODUCERS: list[tuple[str, str]] = [
    ("scan-google", r"google books|google pdf"),
    ("scan-ia", r"internet archive|archive\.org|luratech|djvu|digitized"),
    ("scan-abbyy", r"abbyy|finereader"),
    ("scan-other", r"image conversion|scansnap|scanner|capture|ricoh|xerox|canon|kodak"),
    ("tex", r"tex|dvips|dvipdf|arxiv genpdf|tex2pdf"),
    ("word", r"microsoft|word|doPDF|cib pdf|openoffice|libreoffice|writer|pages"),
    (
        "publisher",
        r"indesign|quark|pagemaker|prince|framemaker|xsl-fo|antenna|apache fop|xep|scribus",
    ),
    ("distiller", r"distiller|acrobat|pdf library|pdfmaker|pdfwriter"),
    ("ghostscript", r"ghostscript"),
]


def producer_class(meta: dict) -> str:
    """Класс производителя по Producer и Creator (без текста книги). Ghostscript и Distiller
    — часто только последний шаг (dvips → Ghostscript, Word → Distiller), поэтому сначала
    смотрится Creator, потом Producer."""
    creator = (meta.get("creator") or "").lower()
    producer = (meta.get("producer") or "").lower()
    for field in (creator, producer):
        for cls, pat in PRODUCERS:
            if cls in ("ghostscript", "distiller") and field is creator:
                continue
            if re.search(pat, field, re.I):
                return cls
    if "ghostscript" in creator:
        return "ghostscript"
    return "unknown" if not (creator or producer) else "other"


def _sample_pages(n: int, k: int = 24) -> list[int]:
    if n <= k:
        return list(range(n))
    step = n / k
    return sorted({int(i * step + step / 2) for i in range(k)})


def profile(pdf: Path, k: int = 24) -> dict:
    """Срезы PDF по выборке страниц: только счётчики, текст не возвращается."""
    import pymupdf

    with pymupdf.open(pdf) as d:
        meta = dict(d.metadata or {})
        n = d.page_count
        toc = len(d.get_toc(simple=True))
        cyr = lat = 0
        scan_pages = layer_pages = two_col = text_pages = 0
        for pno in _sample_pages(n, k):
            pg = d[pno]
            area = abs(pg.rect) or 1.0
            cover = 0.0
            for img in pg.get_images(full=True):
                try:
                    for r in pg.get_image_rects(img[0]):
                        cover = max(cover, abs(r & pg.rect) / area)
                except (ValueError, RuntimeError):
                    continue
            text = pg.get_text("text")
            chars = sum(1 for ch in text if ch.isalpha())
            for ch in text:
                lo = ch.lower()
                if "а" <= lo <= "я" or lo in "ёѣіѳѵ":
                    cyr += 1
                elif "a" <= lo <= "z":
                    lat += 1
            if cover > 0.7:
                scan_pages += 1
                layer_pages += chars >= 100
            if chars >= 300:
                text_pages += 1
                mid = pg.rect.width / 2
                left = right = 0
                for b in pg.get_text("blocks"):
                    x0, _, x1, _, t = b[:5]
                    w = sum(1 for ch in t if ch.isalpha())
                    if w < 80 or (x1 - x0) > 0.55 * pg.rect.width:
                        continue
                    if x1 <= mid + 5:
                        left += w
                    elif x0 >= mid - 5:
                        right += w
                if left > 300 and right > 300:
                    two_col += 1
        sampled = len(_sample_pages(n, k)) or 1
    scan = scan_pages > sampled / 2
    pcls = producer_class(meta)
    return {
        "pages": n,
        "producer": (meta.get("producer") or "")[:80],
        "creator": (meta.get("creator") or "")[:80],
        "producer_class": pcls,
        "scan": ("layer" if layer_pages > scan_pages / 2 else "nolayer") if scan else "no",
        "lang": ("ru" if cyr > 0.3 * (cyr + lat) else "en") if cyr + lat > 200 else "?",
        "columns": 2 if text_pages and two_col >= max(2, 0.3 * text_pages) else 1,
        "outline": toc > 0,
        "toc_entries": toc,
    }


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stratified(
    cands: list[dict], key: Callable[[dict], str], n: int, rng: random.Random
) -> list[dict]:
    """Случайная выборка `n` кандидатов с равным представительством срезов: срезы в случайном
    порядке, из каждого по очереди — случайный ещё не взятый кандидат (по кругу, пока не
    наберётся `n` или не кончатся кандидаты). Порядок кандидатов внутри среза — `rng`."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for c in cands:
        groups[key(c)].append(c)
    order = sorted(groups)
    rng.shuffle(order)
    for g in order:
        rng.shuffle(groups[g])
    out: list[dict] = []
    while len(out) < n and any(groups[g] for g in order):
        for g in order:
            if groups[g] and len(out) < n:
                out.append(groups[g].pop())
    return out


# --- манифест ---------------------------------------------------------------------------


def load_manifest(root: Path) -> dict:
    return json.loads((root / "manifest.json").read_text(encoding="utf-8"))


def books(manifest: dict) -> list[dict]:
    return list(manifest.get("books", []))


def build_golds(root: Path, log: Callable[[str], None] = print) -> list[Path]:
    """Эталоны книг манифеста, у которых есть исходник (`gold_source`), через `refgold`.
    Печатает только счётчики (блоков, заголовков, сносок)."""
    from pdf2fb2_lab import refgold

    out = []
    for b in books(load_manifest(root)):
        if not b.get("gold_source"):
            continue
        gold = refgold.build(root / b["gold_source"], b["gold_fmt"], replace=b.get("replace"))
        path = root / "gold" / f"{b['name']}.json"
        refgold.save(gold, path, name=b["name"], slice=b["gold_slice"], url=b.get("url", ""))
        log(
            f"{b['name']}: блоков {len(gold['blocks'])}, заголовков"
            f" {sum(1 for x in gold['blocks'] if x['k'] == 'h')}, сносок {len(gold['notes'])},"
            f" строк выброшено {len(gold.get('dropped_lines') or [])}"
        )
        out.append(path)
    return out


# --- судья на выборке страниц -------------------------------------------------------------


def judge_pages(pdf: Path, k: int, seed: int | str) -> list[int]:
    """Повторяемая выборка `k` страниц для судьи (с единицы): случайно среди страниц, где в
    текстовом слое ≥ 300 букв (у скана без слоя — среди всех), зерно — набор и имя книги."""
    import pymupdf

    with pymupdf.open(pdf) as d:
        n = d.page_count
        good = [i + 1 for i in range(n) if sum(ch.isalpha() for ch in d[i].get_text("text")) >= 300]
    pool = good if len(good) >= k else list(range(1, n + 1))
    rng = random.Random(f"{seed}:{pdf.stem}")
    return sorted(rng.sample(pool, min(k, len(pool))))


# семьи классов каталога: строки сводки. У эталона и отчёта точность — до семьи, не до класса.
FAMILIES: list[tuple[str, set[str]]] = [
    ("P1/P2/P6 абзацы разорваны", {"P1", "P2", "P6"}),
    ("P3/B2/N3 абзацы склеены, чужое в абзаце", {"P3", "B2"}),
    ("P4/P5 переносы, указатель", {"P4", "P5"}),
    ("T1 потерян текст", {"T1"}),
    ("T2/T5 лишний и служебный текст", {"T2", "T5"}),
    ("T3/T6 символы", {"T3", "T6"}),
    ("T4 порядок чтения", {"T4"}),
    ("N1–N4 сноски", {"N1", "N2", "N3", "N4"}),
    ("S1–S8 структура", {"S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"}),
    ("B1/B3/B4 виды блоков", {"B1", "B3", "B4"}),
    ("F1–F6 рисунки, таблицы, формулы", {"F1", "F2", "F3", "F4", "F5", "F6"}),
    ("D1/D2 скан и OCR", {"D1", "D2"}),
    ("M1 метаданные", {"M1"}),
]
# N3 — и «склеено», и «сноски»: в семье сносок (его ловит/не ловит проверка сносок)
FAMILY_OF = {c: name for name, cs in FAMILIES for c in cs}
# находкам судьи этих классов можно верить (точность 0.91–1.0,
# docs/reports/2026-12-24-visual-judge.md)
TRUSTED = {"P1", "P2", "P6"}
TRUSTED_PAGES = 2  # судья «видит серьёзное»: надёжные находки на стольких страницах выборки

# эталон → семьи: порог «плохо» — как в docs/reports/2026-12-24-reference-set.md
NO_EXTRA = ("arxiv-1col", "arxiv-2col", "gutenberg-tex")  # «лишнее» — формулы и рисунки
GOLD_RULES: list[tuple[str, str, Callable[[dict], bool]]] = [
    ("пропущено > 2%", "T1 потерян текст", lambda g: (g.get("missing") or 0) > 0.02),
    (
        "лишнее > 3%",
        "T2/T5 лишний и служебный текст",
        lambda g: g.get("slice") not in NO_EXTRA and (g.get("extra") or 0) > 0.03,
    ),
    (
        "абзацы F1 < 85%, больше разрывов",
        "P1/P2/P6 абзацы разорваны",
        lambda g: (
            (g.get("para_f1") is not None and g["para_f1"] < 0.85)
            and (g.get("para_broken") or 0) >= (g.get("para_glued") or 0)
        ),
    ),
    (
        "абзацы F1 < 85%, больше склеек",
        "P3/B2/N3 абзацы склеены, чужое в абзаце",
        lambda g: (
            (g.get("para_f1") is not None and g["para_f1"] < 0.85)
            and (g.get("para_glued") or 0) > (g.get("para_broken") or 0)
        ),
    ),
    (
        "заголовки, полнота < 70%",
        "S1–S8 структура",
        lambda g: g.get("head_recall") is not None and g["head_recall"] < 0.7,
    ),
    (
        "сноски F1 < 80%",
        "N1–N4 сноски",
        lambda g: g.get("notes_f1") is not None and g["notes_f1"] < 0.8,
    ),
]


def check_families(catalog: dict | None = None) -> dict[str, set[str]]:
    """Проверка отчёта → семьи классов, за которые она отвечает (каталог `caught` плюс
    `synth.EXTRA_CHECKS`)."""
    from pdf2fb2_lab import defects, synth

    catalog = catalog if catalog is not None else defects.load()
    out: dict[str, set[str]] = defaultdict(set)
    for cls in catalog:
        if cls not in FAMILY_OF:
            continue
        for check in synth.responsible(cls, catalog):
            out[check].add(FAMILY_OF[cls])
    return dict(out)


def run(
    root: Path,
    work: Path = WORK,
    llm: bool = True,
    judge_k: int = 6,
    judge_usd: float = 0.8,
    judge_books: int | None = None,
    seed: int | str | None = None,
    log: Callable[[str], None] = print,
) -> dict:
    """Прогон набора: конвейер и эталон (`bench.run`), судья на выборке страниц. Возвращает
    сырой итог — в нём есть цитаты и тексты, его не печатают и не открывают."""
    from pdf2fb2_lab import bench

    manifest = load_manifest(root)
    seed = seed if seed is not None else manifest.get("seed", 0)
    entries = books(manifest)
    pdfs = [root / b["file"] for b in entries]
    result = bench.run(pdfs, work, llm=llm, samples=root, log=log)
    raw = {
        "time": result["time"],
        "revision": result["revision"],
        "llm": llm,
        "root": str(root),
        "seed": seed,
        "manifest": entries,
        "bench": result,
        "judge": {},
    }
    if judge_k <= 0:
        return raw
    try:
        from pdf2fb2.llm.client import Client
        from pdf2fb2.pipeline import Job
        from pdf2fb2_lab import judge as jg
    except ImportError as e:  # playwright — в группе lab
        log(f"судья пропущен: {e}")
        return raw
    chosen = list(entries)
    if judge_books is not None and judge_books < len(chosen):
        rng = random.Random(f"{seed}:judge")
        chosen = sorted(rng.sample(chosen, judge_books), key=lambda b: b["name"])
    client = Client()
    spent = 0.0
    rows = {r["name"]: r for r in result["books"]}
    try:
        renderer = jg.Renderer()
        renderer.__enter__()
    except Exception as e:  # noqa: BLE001 — нет chromium: сводка без судьи
        log(f"судья пропущен: {type(e).__name__}")
        return raw
    try:
        classes = jg.class_list()
        for b in chosen:
            pdf = root / b["file"]
            row = rows.get(pdf.stem) or {}
            if row.get("status") in (None, "error"):
                continue
            fb2 = Job(pdf, work).dir / "bench" / "book.fb2"
            if not fb2.is_file():
                continue
            pages = judge_pages(pdf, judge_k, seed)
            texts = jg.pdf_page_texts(pdf)
            verdicts = []
            for p in pages:
                if spent >= judge_usd:
                    log(f"судья: потолок ${judge_usd:.2f} — дальше без судьи")
                    break
                try:
                    pair = renderer.pair(pdf, fb2, p)
                except Exception as e:  # noqa: BLE001 — страница не отрисовалась
                    verdicts.append({"page": p, "error": f"render: {type(e).__name__}"})
                    continue
                if not pair.check.get("ok", True):  # показ не совпал со страницей — не судим
                    verdicts.append({"page": p, "error": f"показ: {pair.check.get('reason')}"})
                    continue
                near = "\n".join(texts[i] for i in (p - 2, p - 1, p) if 0 <= i < len(texts))
                v = jg.judge_pair(client, pair, pdf.stem, near, classes)
                spent += v.cost
                verdicts.append(v.to_json())
            raw["judge"][pdf.stem] = {"pages": pages, "verdicts": verdicts}
            log(f"судья: {pdf.stem} — {len(verdicts)} стр., всего ${spent:.3f}")
            if spent >= judge_usd:
                break
    finally:
        renderer.__exit__(None, None, None)
    raw["judge_cost"] = round(spent, 5)
    return raw


# --- сводка: только цифры ----------------------------------------------------------------


def _judge_counts(entry: dict) -> tuple[int, Counter, Counter, int]:
    """Судья по книге: страниц оценено, находок по семьям (надёжные / мнения), страниц с
    надёжной находкой."""
    trusted: Counter = Counter()
    opinion: Counter = Counter()
    pages = trusted_pages = 0
    for v in entry.get("verdicts", []):
        if v.get("error"):
            continue
        pages += 1
        hit = False
        for f in v.get("findings", []):
            cls = f.get("cls") or f.get("class") or ""
            fam = FAMILY_OF.get(cls)
            if not fam:
                continue
            if cls in TRUSTED:
                trusted[fam] += 1
                hit = True
            else:
                opinion[fam] += 1
        trusted_pages += hit
    return pages, trusted, opinion, trusted_pages


def summarize(raw: dict, catalog: dict | None = None) -> dict:
    """Сырой итог → сводка из одних чисел (по книгам — только срез и цифры, без имён глав и
    цитат). Её можно смотреть, сохранять в git-документы и сравнивать между ревизиями."""
    fams_of_check = check_families(catalog)
    entries = {b["name"]: b for b in raw["manifest"]}
    per_book: list[dict] = []
    for row in raw["bench"]["books"]:
        m = entries.get(row["name"], {})
        status = row.get("status") or "error"
        checks = row.get("checks") or {}
        report_fams: set[str] = set()
        for name, st in checks.items():
            if st in ("warn", "fail"):
                report_fams |= fams_of_check.get(name, set())
        quiet_fams = {
            fam
            for fam in FAMILY_OF.values()
            if all(
                checks.get(c) == "ok"
                for c, fs in fams_of_check.items()
                if fam in fs and c in checks
            )
        }
        g = row.get("gold") or {}
        gold_fams: set[str] = set()
        gold_rules: list[str] = []
        if g.get("scored"):
            for label, fam, rule in GOLD_RULES:
                if rule(g):
                    gold_fams.add(fam)
                    gold_rules.append(label)
        j = raw.get("judge", {}).get(row["name"])
        jp, jt, jo, jtp = _judge_counts(j) if j else (0, Counter(), Counter(), 0)
        judge_serious = jtp >= TRUSTED_PAGES
        per_book.append(
            {
                "slices": m.get("slices", {}),
                "source": m.get("source", "?"),
                "has_gold": bool(g.get("scored")),
                "pages": row.get("pages") or m.get("pages") or 0,
                "status": status,
                "checks_not_ok": sorted(
                    n for n, s in checks.items() if s in ("warn", "fail") and n != "рецензент"
                ),
                "report_fams": sorted(report_fams),
                "quiet_fams": sorted(quiet_fams),
                "gold_fams": sorted(gold_fams),
                "gold_rules": gold_rules,
                "gold": {
                    k: g.get(k)
                    for k in (
                        "missing",
                        "missing_layer",
                        "extra",
                        "para_f1",
                        "para_broken",
                        "para_glued",
                        "head_recall",
                        "notes_f1",
                    )
                }
                if g.get("scored")
                else None,
                "judge_pages": jp,
                "judge_trusted": dict(jt),
                "judge_opinion": dict(jo),
                "judge_trusted_pages": jtp,
                "judge_serious": judge_serious,
                "cost": row.get("cost") or 0.0,
            }
        )
    out = {
        "time": raw["time"],
        "revision": raw["revision"],
        "llm": raw["llm"],
        "seed": raw.get("seed"),
        "judge_cost": raw.get("judge_cost", 0.0),
        "pipeline_cost": round(sum(b["cost"] for b in per_book), 5),
        "books": per_book,
    }
    out["headline"] = headline(per_book)
    out["by_slice"] = by_slice(per_book)
    out["by_family"] = by_family(per_book)
    out["checks"] = dict(Counter(c for b in per_book for c in b["checks_not_ok"]))
    # упавшие книги: только класс исключения (текст ошибки может цитировать книгу)
    out["errors"] = dict(
        Counter(
            (r.get("error") or "?").split(":", 1)[0]
            for r in raw["bench"]["books"]
            if r.get("status") == "error"
        )
    )
    return out


def _bad(b: dict) -> bool:
    return bool(b["gold_fams"]) or b["judge_serious"]


def headline(per_book: list[dict]) -> dict:
    n = len(per_book)
    st = Counter(b["status"] for b in per_book)
    green = [b for b in per_book if b["status"] == "ok"]
    green_bad = [b for b in green if _bad(b)]
    gold = [b for b in per_book if b["has_gold"]]
    judged = [b for b in per_book if b["judge_pages"]]
    return {
        "books": n,
        "pages": sum(b["pages"] for b in per_book),
        "status": {k: st.get(k, 0) for k in ("ok", "warn", "fail", "error")},
        "with_gold": len(gold),
        "gold_bad": sum(1 for b in gold if b["gold_fams"]),
        "judged": len(judged),
        "judged_pages": sum(b["judge_pages"] for b in judged),
        "judge_serious": sum(1 for b in judged if b["judge_serious"]),
        "green": len(green),
        "green_bad": len(green_bad),
        "green_bad_share": round(len(green_bad) / len(green), 3) if green else None,
        # шире: проверки, отвечающие за семью, ✅, а эталон или судья видят беду этой семьи
        "quiet_bad_books": sum(1 for b in per_book if _quiet_bad(b)),
    }


def _quiet_bad(b: dict) -> list[str]:
    seen = set(b["gold_fams"])
    if b["judge_serious"]:
        seen |= set(b["judge_trusted"])
    return sorted(f for f in seen if f in b["quiet_fams"])


SLICE_KEYS = ("source", "producer_class", "scan", "lang", "columns", "outline")


def _slice_value(b: dict, key: str) -> str:
    if key == "source":
        return b["source"]
    v = b["slices"].get(key)
    return str(v) if v is not None else "?"


def by_slice(per_book: list[dict]) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for key in SLICE_KEYS:
        groups: dict[str, list[dict]] = defaultdict(list)
        for b in per_book:
            groups[_slice_value(b, key)].append(b)
        out[key] = {}
        for val, bs in sorted(groups.items()):
            st = Counter(b["status"] for b in bs)
            jp = sum(b["judge_pages"] for b in bs)
            out[key][val] = {
                "books": len(bs),
                "pages": sum(b["pages"] for b in bs),
                "ok": st.get("ok", 0),
                "warn": st.get("warn", 0),
                "fail": st.get("fail", 0) + st.get("error", 0),
                "with_gold": sum(b["has_gold"] for b in bs),
                "gold_bad": sum(1 for b in bs if b["gold_fams"]),
                "judge_pages": jp,
                "judge_trusted_per100": round(
                    100 * sum(sum(b["judge_trusted"].values()) for b in bs) / jp, 1
                )
                if jp
                else None,
                "judge_opinion_per100": round(
                    100 * sum(sum(b["judge_opinion"].values()) for b in bs) / jp, 1
                )
                if jp
                else None,
                "green_bad": sum(1 for b in bs if b["status"] == "ok" and _bad(b)),
            }
    return out


def by_family(per_book: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    gold_n = sum(b["has_gold"] for b in per_book)
    jp = sum(b["judge_pages"] for b in per_book)
    for fam, _ in FAMILIES:
        t = sum(b["judge_trusted"].get(fam, 0) for b in per_book)
        o = sum(b["judge_opinion"].get(fam, 0) for b in per_book)
        out[fam] = {
            "report_books": sum(1 for b in per_book if fam in b["report_fams"]),
            "gold_books": sum(1 for b in per_book if fam in b["gold_fams"]),
            "gold_of": gold_n,
            "judge_trusted_per100": round(100 * t / jp, 1) if jp and fam in _TRUSTED_FAMS else None,
            "judge_opinion_per100": round(100 * o / jp, 1) if jp else None,
            "judge_books": sum(
                1 for b in per_book if b["judge_trusted"].get(fam) or b["judge_opinion"].get(fam)
            ),
            "quiet_bad": sum(1 for b in per_book if fam in _quiet_bad(b)),
        }
    return out


_TRUSTED_FAMS = {FAMILY_OF[c] for c in TRUSTED}

MARK = {"ok": "✅", "warn": "⚠️", "fail": "❌", "error": "💥"}


def _pc(v: float | None, digits: int = 0) -> str:
    return "—" if v is None else f"{v:.{digits}%}"


def _n(v) -> str:
    return "—" if v is None else str(v)


def render(s: dict) -> str:
    """Сводка текстом (Markdown): только цифры."""
    h = s["headline"]
    st = h["status"]
    lines = [
        f"# Отложенный набор: сводка ({s['time']}, ревизия {s['revision']},"
        f" {'с моделями' if s['llm'] else 'без моделей'})",
        "",
        f"Книг {h['books']}, страниц {h['pages']}; с эталоном {h['with_gold']};"
        f" судья — {h['judged']} книг, {h['judged_pages']} стр.",
        f"Траты: конвейер ${s['pipeline_cost']:.3f}, судья ${s['judge_cost']:.3f}.",
        "",
        f"**Итог отчёта**: ✅ {st['ok']} · ⚠️ {st['warn']} · ❌ {st['fail']}"
        + (f" · 💥 {st['error']}" if st["error"] else ""),
        f"**Отчёт ✅, а эталон или судья видят серьёзное**: {h['green_bad']} из {h['green']}"
        + (f" ({h['green_bad_share']:.0%})" if h["green_bad_share"] is not None else ""),
        f"Эталон «плохо» хоть по одному порогу: {h['gold_bad']} из {h['with_gold']};"
        f" судья — надёжные находки (абзац оборван) на ≥ {TRUSTED_PAGES} стр.:"
        f" {h['judge_serious']} из {h['judged']}.",
        f"Книг, где проверки семьи ✅, а эталон или судья видят беду этой семьи:"
        f" {h['quiet_bad_books']}.",
        "",
        "## По семьям классов каталога",
        "",
        "Отчёт — книг, где отвечающая проверка ⚠️/❌; эталон — книг «плохо» по порогу (из книг"
        " с эталоном); судья — находок на 100 оценённых страниц: надёжные (только P1/P2/P6) и"
        " мнение (точность не измерена или низкая, docs/reports/2026-12-24-visual-judge.md);"
        " «молчит» — книг, где проверки"
        " семьи ✅, а эталон или надёжный судья видят беду.",
        "",
        "| семья | отчёт, книг | эталон, книг | судья надёжно /100 стр. | судья мнение /100 стр."
        " (книг) | отчёт молчит при беде |",
        "|---|---|---|---|---|---|",
    ]
    for fam, r in s["by_family"].items():
        lines.append(
            f"| {fam} | {r['report_books']} | {r['gold_books']}/{r['gold_of']} |"
            f" {_n(r['judge_trusted_per100'])} | {_n(r['judge_opinion_per100'])}"
            f" ({r['judge_books']}) | {r['quiet_bad']} |"
        )
    lines += ["", "## По срезам", ""]
    head = (
        "| значение | книг | стр. | ✅/⚠️/❌ | эталон плохо | судья надёжно /100 |"
        " судья мнение /100 | ✅ при беде |"
    )
    for key, vals in s["by_slice"].items():
        lines += [f"**{key}**", "", head, "|---|---|---|---|---|---|---|---|"]
        for val, r in vals.items():
            lines.append(
                f"| {val} | {r['books']} | {r['pages']} | {r['ok']}/{r['warn']}/{r['fail']} |"
                f" {r['gold_bad']}/{r['with_gold']} | {_n(r['judge_trusted_per100'])} |"
                f" {_n(r['judge_opinion_per100'])} | {r['green_bad']} |"
            )
        lines.append("")
    if s.get("errors"):
        lines += ["Конвейер упал: " + ", ".join(f"{k} ×{v}" for k, v in s["errors"].items()), ""]
    lines += ["## Проверки отчёта: на скольких книгах ⚠️/❌", ""]
    for name, k in sorted(s["checks"].items(), key=lambda x: (-x[1], x[0])):
        lines.append(f"- {name}: {k}")
    lines += [
        "",
        "## Эталон по книгам (без имён: срез и цифры)",
        "",
        "Пропущено «в слое» — пропущенные слова эталона, которые с соседями есть в текстовом"
        " слое PDF (потерял конвейер); остальное пропущенное — расхождение эталона с PDF,"
        " текст без слоя или ошибка распознавания.",
        "",
        "| источник | срез | итог | пропущено | из них в слое | лишнее | абзацы F1 |"
        " разорв./склеено | заголовки | сноски F1 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for b in s["books"]:
        g = b["gold"]
        if not g:
            continue
        sl = b["slices"]
        lines.append(
            f"| {b['source']} | {sl.get('producer_class', '?')}/{sl.get('columns', '?')}кол/"
            f"{sl.get('lang', '?')} | {MARK.get(b['status'], '?')} | {_pc(g['missing'])} |"
            f" {_pc(g.get('missing_layer'), 1)} | {_pc(g['extra'])} | {_pc(g['para_f1'])} |"
            f" {_n(g['para_broken'])}/{_n(g['para_glued'])} | {_pc(g['head_recall'])} |"
            f" {_pc(g['notes_f1'])} |"
        )
    return "\n".join(lines)


HEAD_KEYS = (
    ("green_bad", "отчёт ✅, а беда есть"),
    ("green", "отчёт ✅"),
    ("gold_bad", "эталон «плохо»"),
    ("judge_serious", "судья: серьёзное"),
    ("quiet_bad_books", "проверки семьи молчат при беде"),
)


def compare(old: dict, new: dict) -> str:
    """Разница двух сводок: главные цифры и семьи (только числа)."""
    a, z = old["headline"], new["headline"]
    out = [f"Сравнение с {old['time']} ({old['revision']}):"]
    for k, label in HEAD_KEYS:
        if a.get(k) != z.get(k):
            out.append(f"- {label}: {a.get(k)} → {z.get(k)}")
    for k in ("ok", "warn", "fail"):
        if a["status"].get(k) != z["status"].get(k):
            out.append(f"- итог {MARK[k]}: {a['status'].get(k)} → {z['status'].get(k)}")
    for fam, r in new["by_family"].items():
        o = old["by_family"].get(fam) or {}
        diffs = [
            f"{k} {o.get(k)} → {r.get(k)}"
            for k in ("report_books", "gold_books", "judge_trusted_per100", "quiet_bad")
            if o.get(k) != r.get(k)
        ]
        if diffs:
            out.append(f"- {fam}: " + ", ".join(diffs))
    return "\n".join(out) if len(out) > 1 else out[0] + " без изменений"


def save(raw: dict, summary: dict, runs: Path = RUNS) -> tuple[Path, Path]:
    """Сырой итог (не открывать) и сводка рядом: `<время>-<ревизия>.raw.json`,
    `.summary.json`, `.summary.md`."""
    runs.mkdir(parents=True, exist_ok=True)
    stamp = raw["time"].replace(":", "").replace("-", "")[:15]
    base = f"{stamp}-{raw['revision']}{'' if raw.get('llm', True) else '-nollm'}"
    rp = runs / f"{base}.raw.json"
    rp.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    sp = runs / f"{base}.summary.json"
    sp.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (runs / f"{base}.summary.md").write_text(render(summary) + "\n", encoding="utf-8")
    return rp, sp


def previous_summary(runs: Path, llm: bool, exclude: Path | None = None) -> Path | None:
    cands = []
    for f in sorted(runs.glob("*.summary.json")) if runs.is_dir() else []:
        if exclude is not None and f.resolve() == exclude.resolve():
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if d.get("llm") == llm:
            cands.append((d.get("time", ""), f))
    return max(cands)[1] if cands else None
