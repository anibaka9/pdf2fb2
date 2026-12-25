# Отложенный набор (holdout)

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k). Какие наборы уже «засвечены» — [`docs/reference/datasets.md`](../reference/datasets.md).*

**Отложенный набор** ([`docs/reports/2026-12-24-holdout6.md`](../reports/2026-12-24-holdout6.md); не читается — только сводка): `~/books/holdout6/` (24 PDF, `manifest.json`; собран `evals/holdout_pool.py`); `uv run --extra lab pdf2fb2 holdout ~/books/holdout6 [--gold] [--judge-pages 6] [--judge-usd 0.7]` (тяжёлое — под `systemd-run --user --scope -p MemoryMax=6G`) прогоняет конвейер, эталон и судью и печатает только цифры по срезам и семьям классов, с разницей от прошлой сводки; сырое — `~/books/bench-runs/holdout6/*.raw.json`, не открывать.
