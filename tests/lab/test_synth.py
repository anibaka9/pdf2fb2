import json
import random
from pathlib import Path

import pymupdf
import pytest

from pdf2fb2.lab import assertions, refeval, synth, synthsrc

WORDS = (
    "летопись город князь волость община земля торговля река путь народ дружина "
    "собрание грамота уезд монастырь книга писец двор село пашня"
).split()


def _para(rng: random.Random, n: int) -> str:
    out = []
    while len(out) < n:
        s = [rng.choice(WORDS) for _ in range(rng.randint(6, 14))]
        out += [s[0].capitalize()] + s[1:-1] + [s[-1] + "."]
    return " ".join(out)


@pytest.fixture
def fake_src(monkeypatch):
    rng = random.Random(1)
    pool = [_para(rng, rng.randint(60, 140)) for _ in range(80)]
    poems = [[f"строка стиха номер {i} {j}" for j in range(4)] for i in range(5)]

    def fetch(key, root=None, log=print):
        return poems if "poems" in key else pool

    monkeypatch.setattr(synthsrc, "fetch", fetch)


def _rc(**kw):
    base = dict(name="syn-ru-test", lang="ru", src="x", seed=5, font="liberation", feat="")
    base.update(kw)
    return base


def test_hyph_points():
    pts = synth._hyph_points("летопись")
    assert pts and all(2 <= p <= len("летопись") - 2 for p in pts)
    assert synth._hyph_points("и") == []


def test_build_margins_gold_and_assertions(fake_src, tmp_path: Path):
    rc = _rc(feat="rubrics sidenotes footnotes header footer hyphen twoline labels")
    res = synth.build(rc, tmp_path, log=lambda *_: None)
    assert res["pages"] >= 3
    gold = json.loads((tmp_path / "gold" / "syn-ru-test.json").read_text())
    assert gold["slice"] == "synth-blocks"
    kinds = {b["k"] for b in gold["blocks"]}
    assert {"h", "p"} <= kinds
    # сноски: место ссылки — внутри текста своего блока
    for n in gold["notes"]:
        assert 0 < n["offset"] <= len(gold["blocks"][n["block"]]["text"])
    classes = {t["class"] for t in gold["traps"]}
    assert {"B4", "N1", "T5", "S5"} <= classes
    # рубрика напечатана на своей странице, на поле справа или слева от колонки
    doc = pymupdf.open(tmp_path / "pdf" / "syn-ru-test.pdf")
    rub = next(t for t in gold["traps"] if t["class"] == "B4" and t["kind"] == "rubric")
    page = doc[rub["page"] - 1]
    first = rub["text"].split()[0]
    hits = page.search_for(first)
    assert hits
    # утверждения разбираются без ошибок
    lines = (tmp_path / "assertions" / "syn-ru-test.txt").read_text().splitlines()
    parsed = assertions.parse("\n".join(lines), assertions.known_classes())
    assert not parsed.errors
    assert len(parsed.items) >= 5
    # весь текст эталона — в текстовом слое PDF (адрес и метки — сверх эталона)
    gtoks = refeval.toks(" ".join(b["text"] for b in gold["blocks"]))
    ptoks = set(refeval.toks(" ".join(p.get_text() for p in doc)))
    miss = [t for t in gtoks if t not in ptoks]
    assert len(miss) / len(gtoks) < 0.02


def test_twocol_endnotes_table_box(fake_src, tmp_path: Path):
    rc = _rc(name="syn-ru-twocol-t", feat="twocol endnotes table box poem epigraph")
    synth.build(rc, tmp_path, log=lambda *_: None)
    gold = json.loads((tmp_path / "gold" / "syn-ru-twocol-t.json").read_text())
    assert gold["slice"] == "synth-twocol"
    assert any(b["k"] == "td" for b in gold["blocks"])
    assert any(b.get("opt") and b["k"] == "h" for b in gold["blocks"])  # «Примечания»
    assert gold["notes"] and all(n.get("endnote") for n in gold["notes"])
    classes = {t["class"] for t in gold["traps"]}
    assert {"F2", "B2", "N2"} <= classes


def test_oldstyle_pua(fake_src, tmp_path: Path):
    pytest.importorskip("fontTools")
    rc = _rc(name="syn-ru-oldstyle-t", feat="oldstyle table footnotes", pua=0xF630)
    synth.build(rc, tmp_path, log=lambda *_: None)
    text = "".join(p.get_text() for p in pymupdf.open(tmp_path / "pdf" / "syn-ru-oldstyle-t.pdf"))
    assert sum(1 for c in text if 0xF630 <= ord(c) <= 0xF639) > 20
    assert not any(c.isdigit() for c in text)


def test_scan_corrupt_layer(fake_src, tmp_path: Path):
    pytest.importorskip("PIL")
    rc = _rc(name="syn-ru-scan-t", feat="scan footnotes", layer="corrupt", rate=0.2)
    synth.build(rc, tmp_path, log=lambda *_: None)
    gold = json.loads((tmp_path / "gold" / "syn-ru-scan-t.json").read_text())
    assert gold["scan"]["corrupted"] > 0
    doc = pymupdf.open(tmp_path / "pdf" / "syn-ru-scan-t.pdf")
    page = doc[1]
    assert page.get_images()  # страница — картинка
    words = page.get_text("words")
    assert words  # и невидимый слой
    gt = set(refeval.toks(" ".join(b["text"] for b in gold["blocks"])))
    lt = refeval.toks(" ".join(w[4] for w in words))
    wrong = sum(1 for t in lt if t not in gt)
    assert wrong / max(1, len(lt)) > 0.05  # слой испорчен
