"""Карта мест и проверка показа (`placemap`): место страницы — ровно её блоки, части абзацев с
соседних страниц отмечены; проверка ловит смещённое место и не ловит беды конвертера."""

import random
import textwrap

from conftest import PNG

from pdf2fb2.lab import placemap as pm
from pdf2fb2.model.book import Binary, Book, Image, Note, NoteRef, Para, Section, Text, para
from pdf2fb2.output.fb2 import write

_R = random.Random(0)
VOCAB = ["".join(_R.choice("bcdfgklmnprstvz") + _R.choice("aeiou") for _ in range(2 + i % 3))
         for i in range(400)]  # fmt: skip


def lines(*paras: str) -> str:
    """Текст страницы PDF: абзацы строками по ~60 знаков."""
    return "\n".join(ln for p in paras for ln in textwrap.wrap(p, 60))


def sentence(rng: random.Random, n: int) -> str:
    return " ".join(rng.choice(VOCAB) for _ in range(n)) + "."


def paged(seed: int = 1):
    """Книга из 4 абзацев на трёх страницах и текст страниц PDF: абзац B переходит со стр. 1
    на стр. 2, абзац D — со стр. 2 на стр. 3."""
    rng = random.Random(seed)
    a, b1, b2, c, d1, d2, e = (sentence(rng, n) for n in (30, 25, 20, 40, 30, 25, 35))
    book = Book(
        title="Книга",
        lang="en",
        binaries=[Binary("img1.png", "image/png", PNG)],
        sections=[
            Section(
                title=[para("Chapter", "p0000l001")],
                content=[
                    para(a, "p0000l002"),
                    Para([Text(b1 + " " + b2), NoteRef("n1", "1")], ["p0000l003", "p0001l001"]),
                    para(c, "p0001l002"),
                    Image("img1.png", "рисунок", sources=["img:p1:100"]),
                    para(d1 + " " + d2, "p0001l003", "p0002l001"),
                    para(e, "p0002l002"),
                ],
            )
        ],
        notes=[Note("n1", "1", [para("Footnote text of page two.", "p0001l040")])],
    )
    pages = [lines("Chapter", a, b1), lines(b2, c, d1, "12"), lines(d2, e)]
    return book, pages, (a, b1, b2, c, d1, d2, e)


def paged_files(tmp_path):
    """FB2 и PDF книги `paged()`: (fb2, pdf, тексты абзацев)."""
    import pymupdf

    book, pages, parts = paged()
    fb2 = tmp_path / "b.fb2"
    write(book, fb2)
    pdf = tmp_path / "b.pdf"
    with pymupdf.open() as d:
        for t in pages:
            d.new_page().insert_textbox(pymupdf.Rect(50, 50, 550, 800), t, fontsize=9)
        d.save(pdf)
    return fb2, pdf, parts


def test_place_is_exactly_the_page(tmp_path):
    book, pages, (a, b1, b2, c, d1, d2, e) = paged()
    fb2 = tmp_path / "b.fb2"
    write(book, fb2)
    m = pm.build(fb2, pages)
    text = ["".join(m.units[i].el.itertext()) for i in range(len(m.units))]
    place = m.place(2)
    # стр. 2: хвост B, C, начало D; ни A, ни E
    assert [text[i][:20] for i in place] == [b1[:20], c[:20], "", d1[:20]]  # "" — рисунок
    # граница внутри B: стр. 2 начинается с b2; D: стр. 3 — с d2
    start, end = m.split(place[0], 2)
    assert text[place[0]][start:].startswith(b2[:15]) and end is None
    start, end = m.split(place[3], 2)
    assert start == 0 and text[place[3]][end:].startswith(d2[:15])
    assert m.split(place[1], 2) == (0, None)
    # стр. 1: заголовок, A, B (начало — своё, продолжение — следующей страницы)
    p1 = m.place(1)
    assert len(p1) == 3 and m.units[p1[0]].title
    s, e1 = m.split(p1[2], 1)
    assert s == 0 and text[p1[2]][e1:].startswith(b2[:15])


def _check(own, page, pages, notes=(), near_book=None):
    near = [pages[i] for i in (page - 2, page) if 0 <= i < len(pages)]
    if near_book is None:
        near_book = pm._bigrams(pm.toks(" ".join(pages)))
    return pm.check_place(pages[page - 1], near, list(own), list(notes), near_book)


def test_check_catches_shift_not_converter_defects():
    _, pages, (a, b1, b2, c, d1, d2, e) = paged()
    # правильное место стр. 2 (части с соседних страниц вынуты — они приглушены)
    ok = _check([b2, c, d1], 2, pages)
    assert ok.ok and ok.page_recall > 0.9 and ok.place_extra < 0.05
    # смещение: целый абзац прошлой страницы в начале
    bad = _check([a, b2, c, d1], 2, pages)
    assert not bad.ok and "соседних страниц" in bad.reason and bad.foreign
    # абзац, наполовину со стр. 2, без пометки — не чужой блок (порог — о целых абзацах)
    assert _check([b1 + " " + b2, c, d1], 2, pages).ok
    # смещение: место кончилось раньше — D ушёл на следующее место
    bad = _check([b2, c], 2, pages)
    assert not bad.ok and "нет в месте" in bad.reason
    # беды конвертера — не ошибка показа: выпали слова, вставлен текст, которого нигде нет
    rng = random.Random(9)
    lost = " ".join(w for k, w in enumerate(c.split()) if k % 7)
    junk = sentence(rng, 15).upper()
    assert _check([b2, lost, junk, d1], 2, pages).ok
    # потерян целый абзац, которого в книге нет вовсе, — тоже не показ
    book_wo_c = pm._bigrams(pm.toks(" ".join([a, b1, b2, d1, d2, e])))
    assert _check([b2, d1], 2, pages, near_book=book_wo_c).ok


def test_check_needs_page_text():
    r = pm.check_place("", [], ["что угодно"], [], set())
    assert r.ok and not r.checked


def test_junk_at_page_join_shown_on_both_sides(tmp_path):
    """Текст, которого нет в PDF (колонтитул в тексте, вставка мутации), на стыке страниц не
    прячется приглушённым: он свой и для конца страницы, и для начала следующей."""
    book, pages, (a, b1, b2, c, d1, d2, e) = paged()
    junk = "Free download at www example org library"
    sec = book.sections[0]
    d = sec.content[4]
    d.inlines = [Text(d1 + " " + junk + " " + d2)]
    sec.content[5].inlines = [Text(junk + " " + e)]
    fb2 = tmp_path / "b.fb2"
    write(book, fb2)
    m = pm.build(fb2, pages)
    text = ["".join(u.el.itertext()) for u in m.units]
    i_d = next(i for i, t in enumerate(text) if t.startswith(d1[:20]))
    start, end = m.split(i_d, 2)
    assert start == 0 and text[i_d][end:].startswith(d2[:15])  # вставка — на стр. 2
    start, end = m.split(i_d, 3)
    assert text[i_d][start:].startswith(junk)  # и на стр. 3
    # блок E начат вставкой: он и в месте стр. 2 (вставка своя, E приглушён)
    i_e = i_d + 1
    assert i_e in m.place(2)
    start, end = m.split(i_e, 2)
    assert start == 0 and text[i_e][:end].strip() == junk
