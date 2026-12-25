"""Пулы и выбор отложенного набора (holdout6 — этап 20, шаг 8, docs/reports/2026-12-24-holdout6.md;
holdout7 — этап 23, docs/reports/2026-12-25-holdout7.md).

Скачивает кандидатов из открытых источников, размечает их срезами (`holdout.profile` —
только метаданные и счётчики) и выбирает книги случайно со стратификацией. Текст книг не
печатает: в выводе — id, число страниц, срез, счётчики эталона.

Скачанное — недоверенные данные: у каждого кандидата своя новая папка `_dl/<id>/`, код —
модуль пакета лаборатории, не в папке скачанного; запускать с `-I` (до этапа 24i —
`evals/holdout_pool.py`):

    uv run python -I -m pdf2fb2_lab.holdout_pool gutenberg 16  # и arxiv, wikisource, ia…
    uv run python -I -m pdf2fb2_lab.holdout_pool select gutenberg  # выбор по квоте
    uv run python -I -m pdf2fb2_lab.holdout_pool manifest  # ~/books/holdout6/manifest.json

Набор — `--set <имя>` первым аргументом (по умолчанию holdout6): папка `~/books/<имя>`, зерно —
из `SEEDS`, поэтому прежний набор остаётся воспроизводимым:

    uv run python -I -m pdf2fb2_lab.holdout_pool --set holdout7 gutenberg 16

Каталог Gutenberg — `gutcat` из `rdf-files.tar.bz2` (`~/books/reference/_dl/gut-rdf/`),
индексы Викитеки — `wsidx`; оба пишутся в `_pool/`.
"""

import json
import random
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from pdf2fb2_lab.holdout import profile, sha256, stratified

SEEDS = {"holdout6": 2026122406, "holdout7": 2026122507}
SET = "holdout6"
SEED = SEEDS[SET]
ROOT = Path("~/books/holdout6").expanduser()
DL = ROOT / "_dl"
POOL = ROOT / "_pool"


def use_set(name: str) -> None:
    """Переключить модуль на набор `name`: папка `~/books/<name>`, зерно `SEEDS[name]`."""
    global SET, SEED, ROOT, DL, POOL
    SET, SEED = name, SEEDS[name]
    ROOT = Path("~/books").expanduser() / name
    DL, POOL = ROOT / "_dl", ROOT / "_pool"


UA = {"User-Agent": "pdf2fb2-research/0.1 (book converter test set)"}

QUOTA = {
    "gutenberg": 6,
    "arxiv": 5,
    "wikisource": 4,
    "ia-rus": 2,
    "ia-eng": 2,
    "mccme": 3,
    "openstax": 2,
}
MAX_PAGES = 1000
MAX_NOLAYER_PAGES = 120  # скан без слоя распознаёт VLM (~$0.0008/стр.) — бюджет шага
# с 23c VLM распознаёт и скан с чужим плохим слоем (0066): для holdout7 тот же потолок —
# на страницы, которые конвейер отдаст VLM (`ocrcount`, счётчик без чтения)
WORK = Path("~/books/bench-runs/work").expanduser()
GOLD_POOLS = ("gutenberg", "arxiv", "wikisource")
# уже в рабочем, справочном и прежних отложенных наборах (плюс сверка по sha256 всех PDF)
GUT_SKIP = {17161, 19153, 19237, 25623, 26373, 36227, 39273, 39573, 69914, 7825}
GUT_SKIP |= {30155, 33283, 35434, 39746, 41572, 55225}
ARX_SKIP = {"1307.6726", "1501.04715", "1602.03379", "1712.02375", "1801.04109"}
ARX_SKIP |= {"1905.07812", "2003.10935", "2410.13109", "1502.03167", "1706.03762"}
ARX_SKIP |= {"2005.14165", "2303.12712"}
ARX_SEEN: set[str] = set()  # из прежних наборов — `seen()`
WS_SKIP = ("Низовой", "Источники малороссийской", "Источники_малороссийской")
OS_SKIP = ("introduction-philosophy", "us-history", "u-s-history")


def fetch(url, dst=None, timeout=300, tries=4, data=None):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA, data=data)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if dst is None:
                    return r.read()
                with open(dst, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                return dst
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                return None
            time.sleep(10 * (k + 1))
        except Exception:  # noqa: BLE001 — сеть: повтор
            time.sleep(10 * (k + 1))
    return None


def known_hashes():
    p = POOL / "known.json"
    if p.exists():
        return set(json.loads(p.read_text()))
    hs = {
        sha256(f) for f in Path("~/books").expanduser().rglob("*.pdf") if ROOT.name not in f.parts
    }
    POOL.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(sorted(hs)))
    return hs


def seen():
    """Источники книг прежних отложенных наборов (и переведённых из них) и справочного:
    id Gutenberg и arXiv, индекс Викитеки, документ IA, ссылка, slug — чтобы новый набор их
    не взял (sha256 не ловит другой отрезок той же книги Викитеки)."""
    out: set[str] = set()
    if SET == "holdout6":  # собран до этого фильтра: его выбор не меняется
        return out
    for m in sorted(Path("~/books").expanduser().glob("holdout*/manifest.json")):
        if m.parent == ROOT:
            continue
        d = json.loads(m.read_text())
        for b in d.get("books", []) + d.get("moved", []):
            for k, v in b.get("origin", {}).items():
                if k in ("gid", "index", "ident", "url", "slug"):
                    out.add(f"{k}:{v}")
                elif k == "aid":
                    out.add(f"aid:{str(v).split('v')[0]}")
    ref = Path("~/books/reference/manifest.toml").expanduser()
    for url in re.findall(r'url = "([^"]+)"', ref.read_text() if ref.exists() else ""):
        if g := re.search(r"gutenberg\.org/ebooks/(\d+)", url):
            out.add(f"gid:{g.group(1)}")
        elif a := re.search(r"arxiv\.org/abs/([^v/]+)", url):
            out.add(f"aid:{a.group(1)}")
    return out


def newdir(name):
    d = DL / name
    d.mkdir(parents=True, exist_ok=False)
    return d


def record(pool, row):
    POOL.mkdir(parents=True, exist_ok=True)
    with open(POOL / f"{pool}.jsonl", "a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def done(pool):
    p = POOL / f"{pool}.jsonl"
    return {json.loads(x)["id"] for x in p.read_text().splitlines()} if p.exists() else set()


def prof(pdf, pool, id_, extra):
    h = sha256(pdf)
    row = {"id": id_, "pool": pool, "pdf": str(pdf.relative_to(ROOT)), "sha256": h}
    row.update(dup=h in known_hashes(), **extra)
    try:
        row["profile"] = profile(pdf)
    except Exception as e:  # noqa: BLE001 — битый PDF: кандидат отпадает
        row["error"] = type(e).__name__
    record(pool, row)
    p = row.get("profile", {})
    print(
        pool,
        id_,
        "dup" if row["dup"] else "",
        p.get("pages"),
        p.get("producer_class"),
        p.get("scan"),
        p.get("lang"),
        p.get("columns"),
        p.get("outline"),
        flush=True,
    )


# --- Gutenberg ------------------------------------------------------------------------------


def gutcat():
    """Каталог RDF → книги с PDF: id, языки, PDF, HTML, LCC (названия не сохраняются)."""
    import tarfile

    out = []
    tar = Path("~/books/reference/_dl/gut-rdf/rdf-files.tar.bz2").expanduser()
    with tarfile.open(tar, "r|bz2") as t:
        for m in t:
            if not m.isfile() or not m.name.endswith(".rdf"):
                continue
            s = t.extractfile(m).read().decode("utf-8", "replace")
            pdfs = re.findall(r'rdf:about="([^"]+\.pdf)"', s)
            gid = re.search(r'ebooks/(\d+)"', s)
            if not pdfs or not gid:
                continue
            out.append(
                {
                    "id": int(gid.group(1)),
                    "lang": re.findall(r'RFC4646">(\w+)</rdf:value>', s),
                    "pdf": pdfs,
                    "html": re.findall(r'rdf:about="([^"]+\.html?)"', s)[:3],
                    "lcc": re.findall(r'LCC"/>\s*<rdf:value>(\w+)</rdf:value>', s),
                }
            )
    (POOL / "gutcat.json").write_text(json.dumps(out))
    print("gutenberg с PDF:", len(out))


def gutenberg(n):
    cat = json.loads((POOL / "gutcat.json").read_text())
    skip = seen()
    cands = [
        x
        for x in cat
        if x["lang"] == ["en"] and x["id"] not in GUT_SKIP and f"gid:{x['id']}" not in skip
    ]
    cands.sort(key=lambda x: x["id"])
    random.Random(SEED).shuffle(cands)
    have = done("gutenberg")
    for x in cands[:n]:
        key = f"gut-{x['id']}"
        if key in have:
            continue
        d = newdir(key)
        pdf = fetch(x["pdf"][0], d / "book.pdf")
        time.sleep(3)
        if not pdf:
            record("gutenberg", {"id": key, "pool": "gutenberg", "error": "download"})
            continue
        prof(
            Path(pdf),
            "gutenberg",
            key,
            {"gid": x["id"], "html": x["html"], "pdf_url": x["pdf"][0], "lcc": x["lcc"]},
        )


def gutgold(gid, prefer_tex):
    """Исходник эталона Gutenberg: TeX для LaTeX-книг, иначе HTML (своего или сделанного
    Gutenberg из текста)."""
    import zipfile

    dd = DL / f"gut-{gid}"
    if prefer_tex:
        for name in (f"{gid}-t.zip", f"{gid}-t.tex", f"{gid}.tex"):
            got = fetch(f"https://www.gutenberg.org/files/{gid}/{name}", dd / name, timeout=120)
            time.sleep(3)
            if not got:
                continue
            if name.endswith(".zip"):
                src = dd / "tex"
                src.mkdir(exist_ok=True)
                with zipfile.ZipFile(got) as z:
                    for m in z.infolist():
                        p = Path(m.filename)
                        if m.is_dir() or p.is_absolute() or ".." in p.parts:
                            continue
                        (src / p.name).write_bytes(z.read(m))
                texs = sorted(src.glob("*.tex"), key=lambda f: -f.stat().st_size)
                if texs:
                    return str(texs[0].relative_to(ROOT)), "latex"
                continue
            return str(Path(got).relative_to(ROOT)), "latex"
    for url in (
        f"https://www.gutenberg.org/files/{gid}/{gid}-h/{gid}-h.htm",
        f"https://www.gutenberg.org/files/{gid}/{gid}-h/{gid}-h.html",
        f"https://www.gutenberg.org/cache/epub/{gid}/pg{gid}-images.html",
    ):
        got = fetch(url, dd / "book.html", timeout=120)
        time.sleep(3)
        if got:
            return str(Path(got).relative_to(ROOT)), "html"
    return None, None


# --- arXiv ----------------------------------------------------------------------------------
ARX_CATS = [
    "cs.LG", "cs.CV", "cs.CL", "cs.DS", "math.AG", "math.CO", "math.AP", "math.PR",
    "physics.optics", "hep-th", "hep-ph", "quant-ph", "cond-mat.mtrl-sci", "astro-ph.SR",
    "astro-ph.CO", "q-bio.PE", "q-fin.ST", "econ.GN", "stat.ME", "eess.SP", "gr-qc",
    "nucl-th", "physics.soc-ph", "cs.CR",
]  # fmt: skip


def arxiv(n):
    """Случайные разделы, в каждом — случайные год (2008–2025) и три дня, случайная статья."""
    global ARX_SEEN
    ARX_SEEN = {k[4:] for k in seen() if k.startswith("aid:")}
    rng = random.Random(SEED + 1)
    cats = ARX_CATS[:]
    rng.shuffle(cats)
    have = done("arxiv")
    for cat in cats[:n]:
        y, m, d = rng.randint(2008, 2025), rng.randint(1, 12), rng.randint(1, 25)
        q = f"cat:{cat}+AND+submittedDate:[{y}{m:02d}{d:02d}0000+TO+{y}{m:02d}{d + 3:02d}2359]"
        s = fetch(
            f"https://export.arxiv.org/api/query?search_query={q}&max_results=100", timeout=90
        )
        time.sleep(4)
        ids = re.findall(r"<id>http://arxiv.org/abs/([^<]+)</id>", (s or b"").decode())
        ids = [i for i in ids if i.split("v")[0] not in ARX_SKIP | ARX_SEEN]
        rng.shuffle(ids)
        for aid in ids[:4]:
            key = "arxiv-" + aid.replace("/", "_")
            if key in have:
                break
            dd = newdir(key)
            src = fetch(f"https://arxiv.org/e-print/{aid}", dd / "eprint", timeout=120)
            time.sleep(4)
            pdf = fetch(f"https://arxiv.org/pdf/{aid}", dd / "paper.pdf", timeout=120)
            time.sleep(4)
            if not (src and pdf):
                record("arxiv", {"id": key, "pool": "arxiv", "error": "download", "cat": cat})
                continue
            head = Path(src).read_bytes()[:4]
            kind = "gzip" if head[:2] == b"\x1f\x8b" else ("pdf" if head == b"%PDF" else "other")
            prof(Path(pdf), "arxiv", key, {"aid": aid, "cat": cat, "year": y, "src_kind": kind})
            if kind == "gzip":
                break


def arxgold(key):
    """e-print (tar.gz или gz одного файла) → главный .tex: тот, где \\documentclass."""
    import gzip
    import tarfile

    dd = DL / key
    src = dd / "src"
    src.mkdir(exist_ok=True)
    data = gzip.decompress((dd / "eprint").read_bytes())
    tmp = dd / "eprint.tar"
    tmp.write_bytes(data)
    if tarfile.is_tarfile(tmp):
        with tarfile.open(tmp) as t:
            t.extractall(src, filter="data")
    else:
        (src / "main.tex").write_bytes(data)
    mains = [
        f
        for f in src.rglob("*.tex")
        if re.search(rb"\\document(class|style)", f.read_bytes()[:20000])
    ]
    mains.sort(key=lambda f: -f.stat().st_size)
    return str(mains[0].relative_to(ROOT)) if mains else None


# --- Викитека -------------------------------------------------------------------------------
WS_API = "https://ru.wikisource.org/w/api.php"


def ws(**q):
    q = {"format": "json", **q}
    for _ in range(6):
        time.sleep(2)
        try:
            req = urllib.request.Request(WS_API + "?" + urllib.parse.urlencode(q), headers=UA)
            return json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            time.sleep(30)
    raise SystemExit("429")


def wsidx():
    out, cont = [], {}
    while True:
        d = ws(action="query", list="allpages", apnamespace="106", aplimit="max", **cont)
        out += [x["title"] for x in d["query"]["allpages"]]
        if "continue" not in d:
            break
        cont = {"apcontinue": d["continue"]["apcontinue"]}
    (POOL / "wsidx.json").write_text(json.dumps(out, ensure_ascii=False))
    print("индексов", len(out))


def wikisource(n, tries=40, min_run=15, max_run=40):
    """Случайные индексы с PDF; берётся окно до 40 страниц внутри самого длинного отрезка
    вычитанных (уровень 3–4) страниц, если он не короче 15."""
    skip = seen()
    idx = sorted(
        t
        for t in json.loads((POOL / "wsidx.json").read_text())
        if t.lower().endswith(".pdf")
        and not any(s in t for s in WS_SKIP)
        and f"index:{t}" not in skip
    )
    rng = random.Random(SEED + 2)
    got = len(done("wikisource"))
    for i, t in enumerate(rng.sample(idx, tries)):
        if got >= n:
            break
        key = f"ws-{i:02d}"
        if (DL / key).exists():
            continue
        d = ws(
            action="query",
            list="proofreadpagesinindex",
            prppiititle=t,
            prppiiprop="ids|title",
            prppiilimit="max",
        )
        pp = d.get("query", {}).get("proofreadpagesinindex", [])
        ids = [p["pageid"] for p in pp if p.get("pageid", 0) > 0]  # 0 — страницы ещё нет
        qual = {}
        for j in range(0, len(ids), 50):
            r = ws(action="query", prop="proofread", pageids="|".join(map(str, ids[j : j + 50])))
            pages = r.get("query", {}).get("pages", {})
            for v in pages.values() if isinstance(pages, dict) else pages:
                tail = v.get("title", "").rsplit("/", 1)[-1]
                if tail.isdigit():
                    qual[int(tail)] = v.get("proofread", {}).get("quality")
        good = sorted(k for k, v in qual.items() if v in (3, 4))
        best, run, start = (0, 0), 0, 0
        for j, p in enumerate(good):
            if j == 0 or p != good[j - 1] + 1:
                start = p
            if p - start + 1 > run:
                run, best = p - start + 1, (start, p)
        print("индекс", i, "страниц", len(qual), "вычитано", len(good), "подряд", run, flush=True)
        if run < min_run:
            continue
        lo = best[0] + (rng.randint(0, run - max_run) if run > max_run else 0)
        hi = min(best[1], lo + max_run - 1)
        name = t.split(":", 1)[1]
        info = ws(action="query", titles=f"File:{name}", prop="imageinfo", iiprop="url|size")
        ii = next(iter(info["query"]["pages"].values())).get("imageinfo", [{}])[0]
        if not ii.get("url") or ii.get("size", 0) > 400e6:
            continue
        dd = newdir(key)
        full = fetch(ii["url"], dd / "full.pdf", timeout=900)
        if not full:
            continue
        cut(key, t, lo, hi)
        got += 1


def cut(key, index, lo, hi):
    import pymupdf

    dd = DL / key
    with pymupdf.open(dd / "full.pdf") as src:
        if hi > src.page_count:
            return
        out = pymupdf.open()
        out.insert_pdf(src, from_page=lo - 1, to_page=hi - 1)
        out.save(dd / "cut.pdf")
    (dd / "index.json").write_text(
        json.dumps({"index": index, "lo": lo, "hi": hi}, ensure_ascii=False)
    )
    prof(dd / "cut.pdf", "wikisource", key, {"index": index, "lo": lo, "hi": hi})


def wsgold(key):
    """Вычитанный текст отрезка → gold.wiki и gold.html (API parse)."""
    dd = DL / key
    info = json.loads((dd / "index.json").read_text())
    name = info["index"].split(":", 1)[1]
    bodies = []
    for a in range(info["lo"], info["hi"] + 1, 8):
        nums = range(a, min(info["hi"], a + 7) + 1)
        d = ws(
            action="query",
            prop="revisions",
            rvprop="content",
            rvslots="main",
            titles="|".join(f"Страница:{name}/{n}" for n in nums),
        )
        bypage = {
            int(v["title"].rsplit("/", 1)[1]): v["revisions"][0]["slots"]["main"]["*"]
            for v in d["query"]["pages"].values()
            if v.get("revisions")
        }
        for n in nums:
            body = re.sub(r"(?s)<noinclude>.*?</noinclude>", "", bypage.get(n, ""))
            bodies.append(body.strip("\n"))
    wt = "\n".join(bodies) + "\n\n<references/>\n"
    (dd / "gold.wiki").write_text(wt)
    wsparse(dd)


def unwrap(wt: str, name: str = "ВАР") -> str:
    """{{ВАР|текст}} → текст. Шаблон Викитеки печатает страницу дважды: в дореформенной
    орфографии и «тот же текст в современной орфографии»; в PDF — только первое, и эталон
    с копией удваивал текст (пропущено около 50%)."""
    out, i, head = [], 0, "{{" + name + "|"
    while (k := wt.find(head, i)) >= 0:
        out.append(wt[i:k])
        j, depth, inner = k + len(head), 1, None
        start = j
        while j < len(wt) and depth:
            if wt.startswith("{{", j):
                depth, j = depth + 1, j + 2
            elif wt.startswith("}}", j):
                depth, j = depth - 1, j + 2
            elif wt[j] == "|" and depth == 1 and inner is None:
                inner, j = wt[start:j], j + 1  # второй параметр (своя современная копия)
            else:
                j += 1
        out.append(inner if inner is not None else wt[start : j - 2])
        i = j
    return "".join(out) + wt[i:]


def wsparse(dd: Path) -> None:
    """gold.wiki → gold.html (API parse), без шаблона {{ВАР}} (`unwrap`)."""
    info = json.loads((dd / "index.json").read_text())
    name = info["index"].split(":", 1)[1]
    wt = unwrap((dd / "gold.wiki").read_text())
    data = urllib.parse.urlencode(
        {
            "format": "json",
            "action": "parse",
            "text": wt,
            "contentmodel": "wikitext",
            "title": f"Страница:{name}/{info['lo']}",
            "prop": "text",
            "disablelimitreport": 1,
        }
    ).encode()
    time.sleep(2)
    r = json.loads(fetch(WS_API, data=data, timeout=180))
    (dd / "gold.html").write_text("<html><body>" + r["parse"]["text"]["*"] + "</body></html>")


# --- Internet Archive, МЦНМО, OpenStax (без эталона) ----------------------------------------


def ia(n, lang):
    """Случайный год 1800–1925 (общественное достояние), случайный документ с «Text PDF»."""
    skip = seen()
    rng = random.Random(f"{SEED}:ia:{lang}")
    got, tries = len(done(f"ia-{lang}")), 0
    while got < n and tries < 25:
        tries += 1
        y = rng.randint(1800, 1925)
        q = f'mediatype:texts AND language:({lang}) AND year:{y} AND format:("Text PDF")'
        url = "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(
            {
                "q": q,
                "fl[]": "identifier",
                "rows": 200,
                "output": "json",
                "sort[]": "identifier asc",
            }
        )
        docs = json.loads(fetch(url, timeout=90) or b"{}").get("response", {}).get("docs", [])
        time.sleep(2)
        if not docs:
            continue
        ident = rng.choice(docs)["identifier"]
        key = f"ia-{lang}-{tries:02d}"
        if f"ident:{ident}" in skip:
            continue
        if (DL / key).exists():
            got += key in done(f"ia-{lang}")
            continue
        meta = json.loads(fetch(f"https://archive.org/metadata/{ident}", timeout=90) or b"{}")
        pdfs = [f for f in meta.get("files", []) if f.get("format") == "Text PDF"]
        md = meta.get("metadata", {})
        if (
            not pdfs
            or int(pdfs[0].get("size") or 0) > 250e6
            or int(md.get("imagecount") or 0) > 900
        ):
            continue
        dd = newdir(key)
        name = urllib.parse.quote(pdfs[0]["name"])
        pdf = fetch(f"https://archive.org/download/{ident}/{name}", dd / "book.pdf", timeout=900)
        if pdf:
            lic = str(md.get("licenseurl") or md.get("rights") or "")[:120]
            prof(Path(pdf), f"ia-{lang}", key, {"ident": ident, "year": y, "license": lic})
            got += 1


def mccme(n):
    html = (fetch("https://www.mccme.ru/free-books/", timeout=90) or b"").decode("utf-8", "replace")
    links = sorted(set(re.findall(r'href="([^"]+\.pdf)"', html, re.I)))
    skip = seen()
    rng = random.Random(SEED + 3)
    rng.shuffle(links)
    got = len(done("mccme"))
    for i, href in enumerate(links, 1):
        if got >= n:
            break
        key = f"mccme-{i:02d}"
        if (DL / key).exists():
            continue
        url = urllib.parse.urljoin("https://www.mccme.ru/free-books/", href)
        if f"url:{url}" in skip:
            continue
        dd = newdir(key)
        pdf = fetch(url, dd / "book.pdf", timeout=600)
        time.sleep(2)
        if pdf:
            prof(Path(pdf), "mccme", key, {"url": url})
            got += 1


def openstax(n):
    s = fetch(
        "https://openstax.org/apps/cms/api/v2/pages/?type=books.Book&fields=title,"
        "high_resolution_pdf_url,book_state&limit=250",
        timeout=90,
    )
    items, skip = [], seen()
    for x in json.loads(s or b"{}").get("items", []):
        meta = x.get("meta") or {}
        url = x.get("high_resolution_pdf_url")
        slug = meta.get("slug") or ""
        if x.get("book_state") == "live" and meta.get("locale") == "en" and url:
            if not any(k in slug for k in OS_SKIP) and f"slug:{slug}" not in skip:
                items.append({"slug": slug, "url": url})
    items.sort(key=lambda x: x["slug"])
    print("openstax:", len(items), flush=True)
    rng = random.Random(SEED + 4)
    rng.shuffle(items)
    got = len(done("openstax"))
    for i, x in enumerate(items):
        if got >= n:
            break
        key = f"openstax-{i:02d}"
        if (DL / key).exists():
            continue
        dd = newdir(key)
        pdf = fetch(x["url"], dd / "book.pdf", timeout=1800)
        if pdf:
            prof(Path(pdf), "openstax", key, x)
            got += 1


# --- выбор ----------------------------------------------------------------------------------


def cands(pool):
    p = POOL / f"{pool}.jsonl"
    rows = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
    q = POOL / f"{pool}.ocr.json"  # нет файла (holdout6) — отсев как прежде
    ocr = json.loads(q.read_text()) if q.exists() else {}
    out = []
    for r in rows:
        pr = r.get("profile")
        if r.get("error") or not pr or r.get("dup") or not 4 <= pr["pages"] <= MAX_PAGES:
            continue
        if pr["scan"] == "nolayer" and pr["pages"] > MAX_NOLAYER_PAGES:
            continue
        if ocr.get(r["id"], 0) > MAX_NOLAYER_PAGES:
            continue
        out.append(r)
    return out


def ocrcount(pool):
    """Сколько страниц каждого кандидата-скана конвейер отдаст VLM: сканы без слоя
    (`pages_to_ocr`) и страницы чужого плохого слоя (`foreign_layer`, tesseract выборки).
    Только счётчики — в `_pool/<pool>.ocr.json`; `cands` отсеивает больше MAX_NOLAYER_PAGES.
    Извлечение — в общий кэш этапов (`WORK`), тяжёлое: запускать под общей блокировкой."""
    from pdf2fb2.extract.ocr import pages_to_ocr
    from pdf2fb2.pipeline import Job

    p = POOL / f"{pool}.ocr.json"
    got = json.loads(p.read_text()) if p.exists() else {}
    rows = [json.loads(x) for x in (POOL / f"{pool}.jsonl").read_text().splitlines()]
    for r in rows:
        pr = r.get("profile") or {}
        if r["id"] in got or r.get("error") or r.get("dup") or pr.get("scan") == "no":
            continue
        if not 4 <= pr.get("pages", 0) <= MAX_PAGES:
            continue
        job = Job(ROOT / r["pdf"], WORK)
        doc = job.extract()
        lc = job.layer(doc)
        got[r["id"]] = len(set(pages_to_ocr(doc)) | set(lc.pages))
        print(
            pool, r["id"], "стр.", len(doc.pages), "в VLM", got[r["id"]], lc.agreement, flush=True
        )
        p.write_text(json.dumps(got, indent=1))


def stratum(r):
    pr = r["profile"]
    if r["pool"] == "gutenberg":
        c = pr["creator"].lower().strip()
        if pr["producer_class"] == "tex":
            return "tei" if c == "tex" else ("epubmaker" if "epubmaker" in c else "latex")
        return pr["producer_class"]
    if r["pool"] == "arxiv":
        return f"{pr['producer_class']}-{pr['columns']}col"
    if r["pool"].startswith("ia") or r["pool"] == "wikisource":
        return f"{pr['producer_class']}-{pr['scan']}"
    return f"{pr['producer_class']}-{pr['columns']}col-{pr['lang']}"


def coverage(gold, pdf):
    """Доля слов эталона (от 4 букв), которые есть в слое PDF: эталон — та же книга?"""
    import pymupdf

    from pdf2fb2_lab.refeval import toks

    words = set()
    with pymupdf.open(pdf) as d:
        for pg in d:
            words.update(w for w in toks(pg.get_text("text")) if len(w) >= 4)
    gw = [w for b in gold["blocks"] for w in toks(b["text"]) if len(w) >= 4]
    return sum(w in words for w in gw) / len(gw) if gw else 0.0


def try_gold(r):
    from pdf2fb2_lab import refgold

    pr = r["profile"]
    if r["pool"] == "gutenberg":
        st = stratum(r)
        src, fmt = gutgold(r["gid"], st == "latex")
        sl = {"tei": "gutenberg-tei", "latex": "gutenberg-tex", "epubmaker": "gutenberg-tex"}
        sl = sl.get(st, f"gutenberg-{pr['producer_class']}")
    elif r["pool"] == "arxiv":
        src = arxgold(r["id"]) if r.get("src_kind") == "gzip" else None
        fmt, sl = "latex", f"arxiv-{pr['columns']}col"
    else:
        wsgold(r["id"])
        src, fmt, sl = str((DL / r["id"] / "gold.html").relative_to(ROOT)), "html", None
        sl = "wikisource-scan" if pr["scan"] != "no" else "wikisource-text"
    if not src:
        print(r["id"], "исходника нет", flush=True)
        return None
    try:
        gold = refgold.build(ROOT / src, fmt)
    except Exception as e:  # noqa: BLE001 — pandoc не прочёл: кандидат отпадает
        print(r["id"], "эталон не собрался", type(e).__name__, flush=True)
        return None
    # у скана без слоя сверять эталон не с чем — только число блоков
    cov = coverage(gold, ROOT / r["pdf"]) if pr["scan"] != "nolayer" else None
    nb, dropped = len(gold["blocks"]), len(gold.get("dropped_lines") or [])
    print(r["id"], "блоков", nb, "строк выброшено", dropped, "совпало слов", cov, flush=True)
    if nb < 20 or (cov is not None and cov < 0.5):
        return None
    return {
        "gold_source": src,
        "gold_fmt": fmt,
        "gold_slice": sl,
        "gold_coverage": cov,
        "gold_dropped_lines": dropped,
    }


def select(pool):
    """Порядок: стратифицированная случайная перестановка всех кандидатов пула (срезы по кругу);
    берутся первые по квоте, у пулов с эталоном — только те, чей эталон собрался сам и совпал
    со слоем PDF (≥ 50% слов). Ручных поправок эталона нет: их пришлось бы делать глядя."""
    rng = random.Random(f"{SEED}:select:{pool}")
    cs = sorted(cands(pool), key=lambda r: r["id"])
    out, rejected = [], []
    for r in stratified(cs, stratum, len(cs), rng):
        if len(out) >= QUOTA[pool]:
            break
        g = try_gold(r) if pool in GOLD_POOLS else {}
        if g is None:
            rejected.append(r["id"])
            continue
        out.append({**r, **g, "stratum": stratum(r)})
    (POOL / f"{pool}.selected.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(
        pool,
        "кандидатов",
        len(cs),
        "срезы",
        dict(Counter(stratum(r) for r in cs)),
        "выбрано",
        [(r["id"], r["stratum"]) for r in out],
        "отпали",
        rejected,
        flush=True,
    )


def manifest():
    """Выбранное → `manifest.json` и PDF в корне набора (`<id>.pdf`)."""
    books = []
    for pool in QUOTA:
        p = POOL / f"{pool}.selected.json"
        for r in json.loads(p.read_text()) if p.exists() else []:
            name = r["id"]
            dst = ROOT / f"{name}.pdf"
            if not dst.exists():
                shutil.copy(ROOT / r["pdf"], dst)
            pr = r["profile"]
            src = "ia" if pool.startswith("ia") else pool
            books.append(
                {
                    "name": name,
                    "file": dst.name,
                    "source": src,
                    "pool": pool,
                    "stratum": r["stratum"],
                    "slices": {k: pr[k] for k in ("producer_class", "scan", "lang", "columns")}
                    | {"outline": pr["outline"], "pages": pr["pages"]},
                    "pages": pr["pages"],
                    "has_gold": bool(r.get("gold_source")),
                    "gold_source": r.get("gold_source"),
                    "gold_fmt": r.get("gold_fmt"),
                    "gold_slice": r.get("gold_slice"),
                    "gold_coverage": r.get("gold_coverage"),
                    "sha256": r["sha256"],
                    "origin": {
                        k: r[k]
                        for k in (
                            "gid",
                            "aid",
                            "cat",
                            "year",
                            "index",
                            "lo",
                            "hi",
                            "ident",
                            "license",
                            "url",
                            "slug",
                        )
                        if k in r
                    },
                }
            )
    m = {
        "name": SET,
        "created": time.strftime("%Y-%m-%d"),
        "seed": SEED,
        "rule": "не читать: только сводные цифры (docs/guides/holdout.md)",
        "quota": QUOTA,
        "books": books,
    }
    (ROOT / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1))
    print(
        "книг",
        len(books),
        "с эталоном",
        sum(b["has_gold"] for b in books),
        dict(Counter(b["source"] for b in books)),
    )


if __name__ == "__main__":
    argv = sys.argv[1:]
    if argv[:1] == ["--set"]:
        use_set(argv[1])
        argv = argv[2:]
    cmd, args = argv[0], argv[1:]
    if cmd == "ia":
        ia(int(args[0]), args[1])
    elif cmd in ("gutenberg", "arxiv", "wikisource", "mccme", "openstax"):
        globals()[cmd](int(args[0]))
    elif cmd == "cut":
        cut(args[0], args[1], int(args[2]), int(args[3]))
    elif cmd in ("select", "wsgold", "ocrcount"):
        globals()[cmd](args[0])
    elif cmd == "wsparse":  # папка с gold.wiki и index.json: эталон заново, без {{ВАР}}
        wsparse(Path(args[0]).expanduser())
    elif cmd in ("gutcat", "wsidx", "manifest"):
        globals()[cmd]()
    else:
        known_hashes()
