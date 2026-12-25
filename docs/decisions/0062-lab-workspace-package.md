---
status: принято
date: 2026-12-25
---

# Лаборатория — отдельный пакет uv workspace, команда `pdf2fb2-lab` (этап 24i)

## Контекст

После 24h лаборатория оценки (`src/pdf2fb2/lab/`: bench, мутации, синтетика, эталоны,
судья, вычитка, holdout) жила подпакетом того же дистрибутива, что конвейер и сервис. Запрет
«конвейер и сервис не импортируют лабораторию» держался контрактом import-linter `no-lab` с
одним исключением: её команды висели в общем CLI (`pdf2fb2 bench` и др.). Зависимости
лаборатории (Playwright, Pillow, fontTools) были extra `lab` того же пакета, каталог
дефектов — в `evals/defects.toml` вне пакета (путь через `parents[3]`), сборщик holdout —
скриптом `evals/holdout_pool.py`. План (этап 24i) и разбор
[`research/2026-12-25-repo-structure.md`](../research/2026-12-25-repo-structure.md) разд. 3.1
просят лабораторию отдельным пакетом в uv workspace, чтобы образ ставил только `pdf2fb2`; а
если workspace окажется неоправданно сложным — остаться с одним пакетом и записать почему.

## Варианты

- **Один пакет, `lab/` внутри, запрет import-linter** — как после 24h. Просто, но лаборатория
  едет в колесо и в образ (без зависимостей, но кодом), её команды — в CLI сервиса, а
  граница держится только контрактом.
- **uv workspace из двух пакетов** — штатный способ uv: один `uv.lock`, одно окружение, у
  каждого пакета свои зависимости и команда. Цена — три `pyproject.toml` и чуть другой
  Dockerfile.

## Решение

Workspace. Сложным он не оказался: перенос — `git mv` и правка импортов
`pdf2fb2.lab` → `pdf2fb2_lab`, логика не менялась.

- **Корень** — виртуальный (`[tool.uv.workspace] members = ["packages/*"]`, без `[project]`):
  dev-зависимости, ruff, pytest, import-linter. `uv sync` в корне ставит оба пакета
  (редактируемо), `uv run pdf2fb2 …` и `uv run pdf2fb2-lab …` работают из корня.
- **`packages/pdf2fb2`** (`src/pdf2fb2/`): конвейер, сервис, CLI `pdf2fb2` — `convert`,
  `inspect`, `spend`, `submit`, `serve`. Зависимости — lxml, pymupdf. extra `lab` убран.
- **`packages/pdf2fb2-lab`** (`src/pdf2fb2_lab/`): CLI `pdf2fb2-lab` — `bench`, `mutate`,
  `synth`, `refgold`, `refeval`, `judge`, `holdout`, `review-notes`, `assertions` (параметры
  те же, что были у подкоманд `pdf2fb2`). Зависит от `pdf2fb2` (`{ workspace = true }`),
  Playwright, Pillow, fontTools — бывший extra `lab` стал зависимостями пакета.
  `defects.toml` — данные пакета, путь через `importlib.resources`
  (`mutate --update-catalog` пишет в него же: пакет в workspace стоит папкой). Сборщик
  holdout — модуль `pdf2fb2_lab.holdout_pool`, запуск `uv run python -I -m
  pdf2fb2_lab.holdout_pool …` (код по-прежнему не в папке скачанного). Папки `evals/` нет.
- **Модули лаборатории — плоско**, без подпакетов `catalog/`, `reference/`, `synth/`,
  `judge/`, `holdout/` из разбора (24f откладывал их сюда). Пакет — 17 модулей одного слоя;
  подпакеты дали бы имена вроде `pdf2fb2_lab.synth.synth` и сотни правок импортов в тестах и
  документах без новой границы — её даёт сам отдельный пакет. Если лаборатория вырастет, их
  можно ввести отдельным шагом.
- **Направление импортов**: лаборатория берёт у `pdf2fb2` что угодно (`VERSION`, `file_sha`,
  `utc_now` из `service/notes.py`, `service/reader.render`, конвейер), `pdf2fb2` лабораторию
  — никогда. Контракт `no-lab` теперь — `source_modules = ["pdf2fb2"]` (весь пакет),
  `forbidden_modules = ["pdf2fb2_lab"]`, без исключений; `root_packages` — оба пакета.
  `tests/test_import_contracts.py` следит, что модули `pdf2fb2` вписаны в слои и что у
  `no-lab` нет исключений; страж приватных имён (`tests/test_private_names.py`) смотрит оба
  пакета.
- **Образ** ставит только `pdf2fb2`: по руководству uv («Intermediate layers in workspaces»)
  слой зависимостей — `uv sync --locked --no-dev --no-install-workspace --package pdf2fb2` с
  bind-mount одного `uv.lock` и `pyproject.toml` всех участников (корня и обоих пакетов: без
  них uv не может проверить lock, а с `--frozen` проверки не было бы), кэш uv — между
  сборками; затем код только `packages/pdf2fb2` и `uv sync --locked --no-dev --package
  pdf2fb2`. Кода лаборатории нет даже в контексте сборки: `.dockerignore` оставляет от
  `packages/pdf2fb2-lab` один `pyproject.toml`. README пакетам не нужен — поле `readme` у
  пакетов убрано (на PyPI их не публикуем), поэтому правка README по-прежнему не трогает
  слои образа.
- **`bench` и «правлено ли»**: `revision()` помечает итог `-dirty` по правкам в обоих пакетах.
  До 24f он смотрел весь `src/pdf2fb2`, после 24f по ошибке только папку лаборатории — правка
  конвейера поверх коммита не делала прогон «грязным».
- **CHANGELOG** не меняется: пользователь (сервис, читалка, `convert`/`submit`, FB2, отчёт)
  ничего не заметит, а лаборатория — внутренняя правка (правило «Как вести» в
  `CHANGELOG.md`). Переименование команд — для разработчика: в `docs/reference/cli.md`, в
  руководствах и здесь.

### Где тесты

Один `tests/` в корне, внутри — по пакетам: `tests/pdf2fb2/` (дальше по подпакетам, как
код) и `tests/pdf2fb2_lab/`; общие помощники — один `tests/conftest.py`; проверки всего
репозитория (`test_docs`, `test_import_contracts`, `test_private_names`, `test_deploy`) — в
корне `tests/`. pytest-конфиг (`testpaths = ["tests"]`, маркеры, `addopts`) — в корневом
`pyproject.toml`, `./check` и pre-commit не меняются, кроме пути хука import-linter
(`^(packages/|pyproject\.toml$)`).

Почему не `packages/*/tests`: ни uv, ни pytest этого не требуют (в руководстве uv по
workspace тестов нет, pytest советует лишь держать тесты вне кода пакета — так и есть).
Решило другое: тестам лаборатории нужны помощники и автоподмена модели разметки из общего
`conftest.py` (`make_book_pdf`, `real_layout`, `PNG`, `_layout_model` — лаборатория гоняет
конвейер), а в режиме импорта pytest по умолчанию (`prepend`) два `conftest.py` в разных
корнях без `__init__.py` — это два модуля `conftest` и конфликт `from conftest import …`.
Делить их пришлось бы отдельным модулем помощников или переходом на `--import-mode=importlib`
— больше правок без пользы. Цена общего `tests/`: имена тестовых файлов должны быть разными
во всех папках (`prepend`), поэтому тест CLI лаборатории — `test_lab_cli.py`. Три теста
`tests/pdf2fb2/stages/` берут из лаборатории оценщик (`blockref`, `bench.summarize`,
`bench.diff`): тесты import-linter не проверяет, а окружение разработки ставит оба пакета.

## Последствия

- Команды лаборатории — `uv run pdf2fb2-lab …` вместо `uv run [--extra lab] pdf2fb2 …`;
  `uv sync` без флагов ставит всё (браузер для судьи — `uv run playwright install chromium`).
- Колесо `pdf2fb2` (`uv build --package pdf2fb2`) — без лаборатории и без extra; в чистом
  окружении из него ставятся `pdf2fb2` и `pdf2fb2 serve` (проверено: `/healthz` — 200).
- Новый модуль верхнего уровня `pdf2fb2` — по-прежнему вписать в слои `layers`; новый модуль
  лаборатории — никуда не вписывать.
- Пути в живых документах — `packages/pdf2fb2/src/pdf2fb2/…` и
  `packages/pdf2fb2-lab/src/pdf2fb2_lab/…`; в снимках (`research/`, `reports/`) и прежних
  ADR остались старые (`src/pdf2fb2/…`, `evals/…`, `pdf2fb2 bench`) — это история.
