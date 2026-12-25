"""Командная строка: `pdf2fb2 convert in.pdf -o out.fb2`."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from pdf2fb2 import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pdf2fb2", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    convert = sub.add_parser("convert", help="сконвертировать PDF в FB2")
    convert.add_argument("pdf", type=Path, help="входной PDF")
    convert.add_argument(
        "-o", "--output", type=Path, help="выходной FB2 (по умолчанию рядом с PDF)"
    )
    convert.add_argument(
        "--work", type=Path, default=Path("work"), help="папка заданий с кэшем этапов"
    )
    convert.add_argument(
        "--no-llm", action="store_true", help="без моделей: только правила (бесплатно)"
    )
    convert.add_argument("--force", action="store_true", help="пересчитать разведку и OCR")
    inspect = sub.add_parser("inspect", help="разведка: текстовый слой, колонтитулы, закладки")
    inspect.add_argument("pdf", type=Path)
    inspect.add_argument("--work", type=Path, default=Path("work"))
    inspect.add_argument("--force", action="store_true", help="пересчитать, не брать из кэша")
    sub.add_parser("spend", help="расходы на модели по журналу")
    bench = sub.add_parser(
        "bench", help="регрессионный набор: прогнать образцы и сравнить с прошлым прогоном"
    )
    bench.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="PDF или папки (по умолчанию ~/books/samples; holdout — только явно)",
    )
    bench.add_argument(
        "--work",
        type=Path,
        default=Path("~/books/bench-runs/work"),
        help="папка заданий с кэшем этапов (общая для всех копий репозитория)",
    )
    bench.add_argument(
        "--runs", type=Path, default=Path("~/books/bench-runs"), help="куда сохранять итоги"
    )
    bench.add_argument(
        "--samples",
        type=Path,
        default=Path("~/books/samples"),
        help="где искать эталоны (outlines/, blocks/, assertions/, gold/)",
    )
    bench.add_argument("--no-llm", action="store_true", help="без моделей")
    bench.add_argument("--force", action="store_true", help="пересчитать разведку и OCR")
    bench.add_argument(
        "--against",
        type=Path,
        help="итог, с которым сравнивать (по умолчанию — прошлый на ревизии из main)",
    )
    asr = sub.add_parser(
        "assertions", help="проверить FB2 утверждениями о страницах (docs/evals.md)"
    )
    asr.add_argument("fb2", type=Path)
    asr.add_argument("file", type=Path, help="файл утверждений")
    asr.add_argument("--all", action="store_true", help="показать и выполненные")
    rg = sub.add_parser(
        "refgold", help="эталоны справочного набора из исходников (docs/evals.md, разд. 9)"
    )
    rg.add_argument("names", nargs="*", help="книги из manifest.toml (по умолчанию все)")
    rg.add_argument("--root", type=Path, default=Path("~/books/reference"))
    syn = sub.add_parser(
        "synth", help="синтетический набор: PDF с эталоном по построению (docs/evals.md, разд. 11)"
    )
    syn.add_argument("names", nargs="*", help="рецепты (synth.RECIPES; по умолчанию все)")
    syn.add_argument("--root", type=Path, default=Path("~/books/synthetic"))
    rev = sub.add_parser("refeval", help="оценить FB2 по эталону справочного набора")
    rev.add_argument("fb2", type=Path)
    rev.add_argument("gold", type=Path, help="gold/<имя>.json")
    mut = sub.add_parser(
        "mutate", help="мутации: насколько отчёт ловит каждый класс дефекта (docs/evals.md)"
    )
    mut.add_argument(
        "paths", nargs="*", type=Path, help="PDF или папки (по умолчанию — 6 книг рабочего набора)"
    )
    mut.add_argument("--work", type=Path, default=Path("~/books/bench-runs/work"))
    mut.add_argument("--runs", type=Path, default=Path("~/books/bench-runs/mutations"))
    mut.add_argument("--only", help="мутации через запятую (P1,T5-known); по умолчанию все")
    mut.add_argument("--shares", default="0.01,0.05,0.2", help="доли мест через запятую")
    mut.add_argument("--save", type=Path, help="сохранить мутантов: FB2 и список дефектов")
    mut.add_argument("--jobs", type=int, default=1, help="книг одновременно (процессов)")
    mut.add_argument(
        "--update-catalog",
        action="store_true",
        help="записать полноту по классам в evals/defects.toml (поле measured)",
    )
    jd = sub.add_parser(
        "judge",
        help="визуальный судья: страница PDF против места книги (лаборатория, docs/evals.md)",
    )
    jd.add_argument("pdf", type=Path)
    jd.add_argument("--fb2", type=Path, help="книга (по умолчанию — рядом с PDF, .fb2)")
    jd.add_argument("--pages", required=True, help="страницы PDF: 3,5-7")
    jd.add_argument("--model", help="модель вместо [stages.judge]")
    jd.add_argument("--images", type=Path, help="сохранить пары картинок в папку")
    jd.add_argument("--json", type=Path, help="записать вердикты в JSON")
    ho = sub.add_parser(
        "holdout",
        help="отложенный набор: прогон и только сводка цифрами (набор не читается, evals.md)",
    )
    ho.add_argument("root", type=Path, help="папка набора с manifest.json")
    ho.add_argument("--work", type=Path, default=Path("~/books/bench-runs/work"))
    ho.add_argument("--runs", type=Path, default=Path("~/books/bench-runs/holdout6"))
    ho.add_argument("--no-llm", action="store_true", help="конвейер без моделей, без судьи")
    ho.add_argument("--judge-pages", type=int, default=6, help="страниц на книгу (0 — без судьи)")
    ho.add_argument("--judge-usd", type=float, default=0.8, help="потолок трат судьи на прогон")
    ho.add_argument("--judge-books", type=int, help="судья только на стольких книгах (случайно)")
    ho.add_argument("--gold", action="store_true", help="сначала собрать эталоны из исходников")
    ho.add_argument("--against", type=Path, help="сводка, с которой сравнить (.summary.json)")
    ho.add_argument(
        "--resummarize", type=Path, help="пересчитать сводку из сырого итога (.raw.json)"
    )
    ls = sub.add_parser(
        "label-set",
        help="разметка человеком для калибровки судьи: собрать, отправить, посчитать",
    )
    ls.add_argument("action", choices=["make", "push", "pull", "score"])
    ls.add_argument("folder", type=Path, help="папка задания (имя папки — имя задания)")
    ls.add_argument(
        "--run",
        type=Path,
        default=Path("~/books/judge/runs/full-gemini-3.8-flash-low.json"),
        help="make: полный замер судьи, из которого берутся пары",
    )
    ls.add_argument("--work", type=Path, default=Path("~/books/bench-runs/work"))
    ls.add_argument("--random", type=int, default=10, help="make: случайных страниц (судья)")
    ls.add_argument("--repeats", type=int, default=7, help="make: пар повторно в конце")
    ls.add_argument("--seed", type=int, default=20261224)
    ls.add_argument(
        "--server",
        default=os.environ.get("PDF2FB2_URL", "http://localhost:8080/pdf2fb2/"),
        help="push/pull: адрес сервиса (или $PDF2FB2_URL)",
    )
    ls.add_argument("--labels", type=Path, help="score: отметки (по умолчанию labels.json задания)")
    ls.add_argument("--json", type=Path, help="score: записать итог в JSON")
    ls.add_argument(
        "--update-catalog", action="store_true", help="score: записать итог в поле judge каталога"
    )
    rn = sub.add_parser(
        "review-notes",
        help="вычитка человеком: задание, замечания, раскладка по классам, замер (evals.md)",
    )
    rn.add_argument(
        "action",
        choices=["make", "make-book", "push", "push-judge", "pull", "classify", "score"],
        help="make-book — одна книга сервиса и страницы подряд; push-judge — находки судьи"
        " слоем в просмотр (вычитка: верно / неверно)",
    )
    rn.add_argument("folder", type=Path, help="папка задания (имя папки — имя задания)")
    rn.add_argument(
        "--data",
        type=Path,
        default=Path("/srv/pdf2fb2/data"),
        help="данные сервиса, где лежат книги задания (читаются, не пишутся)",
    )
    rn.add_argument("--seed", type=int, default=2026122415)
    rn.add_argument("--no-judge", action="store_true", help="make: без судьи на страницах")
    rn.add_argument("--book", help="make-book: id книги в сервисе")
    rn.add_argument("--pages", help="make-book: страницы PDF, «18-79»")
    rn.add_argument("--label", default="", help="make-book: имя книги для судьи")
    rn.add_argument(
        "--server",
        default=os.environ.get("PDF2FB2_URL", "http://localhost:8080/pdf2fb2/"),
        help="push/pull: адрес сервиса (или $PDF2FB2_URL)",
    )
    rn.add_argument("--json", type=Path, help="score: записать итог в JSON")
    submit = sub.add_parser("submit", help="отправить PDF в сервис и дождаться FB2")
    submit.add_argument("pdf", type=Path)
    submit.add_argument(
        "--server",
        default=os.environ.get("PDF2FB2_URL", "http://localhost:8080/pdf2fb2/"),
        help="адрес сервиса (или $PDF2FB2_URL)",
    )
    submit.add_argument(
        "-o", "--output", type=Path, help="куда сохранить FB2 (иначе — только ссылка)"
    )
    submit.add_argument("--timeout", type=int, default=3600, help="ждать не дольше, с")
    serve = sub.add_parser("serve", help="веб-сервис: загрузка, очередь, OPDS")
    serve.add_argument("--data", type=Path, default=Path("data"), help="папка данных сервиса")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--no-llm", action="store_true", help="без моделей")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "convert":
        from pdf2fb2.pipeline import convert

        if not args.pdf.is_file():
            print(f"нет файла: {args.pdf}", file=sys.stderr)
            return 2
        output = args.output or args.pdf.with_suffix(".fb2")
        report = convert(
            args.pdf, output, work_root=args.work, force=args.force, llm=not args.no_llm
        )
        print(output)
        print(report.markdown())
        return 0 if report.status != "fail" else 1
    if args.command == "inspect":
        from pdf2fb2.pipeline import Job

        if not args.pdf.is_file():
            print(f"нет файла: {args.pdf}", file=sys.stderr)
            return 2
        job = Job(args.pdf, args.work)
        doc = job.extract(force=args.force)
        for k, v in {"job": str(job.dir), **doc.stats}.items():
            print(f"{k}: {json.dumps(v, ensure_ascii=False)}")
        for t in doc.toc[:30]:
            print("  " * t.level + f"{t.title}  [{t.page + 1}]")
        if len(doc.toc) > 30:
            print(f"  … ещё {len(doc.toc) - 30} пунктов оглавления")
        return 0
    if args.command == "spend":
        from pdf2fb2.llm import Client

        c = Client()
        print(f"потрачено ${c.spent():.4f} из ${c.budget:.2f} (журнал {c.ledger})")
        return 0
    if args.command == "bench":
        from pdf2fb2 import bench as b

        samples = args.samples.expanduser()
        pdfs = b.find_pdfs(args.paths or [samples])
        if not pdfs:
            print("нет PDF", file=sys.stderr)
            return 2

        def log(msg: str) -> None:
            print(msg, flush=True)

        runs = args.runs.expanduser()
        prev = args.against or b.previous(runs, llm=not args.no_llm)
        result = b.run(
            pdfs,
            args.work.expanduser(),
            llm=not args.no_llm,
            samples=samples,
            force=args.force,
            log=log,
        )
        path = b.save(result, runs)
        print()
        print(b.table(result))
        print()
        if line := b.classes(result):
            print(line + "\n")
        if line := b.slices(result):
            print(line + "\n")
        if prev is not None:
            print(b.diff(json.loads(prev.read_text(encoding="utf-8")), result))
        else:
            print("прошлого прогона нет — сравнивать не с чем")
        print(f"\nитог: {path}")
        return 0
    if args.command == "refgold":
        from pdf2fb2 import refgold

        refgold.build_all(args.root.expanduser(), args.names or None)
        return 0
    if args.command == "synth":
        from pdf2fb2 import synth

        synth.build_all(args.root.expanduser(), args.names or None)
        return 0
    if args.command == "refeval":
        from pdf2fb2 import refeval

        r = refeval.score(args.fb2, args.gold)
        ex = r.pop("examples", {})
        print(json.dumps(r, ensure_ascii=False, indent=1))
        for k, v in ex.items():
            print(f"\n{k}:")
            for x in v:
                print(f"  {x}")
        return 0
    if args.command == "assertions":
        from pdf2fb2 import assertions as asr

        parsed = asr.parse(args.file.read_text(encoding="utf-8"), asr.known_classes())
        for e in parsed.errors:
            print(f"ошибка: {e}")
        results = asr.evaluate(args.fb2, parsed)
        for r in results:
            if args.all or not r.ok:
                mark = "✅" if r.ok else "❌"
                print(f"{mark} {r.assertion.line:>4} [{r.assertion.cls}] {r.assertion.source}")
                print(f"         {r.detail}")
        print(f"выполнено {sum(r.ok for r in results)} из {len(results)}")
        return 1 if parsed.errors else 0
    if args.command == "mutate":
        from pdf2fb2 import bench as b
        from pdf2fb2 import mutate as m

        samples = Path("~/books/samples").expanduser()
        paths = args.paths or [samples / f"{x}.pdf" for x in m.DEFAULT_BOOKS]
        pdfs = b.find_pdfs(paths)
        if not pdfs:
            print("нет PDF", file=sys.stderr)
            return 2
        names = args.only.split(",") if args.only else None
        unknown = [n for n in names or [] if n not in m.MUTS]
        if unknown:
            print(f"нет мутаций {unknown}; есть: {', '.join(m.MUTS)}", file=sys.stderr)
            return 2
        shares = tuple(float(x) for x in args.shares.split(","))
        save = args.save.expanduser() if args.save else None
        if save:
            save.mkdir(parents=True, exist_ok=True)

        def log(msg: str) -> None:
            print(msg, flush=True)

        result = m.run(pdfs, args.work.expanduser(), names, shares, save, log, args.jobs)
        path = m.save_result(result, args.runs.expanduser())
        print()
        print(m.table(result["summary"], shares))
        print(f"\nитог: {path}")
        if args.update_catalog:
            print(f"каталог: полнота записана для {m.update_catalog(result)} классов")
        return 0
    if args.command == "judge":
        from pdf2fb2 import judge as jg

        fb2 = args.fb2 or args.pdf.with_suffix(".fb2")
        if not args.pdf.is_file() or not fb2.is_file():
            print(f"нет файла: {args.pdf if not args.pdf.is_file() else fb2}", file=sys.stderr)
            return 2
        import pymupdf

        with pymupdf.open(args.pdf) as d:
            n = len(d)
        pages = jg.parse_pages(args.pages, n)
        over = {"model": args.model} if args.model else {}
        verdicts = jg.run(args.pdf, fb2, pages, save_images=args.images, **over)
        cost = 0.0
        for v in verdicts:
            cost += v.cost
            head = f"стр. {v.page} ({v.order})"
            if v.error:
                print(f"{head}: ошибка {v.error}")
                continue
            print(f"{head}: " + (", ".join(sorted(v.classes)) or "бед нет"))
            for f in v.findings:
                print(f"  {f.cls} «{f.where[:70]}» — {f.note}")
            for d in v.dropped:
                print(f"  отброшено: {d}")
        print(f"${cost:.4f}")
        if args.json:
            args.json.write_text(
                json.dumps([v.to_json() for v in verdicts], ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
        return 0
    if args.command == "holdout":
        from pdf2fb2 import holdout as ho

        root = args.root.expanduser()
        runs = args.runs.expanduser()
        if not (root / "manifest.json").is_file():
            print(f"нет {root / 'manifest.json'}", file=sys.stderr)
            return 2

        def log(msg: str) -> None:
            print(msg, flush=True)

        if args.gold:
            ho.build_golds(root, log)
        if args.resummarize:
            raw = json.loads(args.resummarize.expanduser().read_text(encoding="utf-8"))
            summary = ho.summarize(raw)
            sp = args.resummarize.expanduser().with_name(
                args.resummarize.name.replace(".raw.json", ".summary.json")
            )
            sp.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
            sp.with_suffix(".md").write_text(ho.render(summary) + "\n", encoding="utf-8")
        else:
            raw = ho.run(
                root,
                args.work.expanduser(),
                llm=not args.no_llm,
                judge_k=0 if args.no_llm else args.judge_pages,
                judge_usd=args.judge_usd,
                judge_books=args.judge_books,
                log=log,
            )
            summary = ho.summarize(raw)
            rp, sp = ho.save(raw, summary, runs)
            print(f"\nсырой итог (не открывать): {rp}")
        print()
        print(ho.render(summary))
        prev = args.against or ho.previous_summary(runs, summary["llm"], exclude=sp)
        if prev is not None:
            old = json.loads(Path(prev).expanduser().read_text(encoding="utf-8"))
            print("\n" + ho.compare(old, summary))
        print(f"\nсводка: {sp}")
        return 0
    if args.command == "label-set":
        return _label_set(args)
    if args.command == "review-notes":
        return _review_notes(args)
    if args.command == "submit":
        from pdf2fb2.client import submit as send

        return send(args.pdf, args.server, args.output, args.timeout)
    if args.command == "serve":
        from pdf2fb2.service import serve as run

        run(args.data, args.host, args.port, llm=not args.no_llm)
        return 0
    return 2


def _review_notes(args) -> int:
    from pdf2fb2 import notes as nt

    folder = args.folder.expanduser()
    data = args.data.expanduser()
    if args.action == "make":
        nt.make(folder, data, seed=args.seed, judge=not args.no_judge)
    elif args.action == "make-book":
        from pdf2fb2.judge import parse_pages

        if not args.book or not args.pages:
            print("make-book: нужны --book и --pages")
            return 2
        nt.make_book(
            folder,
            args.book,
            parse_pages(args.pages, 100000),
            label=args.label,
            data=data,
            judge=not args.no_judge,
        )
    elif args.action == "push-judge":
        for u in nt.push_layer(folder, args.server, data):
            print("находки судьи:", u)
    elif args.action == "push":
        print("вычитка:", nt.push(folder, args.server))
    elif args.action == "pull":
        print("замечания:", nt.pull(folder, args.server))
    elif args.action == "classify":
        items = nt.classify(folder, data)
        q = sum(nt.is_question(x) or bool(x.get("error")) for x in items)
        cost = sum(x.get("cost", 0) for x in items)
        print(f"разложено {len(items)}, спорных {q}, ${cost:.3f}: {folder / 'questions.md'}")
    else:
        res = nt.score(folder)
        print(nt.render(res))
        if args.json:
            args.json.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def _label_set(args) -> int:
    from datetime import date

    from pdf2fb2 import labels as lb

    folder = args.folder.expanduser()
    if args.action == "make":
        lb.make(
            folder,
            args.run.expanduser(),
            args.work.expanduser(),
            seed=args.seed,
            random_pages=args.random,
            repeats=args.repeats,
        )
        return 0
    if args.action == "push":
        print("разметка:", lb.push(folder, args.server))
        return 0
    if args.action == "pull":
        print("отметки:", lb.pull(folder, args.server))
        return 0
    meta = lb.load_set(folder)
    key_path = folder / "key.json"
    if meta is None or not key_path.exists():
        print(f"{folder}: нет set.json или key.json", file=sys.stderr)
        return 2
    lab_path = (args.labels or folder / "labels.json").expanduser()
    labels = json.loads(lab_path.read_text(encoding="utf-8")).get("items", {})
    key = json.loads(key_path.read_text(encoding="utf-8"))
    result = lb.score(meta, labels, key)
    print(lb.render(result))
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.update_catalog:
        n = lb.update_catalog(result, date.today().isoformat())
        print(f"каталог: поле judge обновлено у {n} классов")
    return 0


if __name__ == "__main__":
    sys.exit(main())
