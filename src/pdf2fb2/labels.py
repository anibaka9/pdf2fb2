"""Разметка человеком для калибровки визуального судьи (этап 20, шаг 6; `docs/evals.md`,
разд. 13).

Судья (`judge.py`) замерен без человека: мутациями и эталоном справочного набора. Точность
классов, которых эталон не видит (заголовки, служебный текст, символы, переносы), и полнота
на настоящих, а не внесённых бедах — только по разметке человека. Здесь три части:

- **Задание** (`make`): 60–100 пар «страница PDF ↔ то же место книги» из рабочего и
  справочного наборов (не holdout6 — его не читают): страницы мутантов, их исходных книг,
  справочного набора с бедой и без неё по эталону, места утверждений и случайные страницы.
  Источник пар — полный замер судьи (`~/books/judge/runs/full-*.json`), случайные страницы
  судья смотрит заново. Место книги — тот же кусок HTML, который судья видит снимком
  (`judge.Renderer.place_html`: блоки страницы по карте мест, части с соседних страниц
  приглушены), страница PDF — картинкой (`pdfview.render_page`). Пара, место которой не
  прошло проверку показа (`placemap.check_place`), в задание не идёт. Порядок
  перемешан; разметчик не видит, откуда пара и что нашёл судья: это лежит в `key.json`,
  который в сервис не отправляется. В конце задания — 5–8 уже показанных пар ещё раз, без
  предупреждения (повторяемость человека).
- **Страница разметки** (`page_html` и др.; маршруты `label/…` в `service.py`): пара разом,
  кнопки классов каталога, «бед нет», «не понять», заметка; отметки сразу на сервер в
  `labels.json` задания.
- **Калибровка** (`score`): полнота и точность судьи — и для сравнения отчёта проверок и
  мутаций — против отметок человека по классам; `update_catalog` пишет итог в поле `judge`
  каталога дефектов.

Задание — папка: `set.json` (пары и классы), `pages/`, `places/`, `img/`, `key.json` (правда
для калибровки), `labels.json` (отметки). В сервис она попадает загрузкой (`push`): данные
выложенного сервиса принадлежат root, писать туда напрямую нельзя.
"""

from __future__ import annotations

import html
import io
import json
import random
import re
import shutil
import tarfile
import threading
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

VERSION = 1
NAME = re.compile(r"^[\w\-]{1,64}$")
ITEM_FILES = re.compile(r"^(set\.json|(pages|places|img)/[\w.\-]{1,120})$")
NOTE_MAX = 2000

# короткие названия классов для кнопок: полное название и описание — подсказкой
SHORT = {
    "T1": "текст потерян",
    "T2": "лишний текст",
    "T3": "не те символы",
    "T4": "не тот порядок",
    "T5": "служебный текст",
    "T6": "диакритика отдельно",
    "T7": "выделение потеряно",
    "T8": "склеилось без пробела",
    "P1": "обрыв абзаца",
    "P2": "обрывки",
    "P3": "чужое в абзаце",
    "P4": "переносы",
    "P5": "указатель построчно",
    "P6": "разрез по фразам",
    "S1": "нет заголовка",
    "S2": "ложный заголовок",
    "S5": "заголовок обрезан",
    "S6": "дубль заголовка",
    "S7": "нет номера раздела",
    "S8": "заголовок не тот",
    "N1": "сноски не узнаны",
    "N3": "хвост сноски в тексте",
    "B1": "ложный блок",
    "B2": "блок не выделен",
    "B3": "блок разрезан",
    "F1": "рисунок потерян",
    "F2": "таблица абзацами",
    "F3": "таблица разорвана",
    "F4": "ложная таблица",
    "F5": "формула рассыпалась",
    "F7": "слово в формуле",
}
GROUPS = [
    ("P", "Абзацы"),
    ("T", "Текст"),
    ("S", "Заголовки"),
    ("N", "Сноски"),
    ("B", "Врезки, стихи, цитаты"),
    ("F", "Рисунки, таблицы, формулы"),
]

# проверка отчёта → классы, о которых её ⚠️ на странице говорит (страницы — из подробностей)
REPORT_CLASSES = {
    "происхождение": {"T1", "T2"},
    "покрытие слов": {"T1"},
    "лишний текст": {"T2", "T5"},
    "форма абзацев": {"P1", "P2", "P4", "P6"},
    "структура": {"S1", "S2", "S5", "S6", "S7", "S8"},
    "сноски": {"N1", "N3"},
    "колонтитулы": {"T5"},
    "сверка с картинкой": {"T1", "T2", "T3"},
    "колонтитулы без разметки": {"T5"},
    "символы": {"T3", "T6"},
    "обрывки": {"P1", "P2"},
    "виды блоков": {"B1", "B2", "B3"},
    "переделка (детектор)": {"F2", "F3"},
}
# группа правды эталона (judgeeval.page_truth) → класс, которым её назвал бы человек
REF_CLASS = {"broken": "P1", "glued": "P3", "missing": "T1", "extra": "T2"}

# выборка задания из полного замера судьи: вид пары → сколько
QUOTAS = {"mut": 18, "base": 12, "ref_bad": 14, "ref_clean": 12, "assert": 5}
RANDOM_PAGES = 10
REPEATS = 7
MIN_N = 8  # меньше пар с классом (у человека или у судьи) — класс «мало данных»
THRESHOLD = 0.8  # порог разд. 5.4: полнота и точность


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def family(cls: str) -> set[str]:
    from pdf2fb2.judgeeval import FAMILY

    return FAMILY.get(cls, {cls})


# --- что говорит отчёт о странице ----------------------------------------------------------

_CHECK = re.compile(r"^- (✅|⚠️|❌) \*\*(.+?)\*\*")
_PAGES = re.compile(
    r"стр\.\s*(\d+(?:\s*[–-]\s*\d+)?(?:\s*\(\d+\))?(?:\s*,\s*\d+(?:\s*[–-]\s*\d+)?(?:\s*\(\d+\))?)*)"
)


def report_pages(md: str) -> dict[int, set[str]]:
    """Отчёт проверок (markdown) → страница → классы, о которых говорят ⚠️/❌ проверки,
    упомянувшие эту страницу."""
    out: dict[int, set[str]] = defaultdict(set)
    cur: set[str] = set()
    for ln in md.splitlines():
        if ln.startswith("## "):
            break
        m = _CHECK.match(ln)
        if m:
            cur = REPORT_CLASSES.get(m[2], set()) if m[1] != "✅" else set()
        elif not ln.startswith("  "):
            cur = set()
        if not cur:
            continue
        for pm in _PAGES.finditer(ln):
            for part in pm[1].split(","):
                part = re.sub(r"\(\d+\)", "", part).strip()
                ab = re.split(r"\s*[–-]\s*", part, maxsplit=1)
                lo = int(ab[0])
                hi = int(ab[1]) if len(ab) > 1 and ab[1].isdigit() else lo
                for p in range(lo, min(hi, lo + 20) + 1):
                    out[p] |= cur
    return dict(out)


def report_text(sample: dict, work: Path) -> str | None:
    """Отчёт книги пары: у мутанта — из его описания (`mutate --save`), у остальных — отчёт
    прогона `bench` той же книги."""
    fb2 = Path(sample["fb2"])
    if sample["kind"] == "mut":
        meta = fb2.with_suffix(".json")
        if meta.exists():
            return json.loads(meta.read_text(encoding="utf-8")).get("report")
        return None
    from pdf2fb2.pipeline import job_id

    pdf = Path(sample["pdf"])
    if not pdf.exists():
        return None
    for name in ("bench/book.report.md", "report/report.md"):
        p = work / job_id(pdf) / name
        if p.exists():
            return p.read_text(encoding="utf-8")
    return None


# --- задание -------------------------------------------------------------------------------


def _judge_classes(row: dict) -> list[str]:
    from pdf2fb2.judgeeval import _classes

    return sorted(_classes(row))


def choose(rows: list[dict], rng: random.Random, quotas: dict | None = None) -> list[dict]:
    """Пары из полного замера судьи по квотам; одна страница книги — один раз (мутант и его
    исходная страница рядом выдали бы, откуда пара)."""
    quotas = {**QUOTAS, **(quotas or {})}
    rows = [r for r in rows if not r["verdict"].get("error")]
    pools: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        s = r["sample"]
        k = s["kind"]
        if k == "ref":
            k = "ref_bad" if set(s["truth"]) & set(REF_CLASS) else "ref_clean"
        pools[k].append(r)
    used: set[tuple[str, int]] = set()
    out: list[dict] = []
    for kind in ("assert", "mut", "ref_bad", "ref_clean", "base"):
        pool = pools.get(kind, [])
        if kind == "mut":  # по мутанту на класс, потом остальные — случайно
            by: dict[str, list[dict]] = defaultdict(list)
            for r in pool:
                by[r["sample"]["truth"][0]].append(r)
            first = [rng.choice(v) for _, v in sorted(by.items())]
            rest = [r for r in pool if r not in first]
            rng.shuffle(first)
            rng.shuffle(rest)
            pool = first + rest
        else:
            pool = pool[:]
            rng.shuffle(pool)
        k = 0
        for r in pool:
            if k >= quotas.get(kind, 0):
                break
            key = (r["sample"]["book"], r["sample"]["page"])
            if key in used:
                continue
            used.add(key)
            out.append({**r, "pick": kind})
            k += 1
    return out


def random_samples(rows: list[dict], picked: list[dict], rng: random.Random, k: int) -> list:
    """Случайные страницы книг замера, которых в задании ещё нет (судья смотрит их заново)."""
    import pymupdf

    from pdf2fb2.judgeeval import Sample

    books: dict[str, tuple[str, str]] = {}
    for r in rows:
        s = r["sample"]
        if s["kind"] in ("base", "ref"):
            books[s["book"]] = (s["pdf"], s["fb2"])
    used = {(r["sample"]["book"], r["sample"]["page"]) for r in picked}
    used |= {(r["sample"]["book"], r["sample"]["page"]) for r in rows}
    names = sorted(books)
    out = []
    tries = 0
    while len(out) < k and names and tries < 50 * k:
        tries += 1
        book = rng.choice(names)
        pdf, fb2 = books[book]
        with pymupdf.open(pdf) as d:
            n = len(d)
        if n < 3:
            continue
        page = rng.randint(2, n - 1)
        if (book, page) in used:
            continue
        used.add((book, page))
        out.append(Sample("random", book, pdf, fb2, page))
    return out


def _copy_images(body: str, folder: Path, out: Path, prefix: str) -> str:
    """Картинки места: `img/<имя>` книги → `img/<пара>-<имя>` задания."""

    def repl(m: re.Match) -> str:
        name = m[2]
        src = folder / "img" / name
        if not src.is_file() or not re.fullmatch(r"[\w.\-]{1,100}", name):
            return m[0]
        dst = f"{prefix}-{name}"
        (out / "img").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out / "img" / dst)
        return f'{m[1]}img/{dst}"'

    return re.sub(r'(src=")img/([^"]+)"', repl, body)


def trim_margins(src: Path, dst: Path, pad: int = 14) -> None:
    """Картинка страницы без пустых полей: на телефоне текст страницы крупнее. Колонтитулы и
    номер страницы напечатаны — они остаются."""
    from PIL import Image, ImageOps

    with Image.open(src) as im:
        gray = ImageOps.invert(im.convert("L")).point(lambda v: 255 if v > 24 else 0)
        box = gray.getbbox()
        if box is None:
            shutil.copyfile(src, dst)
            return
        x0, y0, x1, y1 = box
        box = (
            max(0, x0 - pad),
            max(0, y0 - pad),
            min(im.width, x1 + pad),
            min(im.height, y1 + pad),
        )
        cut = im.crop(box)
        if dst.suffix == ".jpg":
            cut.convert("RGB").save(dst, quality=75)
        else:
            cut.save(dst, optimize=True)


def class_table() -> list[dict]:
    """Классы для кнопок: видимые на паре (как у судьи), с коротким названием и группой."""
    from pdf2fb2.judge import class_list

    return [
        {"id": i, "short": SHORT.get(i, n), "name": n, "description": d, "group": i[0]}
        for i, n, d in class_list()
    ]


def make(
    out: Path,
    run_json: Path,
    work: Path,
    seed: int = 20261224,
    quotas: dict | None = None,
    random_pages: int = RANDOM_PAGES,
    repeats: int = REPEATS,
    log=print,
) -> dict:
    """Собрать задание разметки в `out`. Возвращает `set.json`."""
    from pdf2fb2 import judgeeval as je
    from pdf2fb2 import pdfview
    from pdf2fb2.judge import Renderer

    if out.exists() and (out / "labels.json").exists():
        raise FileExistsError(f"{out}: в задании уже есть отметки — соберите новое в другую папку")
    rng = random.Random(seed)
    rows = json.loads(run_json.read_text(encoding="utf-8"))
    picked = choose(rows, rng, quotas)
    log(f"из замера судьи: {len(picked)} пар " + str(Counter(r["pick"] for r in picked)))
    if random_pages:
        extra = random_samples(rows, picked, rng, random_pages)
        new = je.run(extra, out / "judge-random.json", log=log)
        picked += [{**r, "pick": "random"} for r in new]
        log(f"случайных страниц: {len(new)}")
    out.mkdir(parents=True, exist_ok=True)
    for d in ("pages", "places", "img"):
        shutil.rmtree(out / d, ignore_errors=True)
        (out / d).mkdir()
    ids: set[str] = set()
    pairs: dict[str, dict] = {}
    key: dict[str, dict] = {}
    reports: dict[str, dict[int, set[str]] | None] = {}
    display_errors: list[dict] = []
    with Renderer() as r:
        for row in picked:
            s = row["sample"]
            body, place, folder = r.place_html(Path(s["pdf"]), Path(s["fb2"]), s["page"])
            if not body.strip() or not place.blocks:
                log(f"пропуск: {s['key']} — места в книге нет")
                continue
            if not place.check.get("ok", True):
                # место не совпало со страницей: разметчику его не показываем
                display_errors.append({"key": s["key"], **place.check})
                log(f"ошибка показа: {s['key']} — {place.check.get('reason')}")
                continue
            while (pk := f"{rng.getrandbits(24):06x}") in ids:
                pass
            ids.add(pk)
            img = pdfview.render_page(Path(s["pdf"]), s["page"] - 1, 1200, out / ".render" / pk)
            if img is None:
                continue
            page_name = f"{pk}{img.suffix}"
            trim_margins(img, out / "pages" / page_name)
            body = _copy_images(body, folder, out, pk)
            (out / "places" / f"{pk}.html").write_text(body, encoding="utf-8")
            pairs[pk] = {"image": f"pages/{page_name}", "place": f"places/{pk}.html"}
            pairs[pk]["pdf_page"] = s["page"]
            rk = s["fb2"]
            if rk not in reports:
                md = report_text(s, work)
                reports[rk] = report_pages(md) if md is not None else None
            rp = reports[rk]
            ref = None
            if s["kind"] in ("ref", "assert"):
                ref = sorted(
                    {REF_CLASS[g] for g in s["truth"] if g in REF_CLASS}
                    | {c for c in s["truth"] if c not in REF_CLASS}
                )
            key[pk] = {
                "pick": row["pick"],
                "kind": s["kind"],
                "book": s["book"],
                "page": s["page"],
                "fb2": s["fb2"],
                "pdf": s["pdf"],
                "judge": _judge_classes(row),
                "judge_findings": row["verdict"]["findings"],
                "report": sorted(rp.get(s["page"], set())) if rp is not None else None,
                "mutation": s["truth"][0] if s["kind"] == "mut" else None,
                "mutation_where": s.get("where", ""),
                "reference": ref,
                "reference_known": s.get("known", []),
            }
    shutil.rmtree(out / ".render", ignore_errors=True)
    order = list(pairs)
    rng.shuffle(order)
    # повтор: пары из первой половины ещё раз — вперемешку среди последних
    n_rep = min(repeats, len(order) // 4)
    rep = rng.sample(order[: len(order) // 2], n_rep)
    tail_from = max(len(order) // 2, len(order) - 2 * n_rep)
    tail = order[tail_from:] + rep
    rng.shuffle(tail)
    seq = order[:tail_from] + tail
    items = [{"n": i, "pair": pk} for i, pk in enumerate(seq, 1)]
    meta = {
        "version": VERSION,
        "name": out.name,
        "made": _now(),
        "classes": class_table(),
        "groups": [list(g) for g in GROUPS],
        "items": items,
        "pairs": pairs,
    }
    (out / "set.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")
    hidden = {
        "seed": seed,
        "run": str(run_json),
        "repeats": rep,
        "pairs": key,
        "display_errors": display_errors,
    }
    (out / "key.json").write_text(json.dumps(hidden, ensure_ascii=False, indent=1), "utf-8")
    log(f"задание: {len(pairs)} пар, {len(items)} показов (повторов {n_rep}) → {out}")
    return meta


# --- доставка в сервис ------------------------------------------------------------------------


def pack(folder: Path) -> bytes:
    """tar.gz задания без правды (`key.json`) и отметок."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for p in sorted(folder.rglob("*")):
            rel = p.relative_to(folder).as_posix()
            if p.is_file() and ITEM_FILES.match(rel):
                tf.add(p, arcname=rel)
    return buf.getvalue()


_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)


def unpack(data: bytes, root: Path, name: str) -> Path:
    """Распаковать задание в `root/<name>`; прежние отметки сохраняются."""
    if not NAME.match(name):
        raise ValueError("имя задания: буквы, цифры, - и _")
    root.mkdir(parents=True, exist_ok=True)
    dest = root / name
    tmp = root / f".{name}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        members = [m for m in tf.getmembers() if m.isfile() and ITEM_FILES.match(m.name)]
        tf.extractall(tmp, members=members, filter="data")
    meta = json.loads((tmp / "set.json").read_text(encoding="utf-8"))
    if meta.get("version") != VERSION or not meta.get("items"):
        shutil.rmtree(tmp)
        raise ValueError("set.json не того вида")
    with _locks[str(dest)]:
        if (dest / "labels.json").exists():
            shutil.copyfile(dest / "labels.json", tmp / "labels.json")
        if dest.exists():
            shutil.rmtree(dest)
        tmp.rename(dest)
    return dest


def push(folder: Path, server: str, name: str | None = None) -> str:
    import urllib.request

    name = name or folder.name
    url = server.rstrip("/") + f"/api/labels/{name}"
    req = urllib.request.Request(
        url, data=pack(folder), method="POST", headers={"Content-Type": "application/gzip"}
    )
    with urllib.request.urlopen(req, timeout=300) as r:
        r.read()
    return server.rstrip("/") + f"/label/{name}/"


def pull(folder: Path, server: str, name: str | None = None) -> Path:
    import urllib.request

    name = name or folder.name
    with urllib.request.urlopen(server.rstrip("/") + f"/label/{name}/labels.json") as r:
        data = r.read()
    json.loads(data)
    out = folder / "labels.json"
    out.write_bytes(data)
    return out


# --- отметки ----------------------------------------------------------------------------------


def load_set(folder: Path) -> dict | None:
    p = folder / "set.json"
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def load_labels(folder: Path) -> dict[str, dict]:
    p = folder / "labels.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8")).get("items", {})


def is_done(lab: dict | None) -> bool:
    return bool(lab) and bool(lab.get("classes") or lab.get("none") or lab.get("unclear"))


def save_label(folder: Path, meta: dict, n: int, payload: dict) -> dict:
    """Отметка показа `n`: классы (из классов задания), «бед нет», «не понять», заметка."""
    known = {c["id"] for c in meta["classes"]}
    if not 1 <= n <= len(meta["items"]):
        raise ValueError("нет такого показа")
    classes = payload.get("classes") or []
    if not isinstance(classes, list) or any(c not in known for c in classes):
        raise ValueError("классы не из задания")
    lab = {
        "classes": sorted(set(classes)),
        "none": bool(payload.get("none")) and not classes,
        "unclear": bool(payload.get("unclear")),
        "note": str(payload.get("note") or "")[:NOTE_MAX],
        "pair": meta["items"][n - 1]["pair"],
        "time": _now(),
    }
    with _locks[str(folder)]:
        p = folder / "labels.json"
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"items": {}}
        if lab["classes"] or lab["none"] or lab["unclear"] or lab["note"]:
            data["items"][str(n)] = lab
        else:
            data["items"].pop(str(n), None)
        data["updated"] = lab["time"]
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(p)
    return lab


# --- страницы ---------------------------------------------------------------------------------

E = html.escape

STYLE = """
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.4 system-ui, sans-serif; color: #222; background: #f4f3ef; }
a { color: #06c; }
header { position: sticky; top: 0; z-index: 5; display: flex; align-items: center; gap: .6em;
  padding: .35em .7em; background: #fff; border-bottom: 1px solid #ddd; }
header .nav { font-size: 1.4em; text-decoration: none; padding: 0 .4em; }
header .nav.off { visibility: hidden; }
header progress { flex: 1; min-width: 3em; height: .6em; }
#saved { font-size: .85em; color: #777; min-width: 6.5em; text-align: right; }
#saved.err { color: #c00; font-weight: bold; }
.muted { color: #777; font-size: .9em; }
.pair { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr) 300px;
  height: calc(100vh - 2.6em);
  height: calc(100dvh - 2.6em); }
.pane { overflow: auto; border-right: 1px solid #ddd; position: relative; }
.cap { position: sticky; top: 0; left: 0; z-index: 2; font-size: .8em; color: #666;
  background: #f4f3efe8; padding: .2em .6em; display: flex; gap: .8em; align-items: center; }
.cap button { font: inherit; padding: .1em .6em; }
.pdf img { display: block; width: 100%; background: #fff; }
.pdf.zoom img { width: 220%; max-width: none; }
.book { background: #fdfcf8; }
.place { font: 17px/1.5 Georgia, 'PT Serif', serif; padding: .5em 1em 2em;
  overflow-wrap: break-word; }
.place p { margin: 0; text-indent: 1.5em; }
.place p.subtitle { text-align: center; font-weight: bold; margin: 1em 0; text-indent: 0; }
.place h1, .place h2, .place h3, .place h4, .place h5, .place h6 { line-height: 1.25;
  font-family: inherit; }
.place .title p { text-indent: 0; }
.place .epigraph { margin: 1em 0 1em 30%; font-style: italic; }
.place blockquote { margin: 1em 1.5em; border-left: 3px solid #e0dccf; padding-left: .6em; }
.place .author { text-align: right; font-style: italic; text-indent: 0; }
.place .poem { margin: 1em 1.5em; } .place .stanza { margin-bottom: .8em; }
.place .v { text-indent: 0; }
.place figure { text-align: center; margin: 1em 0; } .place img { max-width: 100%; height: auto; }
.place table { border-collapse: collapse; margin: 1em auto; font-size: .9em; display: block;
  width: fit-content; max-width: 100%; overflow-x: auto; }
.place td, .place th { border: 1px solid #bbb; padding: .2em .5em; vertical-align: top; }
.place a.note { text-decoration: none; } .place a.note sup { font-size: .75em; }
.place .notes { margin-top: 2em; border-top: 1px solid #ccc; font-size: .9em; }
.place .notes h2 { font-size: 1em; }
.place .notes section { margin: .6em 0; } .place .notes .label { font-weight: bold; }
.panel { overflow: auto; padding: .5em .7em 2em; background: #fff; }
.quick { display: flex; gap: .4em; margin-bottom: .4em; }
.quick button { flex: 1; }
.grp h3 { font-size: .8em; color: #666; margin: .7em 0 .25em; font-weight: normal;
  text-transform: uppercase; letter-spacing: .04em; }
.btns { display: flex; flex-wrap: wrap; gap: .35em; }
.panel button { font: inherit; font-size: .9em; padding: .4em .65em; border: 1px solid #bbb;
  border-radius: 1.2em; background: #fafafa; color: #222; cursor: pointer; }
.panel button.on { background: #ffe27a; border-color: #d4a800; }
.panel .quick button.on { background: #bfe5c0; border-color: #3a3; }
.panel .quick button[data-k=unclear].on { background: #ddd; border-color: #888; }
#hint { font-size: .85em; color: #555; background: #f6f5ef; border-radius: .4em;
  padding: .4em .6em; margin: .4em 0; }
#hint:empty { display: none; }
textarea { width: 100%; font: inherit; font-size: .95em; margin-top: .8em; min-height: 3.2em; }
.next { display: block; text-align: center; margin-top: .8em; padding: .7em; font-size: 1.1em;
  background: #36c; color: #fff; border-radius: .5em; text-decoration: none; }
.help { font-size: .85em; color: #666; }
@media (max-width: 900px) {
  .pair { display: block; height: auto; }
  .pane { border: 0; border-bottom: 1px solid #ccc; height: 41vh; height: 41dvh; }
  .place { font-size: 15px; padding: .3em .7em 1.5em; }
  .panel { overflow: visible; padding-bottom: 3em; }
}
"""

SCRIPT = """
const st = {classes: new Set(SAVED.classes || []), none: !!SAVED.none,
  unclear: !!SAVED.unclear, note: SAVED.note || ''};
const saved = document.getElementById('saved'), hint = document.getElementById('hint');
const note = document.getElementById('note');
note.value = st.note;
function show() {
  document.querySelectorAll('button[data-c]').forEach(b =>
    b.classList.toggle('on', st.classes.has(b.dataset.c)));
  document.querySelector('button[data-k=none]').classList.toggle('on', st.none);
  document.querySelector('button[data-k=unclear]').classList.toggle('on', st.unclear);
}
let seq = 0;
async function save() {
  const my = ++seq;
  saved.className = ''; saved.textContent = 'сохраняю…';
  try {
    const r = await fetch(String(ITEM), {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({classes: [...st.classes], none: st.none, unclear: st.unclear,
        note: st.note})});
    if (my !== seq) return;
    if (!r.ok) throw new Error(await r.text());
    saved.textContent = (st.classes.size || st.none || st.unclear) ? 'сохранено ✓' : 'не отмечено';
  } catch (e) {
    if (my !== seq) return;
    saved.className = 'err'; saved.textContent = 'не сохранилось!';
  }
}
document.querySelectorAll('button[data-c]').forEach(b => b.onclick = () => {
  const c = b.dataset.c;
  if (st.classes.has(c)) st.classes.delete(c); else st.classes.add(c);
  st.none = false;
  hint.textContent = b.dataset.name + ': ' + b.title;
  b.closest('.grp').appendChild(hint);
  show(); save();
});
document.querySelector('button[data-k=none]').onclick = () => {
  st.none = !st.none; if (st.none) { st.classes.clear(); st.unclear = false; }
  show(); save();
};
document.querySelector('button[data-k=unclear]').onclick = () => {
  st.unclear = !st.unclear; if (st.unclear) st.none = false;
  show(); save();
};
let timer = 0;
note.oninput = () => { st.note = note.value; clearTimeout(timer); timer = setTimeout(save, 600); };
document.getElementById('zoom').onclick = (e) => {
  const p = document.querySelector('.pdf'); p.classList.toggle('zoom');
  e.target.textContent = p.classList.contains('zoom') ? 'мельче' : 'крупнее';
};
document.getElementById('next').onclick = (e) => {
  if (!(st.classes.size || st.none || st.unclear) &&
      !confirm('Ничего не отмечено. Пропустить эту пару?')) e.preventDefault();
  else if (timer) { clearTimeout(timer); save(); }
};
document.addEventListener('keydown', (e) => {
  if (e.target.tagName === 'TEXTAREA') return;
  const a = e.key === 'ArrowLeft' ? 'prev' : e.key === 'ArrowRight' ? 'next' : null;
  const el = a && document.getElementById(a);
  if (el && el.href) location.href = el.href;
});
show();
"""


def _head(title: str, extra: str = "") -> str:
    return (
        '<!DOCTYPE html>\n<html lang="ru"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{E(title)}</title><style>{STYLE}{extra}</style></head><body>\n"
    )


def page_html(folder: Path, meta: dict, n: int) -> str:
    """Страница показа `n` (с единицы): пара разом и кнопки."""
    items = meta["items"]
    item = items[n - 1]
    pair = meta["pairs"][item["pair"]]
    labels = load_labels(folder)
    done = sum(is_done(labels.get(str(i["n"]))) for i in items)
    total = len(items)
    place = (folder / pair["place"]).read_text(encoding="utf-8")
    prev_ = (
        f'<a class="nav" id="prev" href="{n - 1}">‹</a>' if n > 1 else '<a class="nav off">‹</a>'
    )
    nxt = f"{n + 1}" if n < total else "./"
    groups = []
    for letter, title in meta["groups"]:
        btns = "".join(
            f'<button type="button" data-c="{E(c["id"])}" data-name="{E(c["name"])}"'
            f' title="{E(c["description"])}">{E(c["short"])}</button>'
            for c in meta["classes"]
            if c["group"] == letter
        )
        if btns:
            groups.append(
                f'<div class="grp"><h3>{E(title)}</h3><div class="btns">{btns}</div></div>'
            )
    saved = labels.get(str(n)) or {}
    state = {k: saved.get(k) for k in ("classes", "none", "unclear", "note")}
    # «</» внутри JSON не закроет <script>
    state_js = json.dumps(state, ensure_ascii=False).replace("</", "<\\/")
    return (
        _head(f"Разметка {n} из {total}")
        + f"""<header>{prev_}<span><b>{n}</b> из {total}</span>{_nav_next(nxt)}
<progress value="{done}" max="{total}" title="размечено {done}"></progress>
<span id="saved">{"сохранено ✓" if is_done(saved) else ""}</span>
<a href="./" class="muted" title="все пары">☰</a></header>
<main class="pair">
<section class="pane pdf"><div class="cap">PDF, стр. {pair.get("pdf_page", "")}
<button type="button" id="zoom">крупнее</button></div>
<img src="{E(pair["image"])}" alt="страница PDF"></section>
<section class="pane book"><div class="cap">Книга — то же место</div>
<div class="place">{place}</div></section>
<aside class="panel">
<div class="quick"><button type="button" data-k="none">бед нет</button>
<button type="button" data-k="unclear">не понять</button></div>
<div class="help">Что в книге хуже, чем на странице PDF? Отметьте все беды;
описание — под кнопкой.</div>
{"".join(groups)}
<div id="hint"></div>
<textarea id="note" placeholder="заметка — по желанию"></textarea>
<a class="next" id="next" href="{nxt}">{"Дальше →" if n < total else "К списку"}</a>
</aside></main>
<script>const ITEM = {n}; const SAVED = {state_js};{SCRIPT}</script>
</body></html>
"""
    )


def _nav_next(href: str) -> str:
    return f'<a class="nav" href="{href}">›</a>'


def overview_html(folder: Path, meta: dict) -> str:
    """Список показов задания: что размечено, откуда продолжить."""
    items = meta["items"]
    labels = load_labels(folder)
    done = [is_done(labels.get(str(i["n"]))) for i in items]
    first = next((i["n"] for i, d in zip(items, done, strict=True) if not d), None)
    cells = "".join(
        f'<a href="{i["n"]}" class="cell{" done" if d else ""}">{i["n"]}</a>'
        for i, d in zip(items, done, strict=True)
    )
    go = (
        f'<a class="next" href="{first}">{"Продолжить" if any(done) else "Начать"} с {first}</a>'
        if first
        else "<p><b>Всё размечено.</b> Спасибо! Отметки можно поправить — откройте номер.</p>"
    )
    extra = """
.wrap { max-width: 760px; margin: 0 auto; padding: 1em; }
.cells { display: flex; flex-wrap: wrap; gap: .3em; margin: 1em 0; }
.cell { width: 2.6em; text-align: center; padding: .35em 0; border: 1px solid #bbb;
  border-radius: .4em; text-decoration: none; color: #222; background: #fff; }
.cell.done { background: #bfe5c0; border-color: #3a3; }
"""
    return (
        _head(f"Разметка: {meta['name']}", extra)
        + f"""<div class="wrap"><p><a href="../">← все задания</a></p>
<h1>Разметка: {E(meta["name"])}</h1>
<p>Размечено {sum(done)} из {len(items)}.</p>
{go}
<div class="help"><p>На каждой паре — страница PDF и то же место готовой книги. Отметьте
беды, которые видит читатель книги по сравнению с оригиналом (кнопки сгруппированы; описание
класса — под кнопкой после нажатия), «бед нет» — если всё в порядке, «не понять» — если по
паре не решить. Место книги может начинаться хвостом абзаца с прошлой страницы и кончаться
началом следующей — это нормально. Не беда: другие переносы строк, нет колонтитулов и
номеров страниц, сноски — блоком «Сноски» под местом, формулы и рисунки картинками.
Отметки сохраняются сразу; вернуться и поправить можно в любой момент.</p></div>
<div class="cells">{cells}</div>
<p class="muted"><a href="labels.json">labels.json</a> — отметки</p></div></body></html>
"""
    )


def index_html(root: Path) -> str:
    rows = []
    for d in sorted(root.glob("*/set.json")) if root.exists() else []:
        meta = json.loads(d.read_text(encoding="utf-8"))
        labels = load_labels(d.parent)
        done = sum(is_done(labels.get(str(i["n"]))) for i in meta["items"])
        rows.append(
            f'<li><a href="{E(d.parent.name)}/">{E(meta["name"])}</a> — размечено {done} из'
            f" {len(meta['items'])}</li>"
        )
    body = "<ul>" + "".join(rows) + "</ul>" if rows else "<p>Заданий пока нет.</p>"
    return (
        _head("Разметка", ".wrap { max-width: 760px; margin: 0 auto; padding: 1em; }")
        + f'<div class="wrap"><p><a href="../">← pdf2fb2</a></p><h1>Разметка</h1>{body}</div>'
        + "</body></html>\n"
    )


# --- калибровка ------------------------------------------------------------------------------


def human_truth(meta: dict, labels: dict, key: dict) -> tuple[dict[str, set[str]], dict]:
    """Классы человека по паре (первый показ пары; «не понять» и неразмеченное — мимо) и
    пары повторов: пара → (первая отметка, повторная)."""
    first: dict[str, set[str]] = {}
    twice: dict[str, list[set[str] | None]] = defaultdict(list)
    for it in meta["items"]:
        lab = labels.get(str(it["n"]))
        pk = it["pair"]
        val = None
        if is_done(lab) and not lab.get("unclear"):
            val = set(lab.get("classes") or [])
        twice[pk].append(val)
        if pk not in first and len(twice[pk]) == 1 and val is not None:
            first[pk] = val
    reps = {pk: v for pk, v in twice.items() if len(v) > 1}
    return first, reps


def _sources(k: dict) -> dict[str, set[str] | None]:
    """Мнения источников о паре: None — источник о паре не судит."""
    return {
        "judge": set(k["judge"]),
        "report": set(k["report"]) if k.get("report") is not None else None,
        "mutation": {k["mutation"]} if k.get("mutation") else None,
        "reference": set(k["reference"]) if k.get("reference") is not None else None,
    }


def _r(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def score(meta: dict, labels: dict, key: dict) -> dict:
    """Полнота и точность источников против человека по классам (строго и семьёй), по паре
    «есть беда / нет», повторяемость человека."""
    human, reps = human_truth(meta, labels, key)
    pairs = key["pairs"]
    out: dict = {
        "pairs": len(meta["pairs"]),
        "labeled": len(human),
        "unclear": sum(1 for v in labels.values() if v.get("unclear")),
        "human_classes": dict(Counter(c for v in human.values() for c in v).most_common()),
        "human_clean": sum(1 for v in human.values() if not v),
        "sources": {},
    }
    for src in ("judge", "report", "mutation", "reference"):
        per: dict[str, Counter] = defaultdict(Counter)
        anyc = Counter()
        for pk, h in human.items():
            said = _sources(pairs[pk])[src]
            if said is None:
                continue
            anyc["n"] += 1
            anyc["tp"] += bool(said) and bool(h)
            anyc["claims"] += bool(said)
            anyc["bad"] += bool(h)
            for c in said | h:
                fam = family(c)
                if c in said:
                    per[c]["claims"] += 1
                    per[c]["tp"] += c in h
                    per[c]["tp_family"] += bool(h & fam)
                if c in h:
                    per[c]["pos"] += 1
                    per[c]["hit"] += c in said
                    per[c]["hit_family"] += bool(said & fam)
        out["sources"][src] = {
            "pairs": anyc["n"],
            "any": {
                "precision": _r(anyc["tp"], anyc["claims"]),
                "recall": _r(anyc["tp"], anyc["bad"]),
                "claims": anyc["claims"],
                "bad": anyc["bad"],
            },
            "classes": {
                c: {
                    "pos": v["pos"],
                    "recall": _r(v["hit"], v["pos"]),
                    "recall_family": _r(v["hit_family"], v["pos"]),
                    "claims": v["claims"],
                    "precision": _r(v["tp"], v["claims"]),
                    "precision_family": _r(v["tp_family"], v["claims"]),
                }
                for c, v in sorted(per.items())
            },
        }
    # повторяемость человека
    same = jac = 0.0
    n = 0
    for v in reps.values():
        a, b = v[0], v[1]
        if a is None or b is None:
            continue
        n += 1
        same += a == b
        jac += len(a & b) / len(a | b) if a | b else 1.0
    out["repeat"] = {
        "pairs": n,
        "identical": _r(int(same), n),
        "jaccard": round(jac / n, 3) if n else None,
    }
    return out


def verdicts(result: dict, min_n: int = MIN_N, threshold: float = THRESHOLD) -> dict[str, dict]:
    """Итог по классам судьи: measured (полнота и точность ≥ порога, у человека и у судьи
    не меньше `min_n` пар), unfit (данных хватает, ниже порога), insufficient."""
    out = {}
    for c, v in result["sources"]["judge"]["classes"].items():
        enough = v["pos"] >= min_n and v["claims"] >= min_n
        ok = (v["recall"] or 0) >= threshold and (v["precision"] or 0) >= threshold
        status = ("measured" if ok else "unfit") if enough else "insufficient"
        note = (
            f"разметка человека: полнота {v['recall']} (n={v['pos']}, семьёй"
            f" {v['recall_family']}), точность {v['precision']} (n={v['claims']}, семьёй"
            f" {v['precision_family']})"
        )
        out[c] = {"status": status, "note": note}
    return out


def update_catalog(result: dict, date: str, path: Path | None = None) -> int:
    """Поле `judge` каталога по разметке: статус — по человеку; цифры разметки — в начало
    заметки, прежняя заметка (замер без человека) — после «; без человека: ». Классы без
    данных разметки не трогаются. Возвращает число изменённых классов."""
    from pdf2fb2.defects import CATALOG

    path = path or CATALOG
    vs = verdicts(result)
    lines = path.read_text(encoding="utf-8").splitlines()
    cur = None
    n = 0
    seen_judge: set[str] = set()
    out = []
    for ln in lines:
        m = re.match(r'id = "(\w+)"', ln)
        if m:
            cur = m[1]
        if cur in vs and cur not in seen_judge and ln.startswith("seen = "):
            v = vs[cur]  # судьи в каталоге не было: строка перед «где встречался»
            out.append(
                f'judge = {{ status = "{v["status"]}", note = "{_toml_str(v["note"])}",'
                f' model = "", date = "{date}" }}'
            )
            seen_judge.add(cur)
            n += 1
        if cur in vs and ln.startswith("judge = "):
            seen_judge.add(cur)
            old = re.search(r'note = "((?:[^"\\]|\\.)*)"', ln)
            prev = old[1] if old else ""
            prev = prev.split("; без человека: ", 1)[-1] if prev.startswith("разметка") else prev
            model = re.search(r'model = "([^"]*)"', ln)
            v = vs[cur]
            note = v["note"] + (f"; без человека: {prev}" if prev else "")
            ln = (
                f'judge = {{ status = "{v["status"]}", note = "{_toml_str(note)}",'
                f' model = "{model[1] if model else ""}", date = "{date}" }}'
            )
            n += 1
        out.append(ln)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return n


def _toml_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def render(result: dict) -> str:
    """Итог калибровки текстом."""
    lines = [
        f"пар {result['pairs']}, размечено {result['labeled']}, «не понять» {result['unclear']},"
        f" без бед по человеку {result['human_clean']}",
        "классы человека: " + ", ".join(f"{c} {k}" for c, k in result["human_classes"].items()),
        f"повторяемость человека: пар {result['repeat']['pairs']}, одинаково"
        f" {result['repeat']['identical']}, Жаккар {result['repeat']['jaccard']}",
    ]
    for src, s in result["sources"].items():
        a = s["any"]
        lines.append(
            f"\n{src} (пар {s['pairs']}): «есть беда» точность {a['precision']} (n={a['claims']}),"
            f" полнота {a['recall']} (n={a['bad']})"
        )
        for c, v in s["classes"].items():
            lines.append(
                f"  {c}: полнота {v['recall']} / семьёй {v['recall_family']} (n={v['pos']}),"
                f" точность {v['precision']} / семьёй {v['precision_family']} (n={v['claims']})"
            )
    vs = verdicts(result)
    if vs:
        lines.append(
            "\nсудья по классам: " + ", ".join(f"{c} {v['status']}" for c, v in vs.items())
        )
    return "\n".join(lines)
