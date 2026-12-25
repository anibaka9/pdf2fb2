"""Каталог дефектов `pdf2fb2_lab/defects.toml`."""

from __future__ import annotations

import pytest

from pdf2fb2_lab import defects


def test_catalog_is_valid():
    cat = defects.load()
    assert len(cat) >= 27
    assert all(d.weight in defects.WEIGHTS for d in cat.values())
    assert all(d.description and d.name for d in cat.values())
    groups = {d.id[0] for d in cat.values()}
    assert groups >= {"T", "P", "S", "N", "B", "F", "D", "M"}
    s = defects.summary(cat)
    assert sum(len(v) for v in s.values()) == len(cat)
    assert "T4" in s["none"] and "T1" in s["invariant"]
    # свидетели (этап 20, шаг 4): правда не от извлечения
    assert {"T3", "D1", "P2"} <= set(s["witness"])
    # полнота, измеренная мутациями (этап 20, шаг 3)
    assert cat["T1"].measured and 0 <= cat["T1"].measured["recall"] <= 1
    # визуальный судья (этап 20, шаг 6): замер без человека
    assert cat["P1"].judge["status"] in defects.JUDGE and cat["P1"].judge["date"]


@pytest.mark.parametrize(
    "body, err",
    [
        ('id="P1"\nname="a"\ndescription="b"\nweight="huge"', "вес"),
        ('id="p1"\nname="a"\ndescription="b"\nweight="minor"', "id"),
        ('id="P1"\nname="a"\nweight="minor"', "description"),
        ('id="P1"\nname="a"\ndescription="b"\nweight="minor"\ncaught=[{by="oracle"}]', "ловит"),
        ('id="P1"\nname="a"\ndescription="b"\nweight="minor"\nseen=[{book="x"}]', "record"),
        ('id="P1"\nname="a"\ndescription="b"\nweight="minor"\nmeasured={recall=0.5}', "date"),
        ('id="P1"\nname="a"\ndescription="b"\nweight="minor"\njudge={status="ok"}', "судьи"),
    ],
)
def test_catalog_errors(tmp_path, body, err):
    f = tmp_path / "d.toml"
    f.write_text(f"[[defect]]\n{body}\n", encoding="utf-8")
    with pytest.raises(defects.CatalogError, match=err):
        defects.load(f)


def test_duplicate_id(tmp_path):
    one = '[[defect]]\nid="P1"\nname="a"\ndescription="b"\nweight="minor"\n'
    f = tmp_path / "d.toml"
    f.write_text(one + one, encoding="utf-8")
    with pytest.raises(defects.CatalogError, match="повтор"):
        defects.load(f)
