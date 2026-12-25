# Справочный набор

21 PDF с **эталоном по построению** — текстом той же книги из исходника, а не из PDF: Gutenberg (HTML или TeX), arXiv (исходник LaTeX), Викитека (вычитанный текст поверх скана). По нему меряют то, чего отчёт не видит: порядок текста, границы абзацев, заголовки, сноски. Как набор собран и что намерил — [отчёт](../reports/2026-12-24-reference-set.md).

Лежит в `~/books/reference/` (не в git): `manifest.toml` — книги и их исходники, `pdf/`, `gold/` — эталоны, `assertions/`.

## Эталоны

```sh
uv run pdf2fb2-lab refgold            # все книги manifest.toml
uv run pdf2fb2-lab refgold имя …      # только эти
```

Исходники разбирает pandoc: бинарник в `PATH`, в `~/.local/bin/pandoc` или путь в `PDF2FB2_PANDOC` (поставить — `pip install pypandoc-binary`).

## Оценка

```sh
uv run pdf2fb2-lab bench ~/books/reference/pdf --samples ~/books/reference --runs ~/books/bench-runs/reference [--no-llm]
uv run pdf2fb2-lab refeval книга.fb2 ~/books/reference/gold/имя.json   # одна книга
```

`bench` печатает те же цифры отчёта, что на [рабочем наборе](bench.md), плюс метрики по эталону — текст с порядком, F1 границ абзацев, заголовки, F1 сносок, служебный текст — и сводку по срезам. `refeval` печатает метрики JSON и примеры расхождений.

Эталон есть не для всех книг, и он не безупречен: у Gutenberg «пропущено 2–5%» — частью расхождение HTML и PDF ([`quality.md`](../explanation/quality.md)). Поэтому пропущенное делится надвое: «есть в слое PDF» (слово с соседями есть в текстовом слое — потерял конвейер) и остальное (эталон расходится с PDF, текст без слоя или ошибка распознавания); в `bench` — «эталон: пропущено, есть в слое PDF», в сводке `holdout` — столбец «из них в слое».
