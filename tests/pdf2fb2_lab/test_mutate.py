"""Мутационное тестирование проверок (этап 20, шаг 3): мутация вносится в известных местах,
проверка ловит или не ловит её так, как ожидается."""

from __future__ import annotations

import json

import pytest
from conftest import make_book_pdf, real_layout

from pdf2fb2.checks import report as checks
from pdf2fb2.model.book import Para, Styled, Text, plain
from pdf2fb2_lab import mutate as M


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """Одна основа на модуль: сборка с разметкой и свидетелем дорогая, а мутанты основу не
    меняют (это проверяет `test_mutation_is_reproducible_and_does_not_touch_base`)."""
    d = tmp_path_factory.mktemp("mutate")
    with pytest.MonkeyPatch.context() as mp:
        real_layout(mp)
        return M.load_base(make_book_pdf(d / "book.pdf"), d / "work")


@pytest.mark.slow
def test_base_is_green(base):
    assert base.report.status == checks.OK, base.report.markdown()


@pytest.mark.slow
def test_lost_line_caught_by_provenance(base):
    row = M.run_mutant(base, M.MUTS["T1"], 0.2)
    assert row["sites"] >= 1
    assert row["caught"] and row["own"]
    assert "происхождение" in {r["check"] for r in row["reacted"]}


@pytest.mark.slow
def test_line_dropped_by_rule_not_caught(base):
    """Строка, выброшенная правилом с причиной, для отчёта — законно выброшенная."""
    row = M.run_mutant(base, M.MUTS["T1-rule"], 0.2)
    assert row["sites"] >= 1 and not row["caught"]


@pytest.mark.slow
def test_model_addition_caught_by_extra(base):
    row = M.run_mutant(base, M.MUTS["T2-model"], 0.2)
    assert row["own"], row


@pytest.mark.slow
def test_extraction_error_caught_by_witness(base):
    """Символы вместо цифр в IR сверка с IR не видит, а свидетель «символы» видит — прямо в
    книге; та же порча после извлечения ловится и покрытием."""
    ir = M.run_mutant(base, M.MUTS["T3-pua"], 0.2)
    book = M.run_mutant(base, M.MUTS["T3-book"], 0.2)
    assert ir["sites"] >= 1 and ir["own"]
    assert "символы" in {r["check"] for r in ir["reacted"]}
    assert "покрытие слов" not in {r["check"] for r in ir["reacted"]}
    assert book["own"]


@pytest.mark.slow
def test_bad_ocr_layer_caught_by_image(base):
    """Чужой плохой OCR-слой: слой испорчен, картинка страницы — нет. Свидетель сверяет
    своё распознавание картинки с книгой."""
    row = M.run_mutant(base, M.MUTS["T3-ocr"], 1.0)
    assert "сверка с картинкой" in {r["check"] for r in row["reacted"]}, row


@pytest.mark.slow
def test_mutation_is_reproducible_and_does_not_touch_base(base):
    before = [plain(p.inlines) for p in M.body_paras(base.book)]
    a = M.MUTS["P1"].fn(base, M.random.Random("x"), 0.5)
    b = M.MUTS["P1"].fn(base, M.random.Random("x"), 0.5)
    assert [s.where for s in a.sites] == [s.where for s in b.sites]
    assert [plain(p.inlines) for p in M.body_paras(base.book)] == before
    # разрыв посреди фразы: на месте один абзац стал двумя, текст тот же
    assert len(M.body_paras(a.book)) == len(before) + len(a.sites)
    assert " ".join(plain(p.inlines) for p in M.body_paras(a.book)).split() == (
        " ".join(before).split()
    )


@pytest.mark.slow
def test_save_writes_fb2_and_sites(base, tmp_path):
    out = tmp_path / "mut"
    out.mkdir()
    M.run_mutant(base, M.MUTS["T5-known"], 0.6, save=out)
    meta = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
    assert meta["class"] == "T5" and meta["sites"]
    assert all(s["page"] >= 1 for s in meta["sites"])
    assert next(out.glob("*.fb2")).stat().st_size > 0


def test_split_inlines_keeps_text():
    xs = [Text("one two "), Styled("emphasis", [Text("three four")]), Text(" five")]
    a, b = M.split_inlines(xs, 12)
    assert plain(a) == "one two thre" and plain(b) == "e four five"
    assert isinstance(a[1], Styled) and isinstance(b[0], Styled)


def _report(**checks_):
    return checks.Report(
        "ok",
        [checks.Check(n, st, "", numbers=nums) for n, (st, nums) in checks_.items()],
    )


def test_judge_counts_only_alarms():
    base = _report(**{"форма абзацев": ("ok", {"broken": 0.05}), "сноски": ("warn", {"x": 1})})
    # цифра выросла, но статус ✅ — не поймано
    quiet = _report(**{"форма абзацев": ("ok", {"broken": 0.12}), "сноски": ("warn", {"x": 1})})
    assert not M.judge(base, quiet, {"форма абзацев": {"broken": 0.07}}, ("форма абзацев",))[
        "caught"
    ]
    # статус хуже — поймано своей проверкой
    loud = _report(**{"форма абзацев": ("warn", {"broken": 0.2}), "сноски": ("warn", {"x": 1})})
    v = M.judge(base, loud, {}, ("форма абзацев",))
    assert v["caught"] and v["own"] and not v["other"]
    # проверка уже ⚠️: нужна цифра не меньше половины ожидаемого
    small = _report(**{"форма абзацев": ("ok", {}), "сноски": ("warn", {"x": 2})})
    big = _report(**{"форма абзацев": ("ok", {}), "сноски": ("warn", {"x": 4})})
    assert not M.judge(base, small, {"сноски": {"x": 4}}, ("сноски",))["caught"]
    assert M.judge(base, big, {"сноски": {"x": 4}}, ("сноски",))["own"]
    # поймала чужая проверка — отмечено
    other = M.judge(base, loud, {}, ("сноски",))
    assert other["caught"] and not other["own"] and other["other"] == ["форма абзацев"]


def test_unlink_note_leaves_superscript_label():
    from pdf2fb2.model.book import NoteRef

    p = Para([Text("слово"), NoteRef("n1", "1"), Text(" дальше")])
    out = M._unlink(p.inlines, "n1")
    assert isinstance(out[1], Styled) and out[1].style == "sup"
    assert plain(out) == "слово1 дальше"


def test_summary_and_table():
    books = [
        {
            "mutants": [
                {"cls": "P1", "mutation": "P1", "share": 0.01, "caught": False, "own": False,
                 "reacted": []},
                {"cls": "P1", "mutation": "P1", "share": 0.2, "caught": True, "own": True,
                 "reacted": [{"check": "форма абзацев", "how": "статус"}]},
                {"cls": "P1", "mutation": "P1", "share": 0.05, "skipped": "нет"},
            ]
        }
    ]  # fmt: skip
    s = M.summarize(books)
    assert s["classes"]["P1"]["recall"] == 0.5
    assert "0/1" in M.table(s) and "форма абзацев ×1" in M.table(s)


def test_line_breaks_skip_hyphenated_and_sentence_ends():
    from pdf2fb2.model.ir import Line, Span

    texts = ["Первая строка длинного абзаца, и вооб-", "ще она идёт дальше. Новая", "фраза тут"]
    lines = {
        f"l{i}": Line(f"l{i}", 0, 0, (0, i * 10, 100, i * 10 + 9), [Span(t, "f", 10, 0, 0, 100, 9)])
        for i, t in enumerate(texts)
    }
    p = Para([Text("Первая строка длинного абзаца, и вообще она идёт дальше. Новая фраза тут")],
             list(lines))  # fmt: skip
    # переход 1 — перенос слова, нельзя; переход 2 — посреди фразы «Новая | фраза»
    ((k, pos),) = M.line_breaks(p, lines)
    assert k == 2
    a, b = M.split_at(p, k, pos)
    assert plain(a.inlines).endswith("Новая") and plain(b.inlines) == "фраза тут"
    assert a.sources == ["l0", "l1"] and b.sources == ["l2"]
