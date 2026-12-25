"""Каталог дефектов (`defects.toml` — данные пакета): классы бед книги с весами и тем, кто их ловит.

Каталог — общий язык оценки (`docs/research/2026-12-24-evals.md`, разд. 5.1): утверждения
о страницах (`assertions.py`) ссылаются на классы по id, bench считает итоги по классам.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

# файл данных пакета (до этапа 24i — `evals/defects.toml`). Пакет стоит папкой (в workspace —
# редактируемо), так что это обычный путь: `mutate --update-catalog` пишет в него же.
CATALOG = Path(str(resources.files("pdf2fb2_lab") / "defects.toml"))

WEIGHTS = ("blocker", "major", "minor")
CATCHERS = ("invariant", "witness", "self", "reviewer")
JUDGE = ("measured", "unfit", "insufficient")
ID = re.compile(r"^[A-Z]\d+$")


@dataclass
class Defect:
    id: str
    name: str
    description: str
    weight: str
    caught: list[dict] = field(default_factory=list)
    seen: list[dict] = field(default_factory=list)
    # измеренная полнота отчёта по классу (мутации, `mutate.py`): recall, own, date, rev
    measured: dict = field(default_factory=dict)
    # визуальный судья по классу (`judge.py`): status из JUDGE, note, model, date
    judge: dict = field(default_factory=dict)


class CatalogError(ValueError):
    pass


def load(path: Path = CATALOG) -> dict[str, Defect]:
    """Классы по id в порядке файла; ошибка формата — `CatalogError`."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    out: dict[str, Defect] = {}
    for i, d in enumerate(data.get("defect", []), 1):
        try:
            item = Defect(
                id=d["id"],
                name=d["name"],
                description=d["description"],
                weight=d["weight"],
                caught=list(d.get("caught", [])),
                seen=list(d.get("seen", [])),
                measured=dict(d.get("measured", {})),
                judge=dict(d.get("judge", {})),
            )
        except KeyError as e:
            raise CatalogError(f"класс №{i}: нет поля {e}") from None
        if not ID.match(item.id):
            raise CatalogError(f"{item.id}: id — буква и номер (P1)")
        if item.id in out:
            raise CatalogError(f"{item.id}: повтор id")
        if item.weight not in WEIGHTS:
            raise CatalogError(f"{item.id}: вес {item.weight!r} не из {WEIGHTS}")
        for c in item.caught:
            if c.get("by") not in CATCHERS:
                raise CatalogError(f"{item.id}: кто ловит {c.get('by')!r} не из {CATCHERS}")
        for s in item.seen:
            if not s.get("book") or not s.get("record"):
                raise CatalogError(f"{item.id}: в «где встречался» нужны book и record")
        m = item.measured
        if m and not (m.get("date") and m.get("rev") and isinstance(m.get("recall"), float | int)):
            raise CatalogError(f"{item.id}: в «измерено» нужны recall, date и rev")
        j = item.judge
        if j and (j.get("status") not in JUDGE or not j.get("date")):
            raise CatalogError(f"{item.id}: у судьи нужны status из {JUDGE} и date")
        out[item.id] = item
    return out


def summary(catalog: dict[str, Defect]) -> dict[str, list[str]]:
    """Классы по тому, кто их ловит лучше всего: invariant > witness > self > reviewer > none."""
    out: dict[str, list[str]] = {k: [] for k in (*CATCHERS, "none")}
    for d in catalog.values():
        kinds = {c["by"] for c in d.caught}
        best = next((k for k in CATCHERS if k in kinds), "none")
        out[best].append(d.id)
    return out
