"""Этап 17, виды блоков (`blocks.py`): группы по оформлению, роли, элементы FB2, проверки."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
from conftest import body_lines
from lxml import etree

from pdf2fb2.build.rules import _plain, build
from pdf2fb2.checks import report as checks
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.llm.client import LLMError, Reply
from pdf2fb2.model.book import Cite, Epigraph, Poem
from pdf2fb2.output.fb2 import write
from pdf2fb2.stages import blocks
from pdf2fb2_lab import blockref

POEM = ["Over the hills and far away", "the wind is singing low", "and nobody hears it"]
ASIDE = [
    "Small print text of the aside box",
    "goes on for several lines here",
    "and ends inside the box itself.",
]


def _pdf(tmp_path: Path) -> Path:
    """Глава с эпиграфом-стихами (отступ, курсив) и врезкой в заливке (Helvetica 8 со
    шапкой жирным), разрезавшей абзац посреди предложения; вторая глава — то же."""
    doc = pymupdf.open()
    for k in range(2):
        pg = doc.new_page(width=420, height=600)
        pg.insert_text((40, 60), f"Chapter {k + 1}", fontsize=16, fontname="tibo")
        y = 90
        for t in POEM:
            pg.insert_text((140, y), t, fontsize=10, fontname="tiit")
            y += 13
        y += 10
        lines = body_lines(k, 6)
        lines[0] = lines[0][0].upper() + lines[0][1:]
        for t in lines:
            pg.insert_text((40, y), t, fontsize=10, fontname="tiro")
            y += 14
        # абзац обрывается посреди предложения, врезка, продолжение со строчной
        pg.insert_text(
            (40, y),
            "and the sentence breaks right before the box with",
            fontsize=10,
            fontname="tiro",
        )
        y += 20
        pg.draw_rect(pymupdf.Rect(36, y - 12, 384, y + 50), color=None, fill=(0.88, 0.96, 0.99))
        pg.insert_text((44, y), f"Aside {k + 1}: Header", fontsize=9, fontname="hebo")
        y += 12
        for t in ASIDE:
            pg.insert_text((44, y), t, fontsize=8, fontname="helv")
            y += 11
        y += 20
        pg.insert_text(
            (40, y), "continued words of the broken sentence here.", fontsize=10, fontname="tiro"
        )
        y += 14
        for t in body_lines(k + 5, 4):
            pg.insert_text((40, y), t[0].upper() + t[1:], fontsize=10, fontname="tiro")
            y += 14
    doc.set_toc([[1, "Chapter 1", 1], [1, "Chapter 2", 2]])
    path = tmp_path / "b.pdf"
    doc.save(path)
    return path


def _roles(groups, pdf):
    """Роли «как у модели»: залитая группа — врезка, курсив с отступом — стихи."""
    res = blocks.Result(called=True)
    for g in groups:
        feats = " ".join(g.features)
        g.role = "врезка" if "заливка" in feats else "стихи" if "отступ" in feats else ""
        if g.role:
            res.roles[g.key] = g.role
    return res


def test_groups_roles_and_fb2(tmp_path):
    pdf = _pdf(tmp_path)
    doc = extract(pdf)
    seen = []

    def classify(groups, p):
        seen.extend(groups)
        return _roles(groups, p)

    built = build(doc, pdf, classify=classify)
    feats = [" ".join(g.features) for g in seen]
    assert any("заливка" in f for f in feats), feats
    assert any("отступ" in f for f in feats), feats
    res = built.blocks
    # стихи между заголовком и прозой — эпиграф; врезка — после склеенного абзаца
    assert res.applied["эпиграф из стихов"] == 2 and res.applied["врезка"] == 2, res.applied
    assert res.joined == 2 and not res.mid_para and not res.borders, res
    for sec in built.book.sections:
        (ep,) = sec.epigraphs
        assert isinstance(ep, Epigraph) and isinstance(ep.poem, Poem)
        assert [_plain(p.inlines) for p in ep.poem.stanzas[0]] == POEM
        kinds = [type(b).__name__ for b in sec.content]
        cite = next(b for b in sec.content if isinstance(b, Cite))
        k = sec.content.index(cite)
        before = _plain(sec.content[k - 1].inlines)
        assert "box with continued words" in before, (kinds, before)
        assert "Header" in _plain(cite.paras[0].inlines)
    report = checks.run(doc, built.book, extra_dropped=built.dropped, structure=built.structure)
    by = {c.name: c for c in report.checks}
    assert by["происхождение"].status == checks.OK, by["происхождение"]
    assert blocks.check(res).status == checks.OK
    # FB2 проходит схему, оценщик видит эпиграф и врезку
    out = tmp_path / "b.fb2"
    write(built.book, out)
    assert checks.check_format(out).status == checks.OK
    ref = tmp_path / "ref.txt"
    ref.write_text(
        "## эпиграф → <epigraph>\nстр. 1: «Over the hills and far away»\n"
        "## врезка → <cite>\nстр. 1: «Aside 1: Header»\n"
        "## обычный → обычный текст\nстр. 1: «continued words of the broken»\n",
        encoding="utf-8",
    )
    sc = blockref.score(out, ref)
    assert sc["hit"] == 2 and sc["examples"] == 2 and sc["false"] == 0, sc
    root = etree.parse(str(out)).getroot()
    assert root.findall(".//{*}epigraph/{*}poem")


def test_without_model_book_is_unchanged_and_warned(tmp_path):
    """Без модели (или при отказе) роли не ставятся: книга как раньше, в отчёте ⚠️."""
    pdf = _pdf(tmp_path)
    doc = extract(pdf)
    plain = build(doc, pdf)
    assert plain.blocks.groups == 2 and not plain.blocks.called and not plain.blocks.applied
    res_none = blocks.classify(None, [object()], pdf, "B", "en", "")
    chk = blocks.check(res_none)
    assert chk.status == checks.WARN and "без модели" in chk.summary

    class Refusing:
        def chat(self, *a, **kw):
            raise LLMError("content filter")

    built = build(doc, pdf, classify=lambda g, p: blocks.classify(Refusing(), g, p, "B", "en", ""))
    assert not built.blocks.called and "не выполнен" in built.blocks.error
    assert blocks.check(built.blocks).status == checks.WARN
    assert not any(isinstance(b, Cite) for s in built.book.sections for b in s.content)


def test_model_roles_are_validated(tmp_path):
    """Роль не из списка и чужая группа отклоняются; подпись «Листинг N» — не врезка;
    рубрика не на полях и эпиграф не под заголовком остаются текстом."""
    g1 = blocks.Group("g1", ("x", 8.0, "", ""), [], head="листинг # #")
    g2 = blocks.Group("g2", ("x", 8.0, "", ""), [])
    g3 = blocks.Group("g3", ("x", 8.0, "", "отступ 20"), [])  # не на полях
    b = blocks.Block("g4", 0, 1, [], ["x"])
    g4 = blocks.Group("g4", ("x", 8.0, "", "отступ 20"), [b])  # не под заголовком
    res = blocks.Result()
    data = {
        "groups": [
            {"group": "g1", "role": "врезка"},
            {"group": "g2", "role": "таблица"},
            {"group": "g9", "role": "врезка"},
            {"group": "g3", "role": "рубрика на полях"},
            {"group": "g4", "role": "эпиграф"},
        ]
    }
    blocks.roles_from(data, [g1, g2, g3, g4], res)
    assert g1.role == g3.role == g4.role == "обычный текст" and g2.role == ""
    assert len(res.rejected) == 5, res.rejected


def test_ask_sends_catalog_with_images(tmp_path):
    pdf = _pdf(tmp_path)
    doc = extract(pdf)
    sent = {}

    class Client:
        def chat(self, stage, prompt, system=None, images=None, **kw):
            sent.update(stage=stage, prompt=prompt, images=images or [])
            return Reply(text=json.dumps({"groups": []}), cost=0.002, cached=False)

    def classify(groups, p):
        return blocks.classify(Client(), groups, p, "Book", "en", "tiro 10")

    built = build(doc, pdf, classify=classify)
    assert sent["stage"] == blocks.STAGE and "g1" in sent["prompt"]
    assert sent["images"], "образцы групп — с картинками страниц"
    assert built.blocks.called and built.blocks.cost == 0.002


def _ln(i: int, text: str, x1: float, x0: float = 60.0):
    from pdf2fb2.model.ir import Line, Span

    return Line(
        f"p0000l{i:03d}",
        0,
        0,
        (x0, 100 + 13 * i, x1, 110 + 13 * i),
        [Span(text, "f", 10, 0, x0, x1, 9)],
    )


def test_verse_like():
    """Стихи — рваный правый край; проза с отступом, одиночная строка и записи указателя —
    не стихи (holdout4: Успенский «Зеллиг Заббетаи 3.65,», обрывки фраз у Dent)."""
    verse = [_ln(0, "Gaudeamus igitur", 160), _ln(1, "Juvenes dum sumus", 175), _ln(2, "Post", 90)]
    prose = [_ln(i, "justified prose line of an indented block", 360) for i in range(3)]
    prose.append(_ln(3, "ends here.", 120))
    index = [_ln(0, "Зеллиг Заббетаи 3.65,", 150), _ln(1, "Зелинский Ф. Ф. 2.14", 140)]
    assert blocks.verse_like(verse)
    assert not blocks.verse_like(prose)
    assert not blocks.verse_like(verse[:1])
    assert not blocks.verse_like(index)
    # слова одной строки PDF отдельными «строками» на одной высоте
    words = [_ln(0, "Александр", 100), _ln(0, "Николаевич", 170, 110)]
    words[1].id = "p0000l001"
    assert not blocks.verse_like(words)


def test_plain_indent_group_is_not_aside():
    """Группа «основной шрифт, только отступ» без рамки, линеек и шапки — не врезка
    («Случай 3. Пусть m = 4.» у «Мат. просвещения»); с шапкой — врезка."""
    g = blocks.Group("g1", ("charter", 11.5, "", "отступ 20"), [])
    g.blocks = [blocks.Block("g1", i, i + 1, [], ["x"]) for i in range(4)]
    g.plain = True
    h = blocks.Group("g2", ("charter", 11.5, "", "отступ 20"), list(g.blocks), plain=True)
    h.head = "пример #"
    res = blocks.Result()
    data = {"groups": [{"group": "g1", "role": "врезка"}, {"group": "g2", "role": "врезка"}]}
    blocks.roles_from(data, [g, h], res)
    assert g.role == "обычный текст" and h.role == "врезка", res.rejected


def test_many_margin_notes_are_rubrics():
    """«Заметка на полях» — редкое примечание; группа из сотен блоков на полях — рубрики
    (Golden Bough, Dent): роль от модели меняется от прогона к прогону, код держит одну."""
    sig = ("times", 8.0, "", "на полях")
    many = blocks.Group("g1", sig, [blocks.Block("g1", i, i + 1, [], ["x"]) for i in range(25)])
    few = blocks.Group("g2", sig, [blocks.Block("g2", i, i + 1, [], ["x"]) for i in range(3)])
    res = blocks.Result()
    data = {
        "groups": [
            {"group": "g1", "role": "заметка на полях"},
            {"group": "g2", "role": "заметка на полях"},
        ]
    }
    blocks.roles_from(data, [many, few], res)
    assert many.role == "рубрика на полях" and few.role == "заметка на полях", res.rejected
