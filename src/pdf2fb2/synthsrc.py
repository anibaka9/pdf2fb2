"""Тексты для синтетических PDF (`synth.py`): только общественное достояние.

Русский — Викитека (`action=render`, абзацы `<p>`; страницы `/ДО` — дореформенная
орфография), английский — Gutenberg (plain text). Скачанное лежит в
`~/books/synthetic/_src/<ключ>.json` (список абзацев или строф) и больше не качается:
генератор от сида и этих файлов детерминирован.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path("~/books/synthetic").expanduser()
UA = {"User-Agent": "pdf2fb2-synth/0.1"}

# ключ → (вид, откуда): "ws" — страницы Викитеки, "pg" — номер книги Gutenberg;
# "ws-poem" / "pg-poem" — строфы стихов
SOURCES: dict[str, tuple[str, list]] = {
    "ru-klyuchevsky": (
        "ws",
        [
            "Курс русской истории (Ключевский)/Лекция I",
            "Курс русской истории (Ключевский)/Лекция II",
            "Лекции по русской историографии (Ключевский)",
        ],
    ),
    "ru-karamzin": ("ws", ["Бедная Лиза (Карамзин)"]),
    "ru-do-turgenev": (
        "ws",
        [
            "Хорь и Калиныч (Тургенев)/ДО",
            "Ася (Тургенев)/ДО",
            "Вторая оправдательная записка Н. И. Тургенева (Тургенев)/ДО",
        ],
    ),
    "ru-poems": (
        "ws-poem",
        [
            "Зимнее утро (Пушкин)",
            "Узник (Пушкин)",
            "Анчар (Пушкин)",
            "Пророк (Пушкин)",
            "Утёс (Лермонтов)",
            "Тучи (Лермонтов)",
            "Парус (Лермонтов)",
            "Бородино (Лермонтов)",
        ],
    ),
    "en-liberty": ("pg", [34901]),
    "en-walden": ("pg", [205]),
    "en-gibbon": ("pg", [731]),
    "en-darwin": ("pg", [1228]),
    "en-poems": ("pg-poem", [12145]),
}


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def _clean(s: str) -> str:
    s = re.sub(r"<sup[^>]*>.*?</sup>", "", s, flags=re.S)  # ссылки на примечания
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"\[\d+\]|\[\*\]", "", s)
    s = s.replace("\u2007", " ").replace("\xa0", " ").replace("\u00ad", "")
    return " ".join(s.split())


def ws_paragraphs(title: str, min_words: int = 25) -> list[str]:
    q = urllib.parse.urlencode({"title": title, "action": "render"})
    h = _get(f"https://ru.wikisource.org/w/index.php?{q}")
    h = re.sub(r'<div[^>]*class="[^"]*(reference|ws-noexport)[^"]*".*?</div>', "", h, flags=re.S)
    out = []
    for p in re.findall(r"<p>(.*?)</p>", h, re.S):
        t = _clean(p)
        if len(t.split()) >= min_words and not re.search(r"https?:|©|Викитек", t):
            out.append(t)
    return out


def ws_poems(title: str) -> list[list[str]]:
    q = urllib.parse.urlencode({"title": title, "action": "render"})
    h = _get(f"https://ru.wikisource.org/w/index.php?{q}")
    out = []
    for div in re.findall(r'<div class="poem">(.*?)</div>', h, re.S):
        div = re.sub(r"<br\s*/?>", "\n", div.replace("\n", ""))
        div = re.sub(r"</p>|<p>", "\n\n", div)
        for st in re.split(r"\n\s*\n", div):
            lines = [_clean(x) for x in st.split("\n")]
            lines = [x for x in lines if x and not re.fullmatch(r"[\d\W]+", x)]
            if 3 <= len(lines) <= 12:
                out.append(lines)
    return out


def _pg_body(num: int) -> str:
    t = _get(f"https://www.gutenberg.org/cache/epub/{num}/pg{num}.txt").replace("\r", "")
    a = re.search(r"\*\*\* ?START OF.*?\*\*\*", t)
    b = re.search(r"\*\*\* ?END OF", t)
    return t[a.end() if a else 0 : b.start() if b else len(t)]


def pg_paragraphs(num: int, min_words: int = 40) -> list[str]:
    body = _pg_body(num)
    out = []
    for chunk in re.split(r"\n\s*\n", body):
        lines = chunk.split("\n")
        t = " ".join(x.strip() for x in lines)
        t = re.sub(r"\[[^\]]{0,12}\]", "", t).replace("_", "")
        t = " ".join(t.split())
        if (
            len(t.split()) < min_words
            or t.isupper()
            or re.search(r"https?:|gutenberg|\(return\)", t, re.I)
        ):
            continue
        out.append(t)
    # пропустить предисловия и оглавление: первые 3% абзацев
    return out[len(out) // 33 :]


def pg_poems(num: int) -> list[list[str]]:
    body = _pg_body(num)
    out = []
    for chunk in re.split(r"\n\s*\n", body):
        lines = [x.strip() for x in chunk.split("\n") if x.strip()]
        if 4 <= len(lines) <= 12 and all(8 < len(x) < 52 for x in lines):
            if not any(x.isupper() or re.search(r"\d|\[|_|http", x) for x in lines):
                out.append(lines)
    return out


def fetch(key: str, root: Path = ROOT, log=print) -> list:
    path = root / "_src" / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    kind, refs = SOURCES[key]
    data: list = []
    for ref in refs:
        if kind == "ws":
            data += ws_paragraphs(ref)
        elif kind == "ws-poem":
            data += ws_poems(ref)
        elif kind == "pg":
            data += pg_paragraphs(ref)
        elif kind == "pg-poem":
            data += pg_poems(ref)
        log(f"{key}: {ref} → {len(data)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
    return data
