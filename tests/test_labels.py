"""Разметка человеком: задание, сохранение отметок, страницы сервиса, калибровка на
имитации разметки."""

import json
import random
import shutil
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from test_judge import _browser_ok
from test_reader import paged_book

from pdf2fb2 import defects
from pdf2fb2 import labels as lb
from pdf2fb2.fb2 import write
from pdf2fb2.service import Store, Worker, make_handler

REPORT = """# Отчёт проверок: ⚠️

- ✅ **происхождение** — всё на месте
- ⚠️ **форма абзацев** — оборваны 16%
  - стр. 3: …position-
  - стр. 7: …fully
- ⚠️ **обрывки** — много
  - больше всего на стр. 12 (5), 14 (3), 20–21 (2)
- ✅ **символы** — U+FFFD 1
  - U+FFFD: стр. 4 (1 стр.)
- ⚠️ **символы** — частного использования
  - частного использования: стр. 5, 6 (2 стр.)

## Скелет книги

- 1 / Глава (стр. 99)
"""


def test_report_pages():
    p = lb.report_pages(REPORT)
    assert p[3] == {"P1", "P2", "P4", "P6"} and 7 in p
    assert p[12] == {"P1", "P2"} and p[14] == {"P1", "P2"} and {20, 21} <= set(p)
    assert p[5] == {"T3", "T6"} and p[6] == {"T3", "T6"}
    assert 4 not in p  # ✅ — не утверждение о странице
    assert 99 not in p  # скелет — не проверки


def _row(kind, book, page, truth=(), got=(), key=None):
    return {
        "sample": {
            "kind": kind,
            "book": book,
            "page": page,
            "truth": list(truth),
            "known": [],
            "pdf": "",
            "fb2": f"/x/{book}.fb2",
            "where": "",
            "key": key or f"{kind}:{book}:{page}",
        },
        "verdict": {"findings": [{"cls": c} for c in got], "dropped": [], "error": ""},
    }


def test_choose_quotas_and_unique_pages():
    rows = [_row("mut", "a", p, [c]) for p, c in enumerate(["P1", "P1", "S1", "T5"], 1)]
    rows += [_row("base", "a", p) for p in (1, 2, 5)]  # стр. 1–2 уже взяты мутантами
    rows += [_row("ref", "r", p, ["broken"] if p < 3 else []) for p in range(1, 7)]
    picked = lb.choose(
        rows,
        random.Random(1),
        {"mut": 3, "base": 5, "ref_bad": 1, "ref_clean": 2, "assert": 0},
    )
    kinds = [r["pick"] for r in picked]
    assert kinds.count("mut") == 3 and kinds.count("ref_bad") == 1 and kinds.count("ref_clean") == 2
    # по мутанту на класс: P1, S1, T5 — все три класса
    assert {r["sample"]["truth"][0] for r in picked if r["pick"] == "mut"} == {"P1", "S1", "T5"}
    pages = [(r["sample"]["book"], r["sample"]["page"]) for r in picked]
    assert len(pages) == len(set(pages))


def _fake_set(folder, n_pairs=4, repeat=True):
    """Задание без рендера: пары p0…, картинки-заглушки."""
    (folder / "pages").mkdir(parents=True)
    (folder / "places").mkdir()
    pairs = {}
    for i in range(n_pairs):
        pk = f"p{i}"
        (folder / "pages" / f"{pk}.png").write_bytes(b"\x89PNG fake")
        (folder / "places" / f"{pk}.html").write_text(f"<p>Место {i} книги</p>", "utf-8")
        pairs[pk] = {"image": f"pages/{pk}.png", "place": f"places/{pk}.html", "pdf_page": i + 1}
    seq = list(pairs) + (["p0"] if repeat else [])
    meta = {
        "version": lb.VERSION,
        "name": folder.name,
        "made": "2026-12-24",
        "classes": [
            {"id": c, "short": lb.SHORT[c], "name": c, "description": f"описание {c}"}
            | {"group": c[0]}
            for c in ("P1", "P2", "S1", "T5")
        ],
        "groups": [list(g) for g in lb.GROUPS],
        "items": [{"n": i, "pair": pk} for i, pk in enumerate(seq, 1)],
        "pairs": pairs,
    }
    (folder / "set.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
    return meta


def test_save_label_validates_and_persists(tmp_path):
    folder = tmp_path / "s1"
    meta = _fake_set(folder)
    lab = lb.save_label(folder, meta, 2, {"classes": ["P1", "S1"], "note": "x" * 5000})
    assert lab["classes"] == ["P1", "S1"] and len(lab["note"]) == lb.NOTE_MAX
    assert lab["pair"] == "p1" and lab["time"]
    with pytest.raises(ValueError):
        lb.save_label(folder, meta, 2, {"classes": ["M1"]})  # класса нет в задании
    with pytest.raises(ValueError):
        lb.save_label(folder, meta, 99, {"none": True})
    lb.save_label(folder, meta, 3, {"none": True, "classes": []})
    assert lb.is_done(lb.load_labels(folder)["3"])
    lb.save_label(folder, meta, 3, {})  # всё снято — отметки нет
    assert "3" not in lb.load_labels(folder) and "2" in lb.load_labels(folder)


def test_pack_unpack_keeps_labels_and_hides_key(tmp_path):
    src = tmp_path / "src" / "s1"
    meta = _fake_set(src)
    (src / "key.json").write_text("{}", "utf-8")
    data = lb.pack(src)
    root = tmp_path / "labels"
    dest = lb.unpack(data, root, "s1")
    assert (dest / "set.json").exists() and not (dest / "key.json").exists()
    lb.save_label(dest, meta, 1, {"classes": ["P1"]})
    lb.unpack(data, root, "s1")  # задание обновлено — отметки на месте
    assert lb.load_labels(dest)["1"]["classes"] == ["P1"]
    with pytest.raises(ValueError):
        lb.unpack(data, root, "../x")


def _get(url):
    with urllib.request.urlopen(url) as r:
        return r.read().decode()


def test_service_label_pages(tmp_path):
    src = tmp_path / "src" / "set-a"
    _fake_set(src)
    store = Store(tmp_path / "data")
    worker = Worker(store, llm=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, worker))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}/"
    try:
        assert "разметка" not in _get(base)
        url = lb.push(src, base)
        assert url.endswith("/label/set-a/")
        assert 'href="label/"' in _get(base)
        assert "set-a" in _get(base + "label/") and "размечено 0 из 5" in _get(base + "label/")
        over = _get(url)
        assert "Начать с 1" in over and 'href="5"' in over
        page = _get(url + "2")
        assert "<b>2</b> из 5" in page and "Место 1 книги" in page
        assert 'data-c="P1"' in page and "описание P1" in page and 'src="pages/p1.png"' in page
        assert "Дальше" in page and 'href="3"' in page
        img = urllib.request.urlopen(url + "pages/p1.png").read()
        assert img.startswith(b"\x89PNG")
        req = urllib.request.Request(
            url + "2",
            data=json.dumps({"classes": ["T5"], "note": "колонтитул </script>"}).encode(),
            method="POST",
        )
        assert json.loads(urllib.request.urlopen(req).read())["classes"] == ["T5"]
        bad = urllib.request.Request(url + "2", data=b'{"classes": ["X9"]}', method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(bad)
        assert e.value.code == 400
        # после перезагрузки страницы отметка на месте; </script> в заметке не ломает страницу
        page = _get(url + "2")
        assert '"classes": ["T5"]' in page and "<\\/script>" in page
        assert "Продолжить с 1" in _get(url)
        pulled = lb.pull(src, base)
        assert json.loads(pulled.read_text())["items"]["2"]["classes"] == ["T5"]
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(url + "key.json")
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "label/nope/1")
    finally:
        httpd.shutdown()
    # новый сервис на тех же данных видит отметки
    assert lb.load_labels(store.root / "labels" / "set-a")["2"]["classes"] == ["T5"]


def _key(pairs):
    return {"repeats": [], "pairs": pairs}


def _k(judge, report=None, mutation=None, reference=None):
    return {"judge": judge, "report": report, "mutation": mutation, "reference": reference}


def test_score_on_simulated_labels(tmp_path):
    """Имитация разметки: судья точен по P1, шумит по T5; отчёт молчит; повтор совпал."""
    folder = tmp_path / "sim"
    meta = _fake_set(folder, n_pairs=4)
    key = _key(
        {
            "p0": _k(["P1"], report=["P1", "P2"], mutation="P1"),
            "p1": _k(["P1", "T5"], report=[], reference=["P1"]),
            "p2": _k(["T5"], report=[]),
            "p3": _k([], report=None),
        }
    )
    labels = {
        "1": {"classes": ["P1"]},
        "2": {"classes": ["P2"]},  # судья сказал P1 — семьёй верно
        "3": {"classes": [], "none": True},
        "4": {"classes": ["S1"], "unclear": True},  # «не понять» — мимо
        "5": {"classes": ["P1"]},  # повтор p0 — то же
    }
    r = lb.score(meta, labels, key)
    assert r["labeled"] == 3 and r["unclear"] == 1 and r["human_clean"] == 1
    j = r["sources"]["judge"]["classes"]
    assert j["P1"]["claims"] == 2 and j["P1"]["precision"] == 0.5
    assert j["P1"]["precision_family"] == 1.0
    assert j["P2"]["pos"] == 1 and j["P2"]["recall"] == 0.0 and j["P2"]["recall_family"] == 1.0
    assert j["T5"]["precision"] == 0.0 and j["T5"]["claims"] == 2
    a = r["sources"]["judge"]["any"]
    assert a["precision"] == round(2 / 3, 3) and a["recall"] == 1.0
    assert r["sources"]["report"]["pairs"] == 3  # p3 — отчёт о книге неизвестен
    assert r["sources"]["mutation"]["classes"]["P1"]["precision"] == 1.0
    assert r["sources"]["reference"]["pairs"] == 1
    assert r["repeat"] == {"pairs": 1, "identical": 1.0, "jaccard": 1.0}
    assert "повторяемость человека" in lb.render(r)


def test_verdicts_and_catalog_update(tmp_path):
    def cls(pos, hit, claims, tp):
        return {
            "pos": pos,
            "recall": hit / pos if pos else None,
            "recall_family": hit / pos if pos else None,
            "claims": claims,
            "precision": tp / claims if claims else None,
            "precision_family": tp / claims if claims else None,
        }

    result = {
        "sources": {
            "judge": {
                "classes": {
                    "P1": cls(10, 9, 10, 9),  # ≥ 0.8/0.8 на n ≥ 8
                    "T5": cls(9, 8, 12, 5),  # точность 0.42
                    "S1": cls(3, 3, 3, 3),  # мало
                    "T6": cls(1, 0, 0, 0),  # у T6 строки judge в каталоге нет
                }
            }
        }
    }
    v = lb.verdicts(result)
    assert v["P1"]["status"] == "measured" and v["T5"]["status"] == "unfit"
    assert v["S1"]["status"] == "insufficient"
    cat = tmp_path / "defects.toml"
    shutil.copyfile(defects.CATALOG, cat)
    assert lb.update_catalog(result, "2026-12-25", cat) == 4
    c = defects.load(cat)
    assert c["P1"].judge["status"] == "measured" and c["P1"].judge["date"] == "2026-12-25"
    assert c["P1"].judge["note"].startswith("разметка человека: полнота 0.9")
    assert "без человека: полнота: мутации" in c["P1"].judge["note"]
    assert c["P1"].judge["model"] == "gemini-3.8-flash"
    assert c["T6"].judge["status"] == "insufficient"
    # повторный пересчёт не копит заметки
    lb.update_catalog(result, "2026-12-26", cat)
    note = defects.load(cat)["P1"].judge["note"]
    assert note.count("разметка человека") == 1 and note.count("без человека") == 1


@pytest.mark.skipif(not _browser_ok(), reason="нет playwright/chromium (extra lab)")
def test_make_set_from_run(tmp_path):
    import pymupdf

    fb2 = tmp_path / "b.fb2"
    write(paged_book(), fb2)
    pdf = tmp_path / "b.pdf"
    d = pymupdf.open()
    for i in range(5):
        d.new_page().insert_text((72, 72), f"Страница {i + 1}", fontname="helv")
    d.save(pdf)
    rows = []
    for kind, page, truth, got in [
        ("mut", 1, ["P1"], ["P1"]),
        ("base", 3, [], ["S1"]),
        ("ref", 5, ["broken"], []),
    ]:
        r = _row(kind, "b", page, truth, got)
        r["sample"].update(pdf=str(pdf), fb2=str(fb2))
        rows.append(r)
    run = tmp_path / "run.json"
    run.write_text(json.dumps(rows, ensure_ascii=False), "utf-8")
    out = tmp_path / "set-1"
    meta = lb.make(out, run, tmp_path / "work", random_pages=0, repeats=7, log=lambda *_: None)
    assert len(meta["pairs"]) == 3 and len(meta["items"]) == 3  # повторов нет: пар мало
    key = json.loads((out / "key.json").read_text("utf-8"))["pairs"]
    assert sorted(k["kind"] for k in key.values()) == ["base", "mut", "ref"]
    by_kind = {k["kind"]: k for k in key.values()}
    assert by_kind["mut"]["mutation"] == "P1" and by_kind["ref"]["reference"] == ["P1"]
    assert by_kind["base"]["judge"] == ["S1"]
    pk = next(p for p, k in key.items() if k["kind"] == "mut")
    place = (out / meta["pairs"][pk]["place"]).read_text("utf-8")
    assert "Длинный абзац" in place and "Текст сноски." in place
    assert (out / meta["pairs"][pk]["image"]).stat().st_size > 100
    # картинка книги (стр. 3) скопирована под именем пары
    pk3 = next(p for p, k in key.items() if k["kind"] == "base")
    place3 = (out / meta["pairs"][pk3]["place"]).read_text("utf-8")
    assert f'src="img/{pk3}-img1.png"' in place3 and (out / "img" / f"{pk3}-img1.png").exists()
    # то, что в сервис, не выдаёт источник пары
    blob = (out / "set.json").read_text("utf-8")
    assert "mut" not in blob and "judge" not in blob and "b.fb2" not in blob
    with pytest.raises(FileExistsError):
        (out / "labels.json").write_text("{}")
        lb.make(out, run, tmp_path / "work", random_pages=0, log=lambda *_: None)
