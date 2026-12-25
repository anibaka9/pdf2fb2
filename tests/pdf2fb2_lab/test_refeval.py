"""Справочный набор: эталон из AST pandoc (`refgold.py`) и метрики по нему (`refeval.py`)
на синтетике — pandoc для тестов не нужен."""

from __future__ import annotations

import json

import pytest

from pdf2fb2.model.book import Book, Note, NoteRef, Para, Section, Text, para
from pdf2fb2.output.fb2 import write
from pdf2fb2_lab import bench, refeval, refgold


def S(text: str) -> list[dict]:
    """Строка → инлайны pandoc."""
    out: list[dict] = []
    for k, w in enumerate(text.split(" ")):
        if k:
            out.append({"t": "Space"})
        out.append({"t": "Str", "c": w})
    return out


def P(text: str, *extra) -> dict:
    return {"t": "Para", "c": S(text) + list(extra)}


def H(level: int, text: str) -> dict:
    return {"t": "Header", "c": [level, ["", [], []], S(text)]}


def link(ident: str, href: str, text: str) -> dict:
    return {"t": "Link", "c": [[ident, [], []], S(text), ["#" + href, ""]]}


# --- эталон -----------------------------------------------------------------------------


def test_html_notes_by_mutual_links_and_gutenberg_boilerplate():
    ast = {
        "blocks": [
            P("The Project Gutenberg EBook of Proba"),
            P("*** START OF THIS PROJECT GUTENBERG EBOOK PROBA ***"),
            H(2, "Chapter One"),
            P("First paragraph with a note", link("r1", "n1", "[1]"), {"t": "Str", "c": "."}),
            {
                "t": "Para",
                "c": [
                    {"t": "Str", "c": "Line"},
                    {"t": "Space"},
                    {"t": "Str", "c": "one"},
                    {"t": "LineBreak"},
                    {"t": "Str", "c": "Line"},
                    {"t": "Space"},
                    {"t": "Str", "c": "two"},
                ],
            },
            {
                "t": "Para",
                "c": [
                    {"t": "Span", "c": [["", ["pagenum"], []], S("[Pg 5]")]},
                    {"t": "Str", "c": "Body"},
                    {"t": "Space"},
                    {"t": "Math", "c": [{"t": "InlineMath"}, "x^2"]},
                    {"t": "Space"},
                    {"t": "Str", "c": "text."},
                ],
            },
            {
                "t": "DefinitionList",
                "c": [[[link("n1", "r1", "1.")], [[P("The note text.")]]]],
            },
            P("*** END OF THIS PROJECT GUTENBERG EBOOK PROBA ***"),
            P("License text."),
        ]
    }
    g = refgold.from_ast(ast)
    kinds = [(b["k"], b["text"], bool(b.get("opt"))) for b in g["blocks"]]
    assert kinds[0][2] and kinds[1][2]  # шапка — служебная
    assert ("h", "Chapter One", False) in kinds
    assert ("p", "First paragraph with a note.", False) in kinds
    assert ("v", "Line one", False) in kinds and ("v", "Line two", False) in kinds
    assert ("p", "Body text.", False) in kinds  # номер страницы и формула — пропуск
    assert kinds[-1][2] and kinds[-2][2]  # лицензия — служебная
    assert g["math"] == 1
    (note,) = g["notes"]
    assert note["text"] == "The note text."
    blk = g["blocks"][note["block"]]
    assert blk["text"][: note["offset"]] == "First paragraph with a note"


def test_latex_note_and_meta_front():
    ast = {
        "meta": {
            "title": {"t": "MetaInlines", "c": S("A Paper")},
            "author": {"t": "MetaList", "c": [{"t": "MetaInlines", "c": S("Ann Author")}]},
            "abstract": {"t": "MetaBlocks", "c": [P("We study things.")]},
        },
        "blocks": [
            H(1, "Introduction"),
            P("Text here", {"t": "Note", "c": [P("A footnote.")]}, {"t": "Str", "c": "."}),
            {"t": "BlockQuote", "c": [P("Quoted words.")]},
        ],
    }
    g = refgold.from_ast(ast, meta_front=True)
    assert [b["k"] for b in g["blocks"]] == ["h", "p", "p", "h", "p", "q"]
    assert g["blocks"][0]["text"] == "A Paper"
    assert g["notes"] == [{"text": "A footnote.", "block": 4, "offset": len("Text here")}]


# --- метрики ----------------------------------------------------------------------------


def test_tokens_normalize_old_orthography_and_drop_numbers():
    assert refeval.toks("Договоръ 1710 году, Апрѣля 8. стра- ницу a") == [
        "договор",
        "году",
        "апреля",
        "страницу",
    ]
    assert refeval.toks("Præfatio") == ["praefatio"]


def test_align_handles_insertions_and_moves():
    a = "one two three four five six seven eight nine ten".split()
    b = "header one two three four five six seven eight nine ten".split()
    pairs = refeval.align(a, b)
    assert [i for i, _ in pairs] == list(range(10))
    assert all(j == i + 1 for i, j in pairs)


def test_missing_split_by_pdf_layer():
    # пропущено 6 слов: три есть в слое PDF (потерял конвейер), три — нет (расхождение эталона)
    g = refeval.Side("aa bb cc dd ee ff gg hh ii jj kk ll".split(), {0}, [False] * 12)
    book = "aa bb cc gg hh ii".split()
    pairs = refeval.align(g.tokens, book, n=2)
    layer = "aa bb cc dd ee ff gg hh ii".split()
    assert refeval.missing_in_layer(g, pairs, layer) == {
        "missing_layer": 0.25,
        "missing_nolayer": 0.25,
    }


GOLD = {
    "slice": "test",
    "blocks": [
        {"k": "h", "level": 1, "text": "Chapter One"},
        {"k": "p", "text": "The first paragraph has quite a few words in it today."},
        {"k": "p", "text": "Second paragraph also speaks about many different things here."},
        {"k": "h", "level": 1, "text": "Chapter Two"},
        {"k": "p", "text": "Third paragraph closes the book with a final remark."},
    ],
    "notes": [
        {"text": "A small note about words.", "block": 1, "offset": len("The first paragraph")}
    ],
}


def _book(tmp_path, paras: list[list], note: bool = True, header: bool = False):
    def sec(title, ps):
        content = []
        for k, p in enumerate(ps):
            content.append(Para(p, [f"p{k}"]))
            if header:
                content.append(para("Running Head Of Book", "pX"))
        return Section(title=[para(title, "t")], content=content)

    book = Book(
        title="Proba",
        lang="en",
        sections=[sec("Chapter One", paras[:-1]), sec("Chapter Two", paras[-1:])],
        notes=[Note("n1", "1", [para("A small note about words.", "n")])] if note else [],
    )
    path = tmp_path / "book.fb2"
    write(book, path)
    return path


GOOD = [
    [
        Text("The first paragraph"),
        NoteRef("n1", "1"),
        Text(" has quite a few words in it today."),
    ],
    [Text("Second paragraph also speaks about many different things here.")],
    [Text("Third paragraph closes the book with a final remark.")],
]


def test_perfect_book(tmp_path):
    r = refeval.evaluate(_book(tmp_path, GOOD), GOLD)
    assert r["text_dist"] == 0 and r["missing"] == 0 and r["extra"] == 0
    assert r["para_f1"] == 1.0
    assert r["head_recall"] == 1.0 and r["head_precision"] == 1.0
    assert r["notes_f1"] == 1.0


def test_broken_paragraph_and_running_heads(tmp_path):
    broken = [
        [Text("The first paragraph"), NoteRef("n1", "1"), Text(" has quite a few")],
        [Text("words in it today.")],
        GOOD[1],
        GOOD[2],
    ]
    r = refeval.evaluate(_book(tmp_path, broken, header=True), GOLD)
    assert r["para_broken"] == 1 and r["para_precision"] < 1.0
    assert r["extra"] > 0 and r["service"] > 0  # колонтитул повторяется
    assert r["missing"] == 0


def test_glued_paragraphs_and_lost_note(tmp_path):
    glued = [
        [
            Text(
                "The first paragraph has quite a few words in it today. "
                "Second paragraph also speaks about many different things here."
            )
        ],
        GOOD[2],
    ]
    r = refeval.evaluate(_book(tmp_path, glued, note=False), GOLD)
    assert r["para_glued"] == 1 and r["para_recall"] < 1.0
    assert r["notes_recall"] == 0.0


def test_bench_scorer_finds_json_gold(tmp_path):
    (tmp_path / "gold").mkdir()
    ref = tmp_path / "gold" / "book.json"
    ref.write_text(json.dumps(GOLD), encoding="utf-8")
    assert bench.find_reference(tmp_path / "gold", "book", bench.SUFFIX["gold"]) == ref
    fb2 = _book(tmp_path, GOOD)
    sc = bench.SCORERS["gold"](fb2, ref)
    assert sc["scored"] and sc["para_f1"] == 1.0
    result = {"books": [{"name": "book", "gold": sc, "ref_text_dist": 0.0}]}
    assert "test" in bench.slices(result)
    assert "0.0%" in bench._ref_cell({"ref_text_dist": 0.0, "ref_para_f1": 1.0})


@pytest.mark.parametrize("missing", [True])
def test_by_slice_averages(missing):
    rows = [
        {"scored": True, "slice": "a", "text_dist": 0.1, "para_f1": 0.8},
        {"scored": True, "slice": "a", "text_dist": 0.3, "para_f1": None},
        {"scored": True, "slice": "b", "text_dist": 0.0},
    ]
    s = refeval.by_slice(rows)
    assert s["a"]["text_dist"] == pytest.approx(0.2)
    assert s["a"]["para_f1"] == 0.8
    assert s["все"]["books"] == 3


def test_bibliography_marker_and_stacked_headings():
    ast = {
        "blocks": [
            H(2, "CHAPTER I"),
            H(2, "FED UP"),
            P("Body of the chapter goes here."),
            H(2, "Introduction"),
            H(3, "First subsection"),
            P("More words."),
            {"t": "Div", "c": [["", ["thebibliography"], []], [P("Smith, A. A book.")]]},
        ]
    }
    g = refgold.from_ast(ast)
    assert refeval.has_biblio(g)
    _, _, heads = refeval.gold_side(g)
    assert heads == [(2, "CHAPTER I / FED UP"), (2, "Introduction"), (3, "First subsection")]


def test_notes_f1_zero_when_book_has_no_notes():
    gnotes = [{"tokens": ["сноска", "текст"], "anchor": 0}]
    out = refeval.note_metrics(gnotes, [], [(0, 0)])
    assert out["notes_f1"] == 0.0 and out["notes_recall"] == 0.0
