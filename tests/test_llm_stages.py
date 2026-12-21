"""Этапы с моделью (профиль, вычитка) на поддельном клиенте: решения применяет код."""

import json
import re
from collections import Counter

from pdf2fb2.book import Book, Section, para
from pdf2fb2.checks import _inline_text
from pdf2fb2.extract import extract
from pdf2fb2.llm import Reply
from pdf2fb2.profile import apply_profile, make_profile
from pdf2fb2.proofread import proofread


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.prompts: list[str] = []

    def chat(self, stage, prompt, system=None, **kw):
        self.prompts.append(prompt)
        data = self.answer(stage, prompt)
        return Reply(text=json.dumps(data, ensure_ascii=False), cost=0.001, cached=False)


def texts(sec: Section) -> list[str]:
    return [_inline_text(p.inlines) for p in sec.content]


def test_proofread_merges_and_hyphens():
    sec = Section(
        content=[
            para("The rule says that", "p1"),
            para("continued lowercase.", "p2"),
            para("Broken before a name", "p3"),
            para("Smith wrote this.", "p4"),
            para("Another broken", "p5"),
            para("New paragraph here.", "p6"),
            para("A well known fact about wellknown things.", "p7"),
        ]
    )
    book = Book(title="t", lang="en", sections=[sec])

    def answer(stage, prompt):
        if "merge" in prompt:
            ids = [int(x) for x in re.findall(r"Вопрос (\d+):", prompt)]
            # первый вопрос — «Smith» (склеить), второй — новый абзац
            return {"answers": [{"id": ids[0], "merge": True}, {"id": ids[1], "merge": False}]}
        return {"answers": [{"id": 0, "hyphen": True}]}

    client = FakeClient(answer)
    res = proofread(book, Counter({("well", "known"): 1}), client)
    assert texts(sec) == [
        "The rule says that continued lowercase.",
        "Broken before a name Smith wrote this.",
        "Another broken",
        "New paragraph here.",
        "A well known fact about well-known things.",
    ]
    assert res.stats["merge_auto"] == 1
    assert res.stats["merge_llm"] == 1
    assert res.stats["merge_llm_no"] == 1
    assert res.stats["hyphen_restored"] == 1
    # склеенный абзац хранит происхождение обеих частей
    assert sec.content[1].sources == ["p3", "p4"]


def test_proofread_without_client_only_auto():
    sec = Section(content=[para("a broken", "p1"), para("tail.", "p2"), para("X", "p3")])
    book = Book(title="t", lang="en", sections=[sec])
    res = proofread(book, Counter(), None)
    assert texts(sec) == ["a broken tail.", "X"]
    assert res.cost == 0


def test_profile_grounded(notes_pdf):
    doc = extract(notes_pdf)

    def answer(stage, prompt):
        return {
            "title": "Chapter One",  # есть в тексте
            "authors": [{"first": "Ivan", "last": "Inventedov"}],  # выдумка
            "year": "1999",  # нет в тексте
            "genre": "sci_history",
            "annotation": "Completely fabricated summary of nonexistent things.",
        }

    prof = make_profile(doc, FakeClient(answer))
    assert prof.title == "Chapter One"
    assert prof.authors == []
    assert prof.year is None
    assert prof.genre == "sci_history"
    assert prof.annotation is None
    assert len(prof.rejected) == 2
    book = Book(title="x", lang="en")
    apply_profile(book, prof)
    assert book.title == "Chapter One"
    assert book.genres == ["sci_history"]
    assert book.authors[0].nickname  # авторы по умолчанию не тронуты


def test_profile_bad_json(notes_pdf):
    doc = extract(notes_pdf)

    class Broken(FakeClient):
        def chat(self, stage, prompt, system=None, **kw):
            return Reply(text="not json", cost=0.0, cached=False)

    prof = make_profile(doc, Broken(None))
    assert prof.title is None and prof.rejected


def test_images_lifted_out_of_paragraph():
    from pdf2fb2.book import Image

    fig, form = Image("f.png", sources=["f"]), Image("m.png", sources=["m"], formula=True)
    sec = Section(
        content=[
            para("the paragraph goes on to the next pa-", "a"),
            fig,
            para("ge and ends here.", "b"),
            para("We get", "c"),
            form,
            para("where x is small.", "d"),
        ]
    )
    book = Book(title="t", lang="en", sections=[sec])
    res = proofread(book, Counter(), None)
    assert res.stats["images_lifted"] == 1
    kinds = [type(b).__name__ for b in sec.content]
    assert kinds == ["Para", "Image", "Para", "Image", "Para"]
    assert texts(Section(content=[sec.content[0]])) == [
        "the paragraph goes on to the next page and ends here."
    ]
    # формула между «We get» и «where…» стоит на месте
    assert sec.content[3] is form
