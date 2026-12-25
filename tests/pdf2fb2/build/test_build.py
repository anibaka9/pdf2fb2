import pymupdf

from pdf2fb2.build.rules import build
from pdf2fb2.checks import report as checks
from pdf2fb2.extract.textlayer import extract
from pdf2fb2.model.book import NoteRef, Para, Section, Styled, inline_text
from pdf2fb2.output.fb2 import validate, write


def paras(sec: Section) -> list[str]:
    return [inline_text(p.inlines) for p in sec.content if isinstance(p, Para)]


def refs(p: Para) -> list[NoteRef]:
    return [x for x in p.inlines if isinstance(x, NoteRef)]


def test_structure_notes_and_checks(notes_pdf, tmp_path):
    doc = extract(notes_pdf)
    built = build(doc, notes_pdf)
    book = built.book
    titles = [inline_text(s.title[0].inlines) for s in book.sections]
    assert titles == ["Chapter One", "Chapter Two"]
    ch1 = paras(book.sections[0])
    # абзац через границу страницы, перенос «con-|tinues» склеен
    assert any("line continues on the next page and then stops." in p for p in ch1), ch1
    assert len(ch1) == 3, ch1
    p1, p2, p3 = (b for b in book.sections[0].content if isinstance(b, Para))
    # сноска внизу стр. 1 — по маркеру «1»; «2» на той же странице без сноски — степень
    assert [r.label for r in refs(p1)] == ["1"]
    assert any(isinstance(x, Styled) and x.style == "sup" for x in p2.inlines)
    # концевое примечание: «1» на стр. 2 -> блок NOTES; заголовок блока выброшен с причиной
    assert [r.label for r in refs(p3)] == ["1"]
    assert sorted(n.label for n in book.notes) == ["1", "1"]
    assert "заголовок блока примечаний" in built.dropped.values()
    out = tmp_path / "x.fb2"
    write(book, out)
    assert validate(out) == []
    report = checks.run(doc, book, fb2_path=out, extra_dropped=built.dropped)
    assert report.status == checks.OK, report.markdown()


def test_naive_samples_book_is_complete(book_pdf):
    doc = extract(book_pdf)
    built = build(doc, book_pdf)
    report = checks.run(doc, built.book, extra_dropped=built.dropped)
    prov = next(c for c in report.checks if c.name == "происхождение")
    assert prov.status == checks.OK, report.markdown()
    assert report.metrics["coverage"] == 1.0


def test_two_columns(twocol_pdf):
    doc = extract(twocol_pdf)
    book = build(doc, twocol_pdf).book
    texts = [t for s in book.sections for t in paras(s)]
    starts = [
        t.split()[t.split().index(next(w for w in t.split() if w.startswith("Para")))]
        for t in texts
    ]
    # 4 абзаца по тексту, Para01 продолжается в правой колонке (Para10 — его продолжение)
    assert len(texts) == 3, texts
    assert starts == ["Para00", "Para01", "Para11"], texts
    assert "goes on" in texts[1] and "Para10" in texts[1]


def test_text_over_page_image_is_text(tmp_path):
    """Скан статьи со скрытым текстовым слоем мельче основного кегля: картинка страницы —
    фон, текст — абзацы, а не «подписи рисунка»."""
    from conftest import body_lines

    doc = pymupdf.open()
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 100, 140), False)
    pix.set_rect(pix.irect, (230,))
    for i in range(8):
        pg = doc.new_page(width=420, height=600)
        size = 10
        if i in (4, 5):
            pg.insert_image(pymupdf.Rect(30, 60, 390, 560), pixmap=pix)
            size = 9
        y = 80
        for t in body_lines(i, 20):
            pg.insert_text((40, y), t, fontsize=size, fontname="tiro")
            y += 14
        pg.insert_text((200, 580), str(i + 1), fontsize=9, fontname="tiro")
    path = tmp_path / "bg.pdf"
    doc.save(path)
    ir = extract(path)
    built = build(ir, path)
    text = " ".join(t for s in built.book.sections for t in paras(s))
    assert "4.10" in text and "5.10" in text, text[-500:]
    assert built.stats.get("figures", 0) == 0


def test_footnote_marker_in_heading_is_linked(tmp_path):
    """Метка сноски в заголовке («Chapter One¹») — ссылка на сноску, а не цифра в тексте
    заголовка: иначе сноска остаётся без ссылки (так теряла их Mathematica, этап 17)."""
    import pymupdf
    from conftest import line

    from pdf2fb2.build.rules import build
    from pdf2fb2.extract.textlayer import extract
    from pdf2fb2.model.book import NoteRef

    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Chapter One", fontsize=16, fontname="tibo")
    pg.insert_text((40 + pymupdf.get_text_length("Chapter One", "tibo", 16), 54), "1", fontsize=8)
    y = line(pg, 100, [("The first paragraph starts here and it goes on", 10, 0)], x=52)
    line(pg, y, [("to the end of the page.", 10, 0)], justify=False)
    line(pg, 540, [("1", 6, 4), (" A note on the chapter title.", 8, 0)], justify=False, size=8)
    doc.set_toc([[1, "Chapter One", 1]])
    pdf = tmp_path / "h.pdf"
    doc.save(pdf)
    built = build(extract(pdf), pdf)
    (sec,) = built.book.sections
    refs = [x for p in sec.title for x in p.inlines if isinstance(x, NoteRef)]
    assert len(refs) == 1 and built.book.notes, (sec.title, built.book.notes)


def test_footnote_label_on_its_own_line(tmp_path):
    """Метка сноски набрана отдельной строкой левее текста сноски (Успенский: «2» на x=42,
    текст на x=58): метка и строка справа — одна сноска, а не абзацы посреди книги."""
    from conftest import line

    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Chapter One", fontsize=16, fontname="tibo")
    y = line(pg, 100, [("The first paragraph mentions a newspaper", 10, 0), ("1", 6, 4)], x=52)
    y = line(pg, y, [("and then a mutiny", 10, 0), ("2", 6, 4), (" which ended badly", 10, 0)])
    line(pg, y, [("for everyone involved.", 10, 0)], justify=False)
    for i, (lab, txt) in enumerate([("1", "Izvestia of the Odessa committee."), ("2", "12 May.")]):
        yy = 520 + i * 22
        pg.insert_text((40, yy - 2), lab, fontsize=6, fontname="tiro")
        pg.insert_text((56, yy), txt, fontsize=8, fontname="tiro")
    doc.set_toc([[1, "Chapter One", 1]])
    pdf = tmp_path / "n.pdf"
    doc.save(pdf)
    ir = extract(pdf)
    built = build(ir, pdf)
    notes = {n.label: inline_text(n.content[0].inlines).strip() for n in built.book.notes}
    assert notes == {"1": "Izvestia of the Odessa committee.", "2": "12 May."}, notes
    report = checks.run(ir, built.book, extra_dropped=built.dropped)
    assert status_of(report, "сноски") == checks.OK, report.markdown()


def status_of(report, name):
    return next(c for c in report.checks if c.name == name).status


def test_page_marks_on_margin_do_not_break_paragraphs(tmp_path):
    """Номер страницы оригинала на полях («[241]», книги Gutenberg из HTML) стоит между
    строк абзаца мелким кеглем: выбрасывается с причиной, абзац склеивается."""
    from conftest import line

    doc = pymupdf.open()
    for i in range(6):
        pg = doc.new_page(width=420, height=600)
        y = line(pg, 80, [(f"Paragraph {i} begins with a red line and goes", 10, 0)], x=52)
        y = line(pg, y, [("on and on through the page with the young ladies of", 10, 0)])
        pg.insert_text((12, y - 12), f"[{i + 10}]", fontsize=7, fontname="tiro")
        line(pg, y, [("prepossessing appearance and good manners.", 10, 0)], justify=False)
    pdf = tmp_path / "m.pdf"
    doc.save(pdf)
    ir = extract(pdf)
    built = build(ir, pdf)
    texts = [t for s in built.book.sections for t in paras(s)]
    assert len(texts) == 6, texts
    assert all("ladies of prepossessing" in t for t in texts), texts
    assert list(built.dropped.values()).count("метка страницы оригинала") == 6
    report = checks.run(ir, built.book, extra_dropped=built.dropped)
    assert status_of(report, "происхождение") == checks.OK, report.markdown()


def test_margin_mark_moved_out_of_paragraph(tmp_path):
    """Помета на полях («M. N.» у Berkeley) мелким кеглем между строк абзаца: абзац
    склеивается, помета встаёт после него — и без модели (роль группы не названа)."""
    from conftest import line

    doc = pymupdf.open()
    for i in range(5):
        pg = doc.new_page(width=420, height=600)
        y = line(pg, 80, [(f"Reasoning {i} there may be about things or ideas", 10, 0)], x=52)
        y = line(pg, y, [("or about actions and about many other things too;", 10, 0)])
        pg.insert_text((404, y - 12), "M. N.", fontsize=6, fontname="tiro")
        line(pg, y, [("but demonstration can be only verbal.", 10, 0)], justify=False)
    pdf = tmp_path / "g.pdf"
    doc.save(pdf)
    ir = extract(pdf)
    built = build(ir, pdf)
    texts = [t.strip() for s in built.book.sections for t in paras(s)]
    assert texts[:2] == [texts[0], "M. N."], texts
    assert "things too; but demonstration" in texts[0], texts
    assert built.blocks.applied["помета на полях вынесена из абзаца"] == 5


def test_subscript_is_sub_not_sup(tmp_path):
    """Мелкая цифра ниже строки — индекс («PSL₂», «log₂»): `sub`, а не `sup` — иначе проверка
    «сноски» примет её за метку нераспознанной сноски."""
    from conftest import line

    from pdf2fb2.model.book import Styled

    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    line(
        pg,
        80,
        [
            ("the group PSL", 10, 0),
            ("2", 6, -2),
            (" acts and Kommunist", 10, 0),
            ("1", 6, 4),
            (" was published", 10, 0),
        ],
        justify=False,
    )
    pdf = tmp_path / "s.pdf"
    doc.save(pdf)
    ir = extract(pdf)
    built = build(ir, pdf)
    report = checks.run(ir, built.book, extra_dropped=built.dropped)
    assert status_of(report, "покрытие слов") == checks.OK, report.markdown()
    styled = [
        (x.style, inline_text(x.children).strip())
        for s in built.book.sections
        for p in s.content
        for x in p.inlines
        if isinstance(x, Styled)
    ]
    assert styled == [("sub", "2"), ("sup", "1")], styled


def test_one_line_margin_rubric_does_not_cut_paragraph(tmp_path):
    """Рубрика на полях в одну строку (Golden Bough: «The game of Troy.») против второй строки
    абзаца: абзац склеивается, рубрика — subtitle перед ним, а не «вставка в строку»."""
    from conftest import line

    from pdf2fb2.stages import blocks as B

    def classify(groups, pdf):
        res = B.Result(called=True)
        for g in groups:
            if g.sig and g.sig[-1] == "на полях":
                g.role = res.roles[g.key] = "рубрика на полях"
        return res

    doc = pymupdf.open()
    for i in range(5):
        pg = doc.new_page(width=420, height=600)
        y = line(pg, 80, [(f"Among the Romans {i} that dance appears to be", 10, 0)], x=52)
        y = line(pg, y, [("known and its name was that and nothing other", 10, 0)])
        pg.insert_text((404, y - 12), "Game.", fontsize=6, fontname="tiro")
        line(pg, y, [("from the earliest times by the name of the game.", 10, 0)], justify=False)
    pdf = tmp_path / "r.pdf"
    doc.save(pdf)
    ir = extract(pdf)
    built = build(ir, pdf, classify=classify)
    texts = [t.strip() for s in built.book.sections for t in paras(s)]
    joined = [t for t in texts if "nothing other from the earliest" in t]
    assert len(joined) == 5, texts
    assert texts.count("Game.") == 5, texts
    k = texts.index("Game.")
    assert "nothing other from the earliest" in texts[k + 1], texts  # рубрика — перед абзацем


def tail(pg, y, x, text):
    """Вторая часть строки — до правого края набора, как в выключенной строке."""
    from conftest import W

    while pymupdf.get_text_length(text + " one.", "tiro", 10) <= W + 10 - (x - 40):
        text += " one"
    pg.insert_text((x, y), text + ".", fontsize=10, fontname="tiro")


def test_wide_space_after_period_does_not_split_paragraph(tmp_path):
    """P6: TeX без \\frenchspacing ставит после точки широкий пробел, и PyMuPDF режет строку
    на две строки извлечения на одной высоте. Вторая часть начинается правее — сборка
    принимала её за новый абзац с отступом. Абзац один; красная строка после строки из
    двух частей по-прежнему начинает новый абзац."""
    from conftest import line

    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    y = line(pg, 80, [("The weather had been bad for weeks already, and it went", 10, 0)], x=52)
    head = "on and on, a fine and penetrating damp."
    line(pg, y, [(head, 10, 0)], justify=False)
    tail(pg, y, 40 + pymupdf.get_text_length(head, "tiro", 10) + 11, "The sky seemed near")
    y += 14
    y = line(pg, y, [("and the borders of both were mixed in this grey of the sky", 10, 0)])
    head = "that wrapped everything."
    line(pg, y, [(head, 10, 0)], justify=False)
    tail(pg, y, 40 + pymupdf.get_text_length(head, "tiro", 10) + 11, "As through a veil")
    y += 14
    line(pg, y, [("A new paragraph begins with a red line.", 10, 0)], x=52, justify=False)
    pdf = tmp_path / "p6.pdf"
    doc.save(pdf)
    ir = extract(pdf)
    assert sum(ln.text.startswith(("The sky", "As through")) for ln in ir.lines) == 2  # части
    texts = [t for s in build(ir, pdf).book.sections for t in paras(s)]
    assert len(texts) == 2, "\n".join(texts)
    assert "damp. The sky seemed near" in texts[0] and "everything. As through" in texts[0], texts
    assert texts[1].startswith("A new paragraph"), texts


def _note_texts(built) -> dict[str, str]:
    return {n.label: inline_text(n.content[0].inlines).strip() for n in built.book.notes}


def test_bracket_endnotes_gutenberg(tmp_path):
    """Gutenberg из HTML (mythology, 23g): ссылки в тексте — «[1]» обычным кеглем, примечания —
    «[N] …» в разделе «Notes to Volume I.» в конце; строки нескольких примечаний подряд без
    отступа слиплись в один абзац — режутся по следующей метке."""
    from conftest import line

    doc = pymupdf.open()
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "CHAPTER I.", fontsize=16, fontname="tibo")
    y = line(pg, 100, [("The founder of the college [1] was a king and", 10, 0)], x=52)
    y = line(pg, y, [("the philosopher [2] wrote about it at length, and so", 10, 0)])
    y = line(pg, y, [("did the chronicler [3] in his time.", 10, 0)], justify=False)
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "Notes to Volume I.", fontsize=16, fontname="tibo")
    y = 100
    lines = ["[1] Henry VI. founder of Eton.", "[2] Dr. Priestley, on", "Necessity.", "[3] Eusebii"]
    for t in lines:
        pg.insert_text((40, y), t, fontsize=10, fontname="tiro")
        y += 14
    pg.insert_text((40, y), "Chron. p. 10.", fontsize=10, fontname="tiro")
    doc.set_toc([[1, "CHAPTER I.", 1], [1, "Notes to Volume I.", 2]])
    pdf = tmp_path / "g.pdf"
    doc.save(pdf)
    ir = extract(pdf)
    built = build(ir, pdf)
    assert _note_texts(built) == {
        "1": "Henry VI. founder of Eton.",
        "2": "Dr. Priestley, on Necessity.",
        "3": "Eusebii Chron. p. 10.",
    }, _note_texts(built)
    (p,) = [b for b in built.book.sections[0].content if isinstance(b, Para)]
    assert [r.label for r in refs(p)] == ["1", "2", "3"], p.inlines
    assert "[1]" not in inline_text(p.inlines)
    report = checks.run(ir, built.book, extra_dropped=built.dropped)
    assert status_of(report, "происхождение") == checks.OK, report.markdown()
    # «[1]» ссылки и метки примечаний — в книге ссылкой и заголовком сноски, не потеряны
    assert status_of(report, "покрытие слов") == checks.OK, report.markdown()


def test_endnotes_after_each_chapter_numbered_through(tmp_path):
    """Einstein (23g): блок «Notes» после каждой главы, метки «1)» надстрочные, нумерация
    сквозная — второй блок начинается с «2)», а не с «1»."""
    from conftest import line

    doc = pymupdf.open()
    for ch, lab in [("One", "1"), ("Two", "2")]:
        pg = doc.new_page(width=420, height=600)
        pg.insert_text((40, 60), f"Chapter {ch}", fontsize=16, fontname="tibo")
        y = line(pg, 100, [("The paragraph speaks of practically rigid", 10, 0)], x=52)
        y = line(pg, y, [("bodies.", 10, 0), (f"{lab})", 6, 4), (" And then it ends.", 10, 0)])
        y = line(pg, y + 10, [("Notes", 10, 0)], justify=False, x=180)
        line(pg, y + 4, [(f"{lab}) A note to chapter {ch.lower()}.", 10, 0)], justify=False)
    doc.set_toc([[1, "Chapter One", 1], [1, "Chapter Two", 2]])
    pdf = tmp_path / "e.pdf"
    doc.save(pdf)
    built = build(extract(pdf), pdf)
    assert _note_texts(built) == {"1": "A note to chapter one.", "2": "A note to chapter two."}
    for sec in built.book.sections:
        (p,) = [b for b in sec.content if isinstance(b, Para)]
        assert len(refs(p)) == 1, p.inlines


def test_endnotes_grouped_by_chapter(tmp_path):
    """Lessig (23g): раздел NOTES в конце, примечания по главам — рубрика и «1. …» заново в
    каждой группе; надстрочные «1», «2», потом снова «1» в тексте — к своей группе."""
    from conftest import line

    doc = pymupdf.open()
    for ch, n in [("One", 2), ("Two", 1)]:
        pg = doc.new_page(width=420, height=600)
        pg.insert_text((40, 60), f"Chapter {ch}", fontsize=16, fontname="tibo")
        y = 100
        for k in range(1, n + 1):
            y = line(pg, y, [("A claim that needs a source.", 10, 0), (str(k), 6, 4)], x=52)
            y = line(pg, y, [("And the paragraph ends here.", 10, 0)], justify=False)
    pg = doc.new_page(width=420, height=600)
    pg.insert_text((40, 60), "NOTES", fontsize=16, fontname="tibo")
    y = line(pg, 100, [("Links in these notes may be unstable.", 10, 0)], justify=False)
    for t in ["CHAPTER ONE", "1. First source.", "2. Second source.", "CHAPTER TWO", "1. Third."]:
        y = line(pg, y + 4, [(t, 10, 0)], justify=False)
    doc.set_toc([[1, "Chapter One", 1], [1, "Chapter Two", 2], [1, "NOTES", 3]])
    pdf = tmp_path / "l.pdf"
    doc.save(pdf)
    built = build(extract(pdf), pdf)
    got = sorted((n.id, inline_text(n.content[0].inlines).strip()) for n in built.book.notes)
    assert [t for _, t in got] == ["First source.", "Second source.", "Third."], got
    ch1, ch2 = built.book.sections[:2]
    ids1 = [r.note_id for p in ch1.content if isinstance(p, Para) for r in refs(p)]
    ids2 = [r.note_id for p in ch2.content if isinstance(p, Para) for r in refs(p)]
    assert len(ids1) == 2 and len(ids2) == 1 and ids2[0] not in ids1, (ids1, ids2)


def test_not_sign_hyphen():
    """«¬» FineReader на переносе (P4): слово склеивается, логическое «¬P» остаётся."""
    from collections import Counter
    from types import SimpleNamespace

    from pdf2fb2.build.rules import _dehyphenate, _sanitize_inlines
    from pdf2fb2.model.book import Text

    ctx = SimpleNamespace(stats=Counter())
    assert _dehyphenate("многородя¬", "щее чрево", ctx) == ("", "многородя")
    assert ctx.stats["hyphen_not_sign"] == 1
    assert _dehyphenate("P ∨ ¬", "P", ctx) == (" ", "P ∨ ¬")
    xs = _sanitize_inlines([Text("сто¬ и ¬P, P(¬E), конец¬")])
    assert xs[0].text == "сто и ¬P, P(¬E), конец"


def test_mono_font_names():
    """Курсив Literaturnaya «LITITT2A» — не моноширинный: «TT2A» — кодировка T2A (T7)."""
    from pdf2fb2.model.ir import Span

    def mono(font: str) -> bool:
        return Span("x", font, 10, 0, 0, 1, 1).mono

    assert not mono("LITITT2A")
    assert all(mono(f) for f in ("CMTT10", "lhtt8", "SFTT1200", "CMITT10", "PTMono-Regular"))


def test_inline_mono_is_code():
    """Моноширинное слово в обычной строке — <code> без пробелов вокруг (T7)."""
    from collections import Counter
    from types import SimpleNamespace

    from pdf2fb2.build.rules import _line_inlines
    from pdf2fb2.model.ir import Line, Span

    ln = Line(
        "p0000l000",
        0,
        0,
        (0, 0, 300, 10),
        [
            Span("Программа в файле", "Times-Roman", 10, 0, 0, 100, 10),
            Span(" hello.c ", "PTMono-Regular", 10, 0, 100, 150, 10),
            Span("в каталоге.", "Times-Roman", 10, 0, 150, 220, 10),
        ],
    )
    out = _line_inlines(ln, 0, {}, SimpleNamespace(stats=Counter()))
    assert [type(x).__name__ for x in out] == ["Text", "Styled", "Text"]
    assert out[1].style == "code" and inline_text([out[1]]) == "hello.c"
    assert inline_text(out) == "Программа в файле hello.c в каталоге."


def test_inline_mono_words_joined():
    """Моноширинные слова отдельными span («The copyright warriors») — один <code>."""
    from collections import Counter
    from types import SimpleNamespace

    from pdf2fb2.build.rules import _line_inlines
    from pdf2fb2.model.ir import Line, Span

    words = [
        Span(w, "Monospace821BT-Roman", 10, 0, 40 * k, 40 * k + 30, 10)
        for k, w in enumerate(["The ", "copyright ", "warriors "])
    ]
    ln = Line(
        "p0000l000",
        0,
        0,
        (0, 0, 300, 10),
        words + [Span("are right.", "Times", 10, 0, 130, 200, 10)],
    )
    out = _line_inlines(ln, 0, {}, SimpleNamespace(stats=Counter()))
    assert out[0].style == "code" and inline_text([out[0]]) == "The copyright warriors"
    assert inline_text(out) == "The copyright warriors are right."
