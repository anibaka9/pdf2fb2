"""Сравнение FB2 с эталоном видов блоков (`~/books/samples/blocks/<имя>.txt`).

Эталон — свободный текст по разделам «## вид → элемент FB2», в разделе примеры
«стр. N: «начало…» … «…конец»». Оценщик берёт из каждого раздела элемент (первый тег
`<cite>`, `<epigraph>`, `<poem>`, `<subtitle>` после стрелки; «обычный текст», «уже
обрабатываются», «убрать», «заголовок» — разделы без тега, их не считают) и из примеров —
начала цитат в «ёлочках». Пример засчитан, если его начало стоит в FB2 внутри элемента
нужного вида. Цитаты из разделов «обычный текст» проверяются наоборот: не должны попасть
во врезку, эпиграф или стихи (ложные срабатывания).

Цифры: по каждому элементу — примеров, найдено в книге вообще, найдено в нужном элементе;
`recall` — доля попаданий среди найденных в книге; `false` — сколько примеров «обычного
текста» ушло в блок; `counts` — сколько элементов каждого вида в FB2 всего.
"""

from __future__ import annotations

import re
from pathlib import Path

from lxml import etree

TAGS = ("cite", "epigraph", "poem", "subtitle")
_QUOTE = re.compile(r"«([^«»]{4,})»")
_TAG = re.compile(r"<(cite|epigraph|poem|subtitle)>")
_PLAIN = ("обычный текст", "обычный абзац")
KEY = 18  # знаков нормализованного начала цитаты


def _norm(s: str) -> str:
    return re.sub(r"[^\w]|_", "", s.lower()).replace("ё", "е")


def _key(quote: str) -> str:
    q = re.split(r"…|\.\.\.|\s/\s|-…", quote.strip())[0]
    q = q.lstrip("“”\"'„[•* ")
    k = _norm(q)
    return k[:KEY] if len(k) >= 8 else ""


def parse(path: Path) -> list[dict]:
    """Разделы эталона: вид, элемент (`cite`, … или `text`, или пусто — не оценивается),
    ключи примеров."""
    out: list[dict] = []
    cur: dict | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if line.startswith("##"):
            head = line.lstrip("# ").strip()
            if "→" not in head and cur is not None:
                continue  # продолжение шапки раздела
            kind, _, target = head.partition("→")
            m = _TAG.search(target)
            low = target.lower()
            if m:
                elem = m.group(1)
            elif any(p in low for p in _PLAIN) and "<" not in low:
                elem = "text"
            else:
                elem = ""
            cur = {"kind": kind.strip(), "element": elem, "keys": []}
            out.append(cur)
            continue
        if cur is None or not cur["element"]:
            continue
        if not re.match(r"\s*стр\.", line):
            continue
        for q in _QUOTE.findall(line):
            k = _key(q)
            if k and k not in cur["keys"]:
                cur["keys"].append(k)
    return out


def _texts(fb2: Path) -> tuple[str, dict[str, list[str]]]:
    root = etree.parse(str(fb2)).getroot()
    ns = root.nsmap.get(None)
    pre = f"{{{ns}}}" if ns else ""
    bodies = root.findall(f"{pre}body")
    main = [b for b in bodies if b.get("name") != "notes"]
    whole = _norm(" ".join("".join(b.itertext()) for b in bodies))
    by: dict[str, list[str]] = {t: [] for t in TAGS}
    for b in main:
        for t in TAGS:
            for el in b.iter(f"{pre}{t}"):
                by[t].append(_norm("".join(el.itertext())))
    return whole, by


def score(fb2: Path, ref: Path) -> dict:
    sections = parse(ref)
    whole, by = _texts(fb2)
    blocks = ("cite", "epigraph", "poem")
    per: dict[str, dict] = {}
    hits = found = total = false = plain = 0
    misses: list[str] = []
    for s in sections:
        elem = s["element"]
        if not elem:
            continue
        for k in s["keys"]:
            seen = k in whole
            if elem == "text":
                plain += 1
                if seen and any(k in x for t in blocks for x in by[t]):
                    false += 1
                continue
            row = per.setdefault(elem, {"examples": 0, "found": 0, "hit": 0})
            row["examples"] += 1
            total += 1
            if not seen:
                continue
            row["found"] += 1
            found += 1
            if any(k in x for x in by[elem]):
                row["hit"] += 1
                hits += 1
            else:
                misses.append(f"{elem}: {k}")
    return {
        "reference": ref.name,
        "scored": True,
        "examples": total,
        "found": found,
        "hit": hits,
        "recall": round(hits / found, 4) if found else None,
        "plain": plain,
        "false": false,
        "per": per,
        "counts": {t: len(by[t]) for t in TAGS},
        "misses": misses[:20],
    }
