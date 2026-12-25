# Разработка

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k). Все команды и параметры — [`docs/reference/cli.md`](../reference/cli.md), конфиг — [`docs/reference/config.md`](../reference/config.md).*

```sh
uv sync
uv run pre-commit install   # хуки на коммит: ruff check, ruff format --check
./check                      # по изменениям относительно origin/main: документы — без тестов, код — быстрые тесты
./check --full               # всё — перед PR; итог в конце — для описания PR
```

Тесты по отдельности — `uv run pytest`: по умолчанию без маркеров `slow` (сквозные `convert`, bench, mutate, holdout) и `layout` (настоящая модель разметки); все — `uv run pytest -m ""`, параллельно — `-n 2` (pytest-xdist). Тестам без `layout`/`slow` разметка страниц подменена пустой, с ними — настоящая модель с кэшем по хэшу страницы (`tests/conftest.py`); тест, которому важны области страницы, помечается `@pytest.mark.layout`. `tesseract` и `browser` — тесты, которым нужны tesseract или playwright с chromium: без них пропускаются. Почему так — [решение 0056](../decisions/0056-fast-tests.md).

Для вызова моделей нужен ключ OpenCode Zen в `~/.config/pdf2fb2/opencode.key`; без ключа работает `--no-llm`. Модели по этапам и бюджет задаются в `src/pdf2fb2/llm/config.toml`. Образцы PDF — в `~/books/samples` на сервере, не в git.

## Руководства

- [`bench.md`](bench.md) — регрессионный набор `pdf2fb2 bench`.
- [`reference-set.md`](reference-set.md) — справочный набор с эталоном по построению.
- [`judge.md`](judge.md) — визуальный судья.
- [`review.md`](review.md) — книги для замеров и вычитка человеком.
- [`synthetic.md`](synthetic.md) — синтетический набор.
- [`holdout.md`](holdout.md) — отложенный набор.
- [`mutations.md`](mutations.md) — мутации: что ловит отчёт.
- [`deploy.md`](deploy.md) — сервер и выкладка.

Как вести одну доработку качества — [`docs/process/workflow.md`](../process/workflow.md); наборы книг на диске — [`docs/reference/datasets.md`](../reference/datasets.md).
