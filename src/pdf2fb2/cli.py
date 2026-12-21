"""Командная строка: `pdf2fb2 convert in.pdf -o out.fb2`."""

from __future__ import annotations

import argparse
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "convert":
        from pdf2fb2.pipeline import convert

        if not args.pdf.is_file():
            print(f"нет файла: {args.pdf}", file=sys.stderr)
            return 2
        output = args.output or args.pdf.with_suffix(".fb2")
        convert(args.pdf, output, work_root=args.work)
        print(output)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
