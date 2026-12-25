"""Замер визуального судьи без человека (`docs/reports/2026-12-24-visual-judge.md`; этап 20, шаг 6).

Судье не верим, пока не измерили. Три источника правды, ни один не от самого судьи:

- **Мутации** (`mutate --save`): дефект класса внесён кодом в известное место книги рабочего
  набора. Пара «мутант — та же страница исходной книги» (парный контроль): полнота класса —
  доля страниц мутантов, где судья назвал внесённый класс (строго — тот же id, мягко — класс
  из той же семьи, например P1/P2/P6); «новое» — назвал на мутанте, но не на исходной.
- **Справочный набор** (`refeval`): правда о странице — из выравнивания книги с эталоном,
  построенным по исходнику. На страницу: лишние границы абзацев (`broken`), пропущенные
  (`glued`), пропущенный текст (`missing`), лишний текст (`extra`; у arXiv и TeX-книг не
  считается — формулы и надписи рисунков, которых в эталоне нет). Полнота по группе и
  точность по классу судьи — там, где класс сводится к группам; классы, которых эталон не
  видит (заголовки, таблицы), — «не проверено». Плюс места из утверждений справочного набора.
- **Повторяемость**: та же пара тем же порядком картинок ещё раз (запрос с меткой — мимо
  кэша): совпадение множеств классов.

Модели вызываются только через `judge.judge_pair` (журнал расходов, кэш, бюджет).
"""

from __future__ import annotations

import json
import random
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pdf2fb2.lab import judge as jg

ROOT = Path("~/books/judge").expanduser()
SAMPLES = Path("~/books/samples").expanduser()
REFERENCE = Path("~/books/reference").expanduser()

# семьи классов: мягкое совпадение для полноты по мутациям (беда та же, имя соседнее)
FAMILY = {
    "P1": {"P1", "P2", "P6"},
    "P2": {"P1", "P2", "P6"},
    "P6": {"P1", "P2", "P6"},
    "P3": {"P3", "T4", "N3", "B3"},
    "P4": {"P4"},
    "T1": {"T1"},
    "T2": {"T2", "T5"},
    "T3": {"T3", "T6"},
    "T4": {"T4", "P3"},
    "T5": {"T5", "T2"},
    "S1": {"S1", "S5", "S6"},
    "S2": {"S2"},
    "S5": {"S5", "S1"},
    "N1": {"N1", "N3", "P3"},
    "F1": {"F1", "F5"},
    "F2": {"F2", "F3"},
    "B1": {"B1", "B3"},
}

# класс судьи → группы правды эталона, которые его подтверждают
GROUPS = ("broken", "glued", "missing", "extra")
CLASS_GROUPS: dict[str, set[str]] = {
    "P1": {"broken"},
    "P2": {"broken"},
    "P6": {"broken"},
    "P3": {"glued", "extra"},
    "B2": {"glued"},
    "N3": {"glued", "extra"},
    "N1": {"extra", "broken"},
    "T1": {"missing"},
    "T2": {"extra"},
    "T5": {"extra"},
    "T3": {"missing", "extra"},
    "T4": {"missing", "extra"},
    "P4": {"missing", "extra"},
    "F1": {"extra"},
    "F5": {"extra"},
}
DISPLAY_ERROR = "ошибка показа"  # пара, место книги которой не прошло `placemap.check_place`
NO_EXTRA = ("arxiv-1col", "arxiv-2col", "gutenberg-tex")  # «лишнее» эталона — формулы
MIN_RUN = 4  # слов в куске пропущенного или лишнего текста, чтобы считать бедой страницы
MIN_PAGE_WORDS = 40
MIN_MATCHED = 0.6  # доля слов страницы, совпавших с эталоном: иначе страница вне эталона


@dataclass
class Sample:
    kind: str  # mut, base, ref
    book: str
    pdf: str
    fb2: str
    page: int
    truth: list[str] = field(default_factory=list)  # классы (mut, assert) или группы (ref)
    known: list[str] = field(default_factory=list)  # группы, о которых эталон знает
    mutation: str = ""
    where: str = ""
    slice: str = ""

    @property
    def key(self) -> str:
        return f"{self.kind}:{Path(self.fb2).name}:{self.page}"


# --- выборки -----------------------------------------------------------------------------


def mutation_samples(mut_dir: Path = ROOT / "mut", seed: int = 20261224) -> list[Sample]:
    """Страница на мутанта (место дефекта, случайно из мест) и та же страница исходной книги
    (`<книга>.base.fb2` рядом)."""
    out: list[Sample] = []
    bases: set[tuple[str, int]] = set()
    for meta in sorted(mut_dir.glob("*.json")):
        m = json.loads(meta.read_text(encoding="utf-8"))
        sites = [s for s in m["sites"] if s["page"] > 0]
        base = mut_dir / f"{m['book']}.base.fb2"
        pdf = _sample_pdf(m["book"])
        if not sites or pdf is None or not base.exists():
            continue
        rnd = random.Random(f"{seed}:{meta.stem}")
        s = rnd.choice(sites)
        out.append(
            Sample(
                "mut",
                m["book"],
                str(pdf),
                str(meta.with_suffix(".fb2")),
                s["page"],
                [m["class"]],
                mutation=m["mutation"],
                where=s["where"],
            )
        )
        if (m["book"], s["page"]) not in bases:
            bases.add((m["book"], s["page"]))
            out.append(Sample("base", m["book"], str(pdf), str(base), s["page"]))
    return out


def _sample_pdf(stem: str) -> Path | None:
    found = list(SAMPLES.rglob(f"{stem}.pdf"))
    return found[0] if found else None


def page_truth(fb2: Path, gold: dict) -> dict[int, dict]:
    """Правда эталона по страницам книги: число лишних и пропущенных границ абзацев, самые
    длинные куски пропущенного и лишнего текста, сколько слов страницы совпало с эталоном."""
    from pdf2fb2.lab import refeval as rf

    g, _, _ = rf.gold_side(gold)
    b, _ = rf.book_side(fb2, drop_biblio=not rf.has_biblio(gold))
    pairs = rf.align(g.tokens, b.tokens)
    pm = rf.para_metrics(g, b, pairs)
    tm = rf.text_metrics(g, b, pairs)
    pages: dict[int, dict] = defaultdict(
        lambda: {"words": 0, "matched": 0, "broken": 0, "glued": 0, "missing": 0, "extra": 0}
    )
    bm = {j for _, j in pairs}
    for j, p in enumerate(b.page):
        pages[p]["words"] += 1
        pages[p]["matched"] += j in bm
    for j in pm["_false"]:
        pages[b.page[j]]["broken"] += 1
    g2b = {i: j for i, j in pairs}
    gi = sorted(g2b)

    def book_page(i: int) -> int:  # слово эталона → страница книги по ближайшему совпадению
        from bisect import bisect_right

        k = bisect_right(gi, i) - 1
        j = g2b[gi[k]] if k >= 0 else 0
        return b.page[j] if b.page else 0

    for i in pm["_missed"]:
        pages[book_page(i)]["glued"] += 1
    gm = set(g2b)
    i = 0
    while i < len(g.tokens):
        if i in gm or g.opt[i]:
            i += 1
            continue
        k = i
        while k < len(g.tokens) and k not in gm and not g.opt[k]:
            k += 1
        p = book_page(i)
        pages[p]["missing"] = max(pages[p]["missing"], k - i)
        i = k
    service = {
        x for x, y in tm["_runs"] if y - x <= 12 and tm["_keys"][" ".join(b.tokens[x:y][:8])] >= 3
    }
    for x, y in tm["_runs"]:
        if x in service:
            continue  # колонтитул по эталону — служебное, его смотрит отдельная метрика
        p = b.page[x]
        pages[p]["extra"] = max(pages[p]["extra"], y - x)
    return dict(pages)


def truth_groups(t: dict, slice_: str) -> tuple[list[str], list[str]]:
    """Группы беды страницы и группы, о которых эталон вообще знает."""
    known = [g for g in GROUPS if not (g == "extra" and slice_ in NO_EXTRA)]
    bad = []
    for g in known:
        v = t[g]
        if (g in ("missing", "extra") and v >= MIN_RUN) or (g in ("broken", "glued") and v >= 1):
            bad.append(g)
    return bad, known


ASSERTED = {  # места из утверждений справочного набора (docs/reports/2026-12-24-reference-set.md)
    ("gut-25623-barbarians", 2): ["B2"],
    ("gut-36227-der-fremde", 5): ["P6"],
    ("gut-39273-european-morals-1", 45): ["N1", "N3"],
    ("gut-7825-archimedes-method", 17): ["S8"],
    ("ws-nizovoy-yazychniki-1922-p21-60", 28): ["P4"],
}


def reference_samples(
    fb2_dir: Path = ROOT / "ref",
    per_book_bad: int = 2,
    per_book_clean: int = 2,
    seed: int = 20261224,
) -> list[Sample]:
    """Страницы справочного набора: на книгу до `per_book_bad` страниц с бедой по эталону и
    до `per_book_clean` чистых, случайно; плюс места утверждений."""
    import tomllib

    manifest = tomllib.loads((REFERENCE / "manifest.toml").read_text(encoding="utf-8"))
    slices = {b["name"]: b.get("slice", "") for b in manifest["book"]}
    out: list[Sample] = []
    for gold_path in sorted((REFERENCE / "gold").glob("*.json")):
        name = gold_path.stem
        fb2 = fb2_dir / f"{name}.fb2"
        pdf = REFERENCE / "pdf" / f"{name}.pdf"
        if not fb2.exists() or not pdf.exists():
            continue
        gold = json.loads(gold_path.read_text(encoding="utf-8"))
        sl = slices.get(name, gold.get("slice", ""))
        truth = page_truth(fb2, gold)
        bad, clean = [], []
        for p, t in sorted(truth.items()):
            if p <= 0 or t["words"] < MIN_PAGE_WORDS or t["matched"] < MIN_MATCHED * t["words"]:
                continue
            groups, known = truth_groups(t, sl)
            (bad if groups else clean).append((p, groups, known))
        rnd = random.Random(f"{seed}:{name}")
        picked = rnd.sample(bad, min(per_book_bad, len(bad))) + rnd.sample(
            clean, min(per_book_clean, len(clean))
        )
        for p, groups, known in sorted(picked):
            out.append(Sample("ref", name, str(pdf), str(fb2), p, groups, known, slice=sl))
        for (bk, p), cls in ASSERTED.items():
            if bk == name:
                t = truth.get(p)
                groups, known = truth_groups(t, sl) if t else ([], [])
                out.append(
                    Sample("assert", name, str(pdf), str(fb2), p, cls + groups, known, slice=sl)
                )
    return out


# --- прогон --------------------------------------------------------------------------------


def run(
    samples: list[Sample],
    out: Path,
    tag: str = "",
    threads: int = 4,
    log=print,
    **overrides,
) -> list[dict]:
    """Судья по выборке: пары рисуются по очереди, вызовы модели — в `threads` потоков.
    Итог — JSON: выборка и вердикты; уже посчитанное в `out` не пересчитывается."""
    from pdf2fb2.llm.client import Client

    client = Client()
    done: dict[str, dict] = {}
    if out.exists():
        for r in json.loads(out.read_text(encoding="utf-8")):
            if not r["verdict"].get("error"):
                done[r["sample"]["key"]] = r
    todo = [s for s in samples if s.key not in done]
    classes = jg.class_list()
    texts: dict[str, list[str]] = {}
    pairs = []
    with jg.Renderer() as r:
        for s in todo:
            if s.pdf not in texts:
                texts[s.pdf] = jg.pdf_page_texts(Path(s.pdf))
            pairs.append((s, r.pair(Path(s.pdf), Path(s.fb2), s.page)))

    shown = []
    for s, pair in pairs:
        if pair.check.get("ok", True):
            shown.append((s, pair))
            continue
        # ошибка показа: место книги не совпало со страницей — судью не зовём, пара в замер
        # не идёт (`score` считает её отдельно)
        v = jg.Verdict(s.book, s.page, "", error=f"{DISPLAY_ERROR}: {pair.check.get('reason')}")
        done[s.key] = {
            "sample": {**asdict(s), "key": s.key},
            "verdict": v.to_json(),
            "display": pair.check,
        }
        log(f"ошибка показа: {s.key} — {pair.check.get('reason')}")
    pairs = shown

    def one(item):
        s, pair = item
        t = texts[s.pdf]
        near = "\n".join(t[i] for i in (s.page - 2, s.page - 1, s.page) if 0 <= i < len(t))
        order = jg.order_for(s.book, s.page)
        v = jg.judge_pair(client, pair, s.book, near, classes, order=order, tag=tag, **overrides)
        return s, v

    t0 = time.monotonic()
    with ThreadPoolExecutor(threads) as ex:
        for k, (s, v) in enumerate(ex.map(one, pairs), 1):
            done[s.key] = {
                "sample": {**asdict(s), "key": s.key},
                "verdict": v.to_json(),
                "display": pair.check,
            }
            mark = v.error or (",".join(sorted(v.classes)) or "—")
            log(f"[{k}/{len(pairs)}] {s.key} truth={s.truth} → {mark} ${v.cost:.4f}")
    rows = [done[s.key] for s in samples if s.key in done]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"{len(pairs)} вызовов за {time.monotonic() - t0:.0f} с")
    return rows


# --- метрики --------------------------------------------------------------------------------


def _classes(r: dict) -> set[str]:
    # то же правило, что в `judge.verify` (для вердиктов, записанных до него)
    return {
        f["cls"]
        for f in r["verdict"]["findings"]
        if not (f["cls"] in jg.IN_BOOK and f.get("found_in") == "pdf")
    }


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def score(rows: list[dict]) -> dict:
    """Полнота и точность судья по выборке: мутации (с парным контролем), справочный набор,
    цена."""
    display = [r for r in rows if r["verdict"].get("error", "").startswith(DISPLAY_ERROR)]
    rows = [r for r in rows if not r["verdict"].get("error")]
    base = {
        (r["sample"]["book"], r["sample"]["page"]): _classes(r)
        for r in rows
        if r["sample"]["kind"] == "base"
    }
    out: dict = {"calls": len(rows), "display_errors": len(display)}
    # мутации
    mut: dict[str, Counter] = defaultdict(Counter)
    orders: dict[str, Counter] = defaultdict(Counter)  # перекос порядка картинок
    for r in rows:
        s = r["sample"]
        if s["kind"] != "mut":
            continue
        cls = s["truth"][0]
        got = _classes(r)
        b = base.get((s["book"], s["page"]), set())
        c = mut[cls]
        c["n"] += 1
        c["strict"] += cls in got
        c["family"] += bool(got & FAMILY.get(cls, {cls}))
        c["new"] += bool((got - b) & FAMILY.get(cls, {cls}))
        c["base_had"] += bool(b & FAMILY.get(cls, {cls}))
        order = r["verdict"].get("order", "")
        orders[order]["n"] += 1
        orders[order]["hit"] += bool(got & FAMILY.get(cls, {cls}))
    out["mutations"] = {
        k: {
            "n": c["n"],
            "recall": _ratio(c["strict"], c["n"]),
            "recall_family": _ratio(c["family"], c["n"]),
            "new": _ratio(c["new"], c["n"]),
            "base_had": c["base_had"],
        }
        for k, c in sorted(mut.items())
    }
    out["mutations_by_order"] = {
        k: {"n": c["n"], "recall_family": _ratio(c["hit"], c["n"])} for k, c in orders.items()
    }
    claims = Counter(x for r in rows if r["sample"]["kind"] == "base" for x in _classes(r))
    out["base_claims"] = dict(claims.most_common())
    out["base_pages"] = sum(r["sample"]["kind"] == "base" for r in rows)
    out["base_clean"] = sum(r["sample"]["kind"] == "base" and not _classes(r) for r in rows)
    # справочный набор: полнота по группам, точность по классам
    rec: dict[str, Counter] = defaultdict(Counter)
    prec: dict[str, Counter] = defaultdict(Counter)
    clean = Counter()
    for r in rows:
        s = r["sample"]
        if s["kind"] not in ("ref", "assert"):
            continue
        got = _classes(r)
        truth = set(s["truth"])
        known = set(s["known"])
        for g in known:
            if g in truth:
                rec[g]["n"] += 1
                rec[g]["hit"] += any(g in CLASS_GROUPS.get(x, ()) for x in got)
        for x in got:
            groups = CLASS_GROUPS.get(x)
            if not groups or not groups & known:
                prec[x]["unverified"] += 1
                continue
            prec[x]["n"] += 1
            prec[x]["ok"] += bool(groups & truth)
        if s["kind"] == "ref" and not truth & set(GROUPS):
            clean["n"] += 1
            clean["silent"] += not got
            clean["silent_verifiable"] += not any(CLASS_GROUPS.get(x, set()) & known for x in got)
    for (bk, p), cls in ASSERTED.items():
        for r in rows:
            s = r["sample"]
            if s["kind"] == "assert" and s["book"] == bk and s["page"] == p:
                got = _classes(r)
                for c in cls:
                    rec["assert:" + c]["n"] += 1
                    rec["assert:" + c]["hit"] += c in got
                    rec["assert~" + c]["n"] += 1
                    rec["assert~" + c]["hit"] += bool(got & FAMILY.get(c, {c}))
    out["reference_recall"] = {
        g: {"n": c["n"], "recall": _ratio(c["hit"], c["n"])} for g, c in sorted(rec.items())
    }
    out["reference_precision"] = {
        x: {"n": c["n"], "precision": _ratio(c["ok"], c["n"]), "unverified": c["unverified"]}
        for x, c in sorted(prec.items())
    }
    out["reference_clean"] = {
        "pages": clean["n"],
        "silent": _ratio(clean["silent"], clean["n"]),
        "silent_verifiable": _ratio(clean["silent_verifiable"], clean["n"]),
    }
    cost = [r["verdict"]["cost"] for r in rows if not r["verdict"].get("cached")]
    out["cost_per_page"] = round(sum(cost) / len(cost), 5) if cost else None
    out["dropped"] = sum(len(r["verdict"]["dropped"]) for r in rows)
    out["findings"] = sum(len(r["verdict"]["findings"]) for r in rows)
    return out


def repeatability(a: list[dict], b: list[dict]) -> dict:
    """Совпадение ответов двух прогонов по одним парам: множества классов."""
    ia = {r["sample"]["key"]: _classes(r) for r in a if not r["verdict"].get("error")}
    ib = {r["sample"]["key"]: _classes(r) for r in b if not r["verdict"].get("error")}
    keys = sorted(set(ia) & set(ib))
    same = sum(ia[k] == ib[k] for k in keys)
    jac = [len(ia[k] & ib[k]) / len(ia[k] | ib[k]) if ia[k] | ib[k] else 1.0 for k in keys]
    per: dict[str, Counter] = defaultdict(Counter)
    for k in keys:
        for x in ia[k] | ib[k]:
            per[x]["any"] += 1
            per[x]["both"] += x in ia[k] and x in ib[k]
    return {
        "pairs": len(keys),
        "identical": _ratio(same, len(keys)),
        "jaccard": round(sum(jac) / len(jac), 3) if jac else None,
        "per_class": {
            x: f"{c['both']}/{c['any']}" for x, c in sorted(per.items(), key=lambda t: -t[1]["any"])
        },
    }
