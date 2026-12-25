"""Командная строка: `pdf2fb2 convert in.pdf -o out.fb2`.

Команды лаборатории оценки (bench, mutate, judge…) — отдельный пакет, `pdf2fb2-lab`.
"""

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
    convert.add_argument(
        "--judge-pages",
        type=int,
        default=None,
        help="страниц выборки судьи в отчёте (0 — без судьи; по умолчанию — из конфига)",
    )
    inspect = sub.add_parser("inspect", help="разведка: текстовый слой, колонтитулы, закладки")
    inspect.add_argument("pdf", type=Path)
    inspect.add_argument("--work", type=Path, default=Path("work"))
    inspect.add_argument("--force", action="store_true", help="пересчитать, не брать из кэша")
    sub.add_parser("spend", help="расходы на модели по журналу")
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
    submit.add_argument(
        "--shelf",
        choices=["", "eval"],
        default="",
        help="полка сервиса: eval — книга для вычитки и оценок (не в OPDS и «пересобрать все»)",
    )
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
            args.pdf,
            output,
            work_root=args.work,
            force=args.force,
            llm=not args.no_llm,
            judge_pages=args.judge_pages,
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
        from pdf2fb2.llm.client import Client

        c = Client()
        print(f"потрачено ${c.spent():.4f} из ${c.budget:.2f} (журнал {c.ledger})")
        return 0
    if args.command == "submit":
        from pdf2fb2.client import submit as send

        return send(args.pdf, args.server, args.output, args.timeout, shelf=args.shelf)
    if args.command == "serve":
        from pdf2fb2.service.server import serve as run

        run(args.data, args.host, args.port, llm=not args.no_llm)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
