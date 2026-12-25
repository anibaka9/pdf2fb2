# Разработка

Как поставить, проверить и запустить код. Все команды и их параметры — [`reference/cli.md`](../reference/cli.md), конфиг моделей — [`reference/config.md`](../reference/config.md), как устроен код — [`explanation/architecture.md`](../explanation/architecture.md).

## Установка

```sh
uv sync                              # оба пакета (редактируемо) и dev-зависимости в .venv
uv run pre-commit install            # хуки на коммит: ruff check, ruff format --check, import-linter
uv run playwright install chromium   # браузер — для судьи и тестов с маркером browser
```

Репозиторий — uv workspace из двух пакетов с одним `uv.lock` ([решение 0062](../decisions/0062-lab-workspace-package.md)):

- `packages/pdf2fb2` — конвейер, сервис и CLI `pdf2fb2` (`convert`, `inspect`, `spend`, `submit`, `serve`); только он ставится в образ сервиса;
- `packages/pdf2fb2-lab` — лаборатория оценки и CLI `pdf2fb2-lab` (`bench`, `mutate`, `synth`, `refgold`, `refeval`, `judge`, `holdout`, `review-notes`, `assertions`); зависит от `pdf2fb2`, плюс Playwright, Pillow, fontTools.

Общие настройки (ruff, pytest, import-linter, dev-зависимости) — в корневом `pyproject.toml`, у пакетов — только свои зависимости и команды. Для OCR нужен `tesseract` с языками `rus` и `eng`.

## Проверки

```sh
./check          # по изменениям относительно origin/main: только документы — без тестов, код — быстрые тесты
./check --full   # всё — перед PR; таблицу-итог в конце вставить в описание PR
```

`./check` гоняет хуки pre-commit (значит, и import-linter) и pytest; что выбрать, решает по `git diff --name-only origin/main...` ([решение 0050](../decisions/0050-local-checks.md)). GitHub Actions нет: все проверки локальные.

## Тесты

`uv run pytest` — быстрые тесты; все — `uv run pytest -m ""`, параллельно — `-n 2` (pytest-xdist). Маркеры — в `pyproject.toml` ([решение 0056](../decisions/0056-fast-tests.md)):

- `slow` — сквозные `convert`, bench, mutate, holdout; по умолчанию не идут;
- `layout` — настоящая модель разметки; по умолчанию не идут. Остальным тестам разметка страниц подменена пустой, этим — настоящая модель с кэшем по хэшу страницы (`tests/conftest.py`); тест, которому важны области страницы, помечается `@pytest.mark.layout`;
- `tesseract`, `browser` — нужны tesseract или Playwright с chromium; без них тесты пропускаются.

Раскладка: `tests/pdf2fb2/` и `tests/pdf2fb2_lab/` (внутри — по подпакетам, как код), общие помощники — `tests/conftest.py`, проверки всего репозитория (документы и ссылки, контракты импорта, `./deploy`) — в корне `tests/`.

## Слои кода

import-linter (`uv run lint-imports`, хук pre-commit) проверяет контракты из `[tool.importlinter]` в `pyproject.toml` ([решение 0061](../decisions/0061-import-linter.md)):

- `layers` — слои пакета `pdf2fb2`, импорт только вниз (порядок — [`architecture.md`](../explanation/architecture.md#52-компоненты-конвейера-c4-уровень-3)). Новый модуль верхнего уровня `pdf2fb2` нужно вписать в слои, иначе упадёт `tests/test_import_contracts.py`. Импорт вверх — переносом кода в нижний слой или исключением `ignored_imports` с причиной.
- `no-lab` — пакет `pdf2fb2` не импортирует `pdf2fb2_lab` нигде; лаборатория берёт из `pdf2fb2` что угодно.

Приватные `_имена` другого модуля не берутся: что нужно соседу, объявляется публичным в своём модуле (сторожит `tests/test_private_names.py`, [решение 0058](../decisions/0058-text-layer-no-foreign-private-names.md)).

## Правка без изменения поведения

Рефакторинг, перенос модулей, переименования: тесты зелёные, а FB2 и отчёты образцов без моделей до и после совпадают — `uv run pdf2fb2-lab bench ~/books/samples --no-llm` до правки и после, разница с прошлым прогоном пустая (так проверялись шаги кода этапа 24, решения [0058](../decisions/0058-text-layer-no-foreign-private-names.md)–[0062](../decisions/0062-lab-workspace-package.md)). Любое расхождение объясняется в PR.

## Ключ, конфиг, образцы

- Ключ OpenCode Zen — `~/.config/pdf2fb2/opencode.key`; без ключа работает `--no-llm`.
- Модели по этапам и бюджет — пакетный `packages/pdf2fb2/src/pdf2fb2/llm/config.toml`, свои значения — в `~/.config/pdf2fb2/config.toml` ([`config.md`](../reference/config.md)); сколько потрачено — `uv run pdf2fb2 spend`.
- Образцы PDF и эталоны — `~/books/samples` на сервере, не в git; все наборы — [`reference/datasets.md`](../reference/datasets.md).
- Тяжёлые прогоны (OCR, модель разметки, bench) — в фоне с логом в файл.

## Руководства

Лаборатория оценки — как мерить конвейер:

- [`bench.md`](bench.md) — регрессионный набор `bench` и проверка книги утверждениями.
- [`reference-set.md`](reference-set.md) — справочный набор с эталоном по построению.
- [`synthetic.md`](synthetic.md) — синтетический набор.
- [`mutations.md`](mutations.md) — мутации: что ловит отчёт.
- [`judge.md`](judge.md) — визуальный судья.
- [`holdout.md`](holdout.md) — отложенный набор.
- [`review.md`](review.md) — книги для замеров и вычитка человеком.

Сервер — [`deploy.md`](deploy.md). Как вести одну доработку качества — [`process/workflow.md`](../process/workflow.md).
