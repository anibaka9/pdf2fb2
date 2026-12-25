# Справочный набор

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k).*

**Справочный набор** ([`docs/reports/2026-12-24-reference-set.md`](../reports/2026-12-24-reference-set.md)): 20 PDF с эталоном по построению — Gutenberg (HTML или TeX той же книги), arXiv (исходник LaTeX), Викитека (вычитанный текст поверх скана) — в `~/books/reference/` (`manifest.toml`, `pdf/`, `gold/`, `assertions/`; не в git). `pdf2fb2-lab refgold [имя…]` строит эталоны из исходников через pandoc (`pip install pypandoc-binary`, бинарник в PATH или `PDF2FB2_PANDOC`); `uv run pdf2fb2-lab bench ~/books/reference/pdf --samples ~/books/reference --runs ~/books/bench-runs/reference [--no-llm]` — те же цифры отчёта плюс метрики по эталону (текст с порядком, F1 границ абзацев, заголовки, F1 сносок, служебное) и сводка по срезам; одна книга — `pdf2fb2-lab refeval книга.fb2 gold/имя.json`.
