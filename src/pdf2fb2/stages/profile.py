"""Профиль книги: один вызов модели на книгу — метаданные (название, авторы, год, жанр,
аннотация) по метаданным PDF, оглавлению и первым страницам.

Модель может выдумать — поэтому всё, что она вернула, сверяется с текстом книги: фамилия
автора и значимые слова названия должны встречаться на первых страницах (или в метаданных
PDF / имени файла), иначе значение отбрасывается и остаётся то, что извлёк код.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from pdf2fb2.llm.client import BudgetExceeded, Client, LLMError
from pdf2fb2.model.book import Author, Book, Para, Text
from pdf2fb2.model.ir import BODY, Doc
from pdf2fb2.text import words

# жанры FB2 (подмножество, что встречается в наших книгах)
GENRES = {
    "sci_history": "история",
    "sci_politics": "политика, политология",
    "sci_philosophy": "философия",
    "sci_culture": "культурология, антропология",
    "economics": "экономика",
    "psy_generic": "психология",
    "sci_math": "математика",
    "sci_phys": "физика",
    "sci_chem": "химия",
    "sci_biology": "биология",
    "sci_medicine": "медицина",
    "sci_linguistic": "лингвистика",
    "sci_tech": "техника",
    "comp_programming": "программирование",
    "comp_hard": "компьютерное железо, архитектура",
    "comp_soft": "программы, ИИ, машинное обучение",
    "science": "прочая научная литература",
    "sci_juris": "право",
    "sci_religion": "религиоведение",
    "nonf_biography": "биографии и мемуары",
    "ref_guide": "справочники, руководства",
    "prose_classic": "классическая проза",
    "prose_rus_classic": "русская классическая проза",
    "prose_history": "историческая проза",
    "nonfiction": "прочая документальная литература",
}

PROMPT = """По данным из PDF определи метаданные книги или статьи для FB2.
Бери только то, что написано в данных: ничего не выдумывай; если чего-то нет — null.

Верни JSON:
{{"title": "название как на титуле, без авторов и выходных данных",
 "authors": [{{"first": "...", "middle": "...", "last": "..."}}],  // авторы или редакторы
 "year": "год издания или null",
 "genre": "один код из списка",
 "annotation": "аннотация, если она есть в тексте (дословно, до 600 знаков), иначе null"}}

Коды жанров: {genres}

Имя файла: {name}
Метаданные PDF: {meta}
Язык (по тексту): {lang}
Оглавление (начало): {toc}

Текст первых страниц:
{text}"""


@dataclass
class Profile:
    title: str | None = None
    authors: list[Author] = field(default_factory=list)
    year: str | None = None
    genre: str | None = None
    annotation: str | None = None
    rejected: list[str] = field(default_factory=list)
    cost: float = 0.0


def _first_text(doc: Doc, chars: int = 6000) -> str:
    out: list[str] = []
    n = 0
    for ln in doc.lines:
        if ln.role != BODY:
            continue
        t = ln.text.strip()
        if t:
            out.append(t)
            n += len(t)
        if n > chars:
            break
    return "\n".join(out)


def make_profile(doc: Doc, client: Client) -> Profile:
    text = _first_text(doc)
    toc = "; ".join(t.title for t in doc.toc[:40]) or "нет"
    meta = {k: v for k, v in doc.meta.items() if v and k in ("title", "author", "subject")}
    prompt = PROMPT.format(
        genres=", ".join(f"{k} ({v})" for k, v in GENRES.items()),
        name=Path(doc.source).name,
        meta=json.dumps(meta, ensure_ascii=False),
        lang=doc.stats.get("lang"),
        toc=toc,
        text=text,
    )
    prof = Profile()
    try:
        r = client.chat("profile", prompt)
        prof.cost = r.cost
        data = r.json()
    except BudgetExceeded:
        raise
    except (LLMError, ValueError) as e:
        prof.rejected.append(f"профиль не получен: {e}")
        return prof
    if not isinstance(data, dict):
        prof.rejected.append("профиль: ответ не объект")
        return prof
    # сверка с источником: слова первых страниц + метаданные + имя файла
    source = set(words(text + " " + " ".join(meta.values()) + " " + Path(doc.source).stem))

    def grounded(s: str, need: float = 0.7, short: bool = False) -> bool:
        ws = [w for w in words(s) if short or len(w) > 2]
        return bool(ws) and sum(w in source for w in ws) / len(ws) >= need

    title = data.get("title")
    if isinstance(title, str) and title.strip():
        if grounded(title):
            prof.title = title.strip()
        else:
            prof.rejected.append(f"название не найдено в тексте: «{title}»")
    for a in data.get("authors") or []:
        if not isinstance(a, dict) or not a.get("last"):
            continue
        last = str(a["last"]).strip()
        if grounded(last, 1.0, short=True):
            prof.authors.append(
                Author(
                    first_name=str(a.get("first") or "").strip(),
                    middle_name=str(a.get("middle") or "").strip(),
                    last_name=last,
                )
            )
        else:
            prof.rejected.append(f"автор не найден в тексте: {last}")
    year = data.get("year")
    if year and re.fullmatch(r"1[5-9]\d\d|20\d\d", str(year).strip()):
        if str(year).strip() in text or str(year).strip() in json.dumps(meta):
            prof.year = str(year).strip()
    genre = data.get("genre")
    if genre in GENRES:
        prof.genre = genre
    ann = data.get("annotation")
    if isinstance(ann, str) and ann.strip():
        # аннотация — дословно из текста: почти все её слова есть на первых страницах
        if grounded(ann, 0.9):
            prof.annotation = ann.strip()
        else:
            prof.rejected.append("аннотация не дословная — отброшена")
    return prof


def apply_profile(book: Book, prof: Profile) -> None:
    if prof.title:
        book.title = prof.title
    if prof.authors:
        book.authors = prof.authors
    if prof.year:
        book.date = prof.year
    if prof.genre:
        book.genres = [prof.genre]
    if prof.annotation:
        book.annotation = [Para([Text(prof.annotation)])]
