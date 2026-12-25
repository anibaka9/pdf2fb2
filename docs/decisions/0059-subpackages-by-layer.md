---
status: принято
date: 2026-12-25
---

# Код и тесты — подпакетами по слоям, HTML и CSS — файлами (этап 24f)

## Контекст

40 модулей лежали в одной плоской папке `src/pdf2fb2/`; HTML главной страницы сервиса и CSS
просмотра были строками внутри Python (ради этого в `pyproject.toml` для `service.py` было
снято правило длины строки E501). Целевая раскладка — `docs/research/2026-12-25-repo-structure.md`
разд. 3.1 и решение [0048](0048-repo-structure-standards.md): подпакеты `model/`, `extract/`,
`build/`, `stages/`, `llm/`, `output/`, `checks/`, `service/`, `lab/` (пока внутри пакета), тесты —
по тем же папкам. Этот шаг только раскладывает: логика не меняется, импорты против слоёв не
чинятся (24g — цикл `service` ↔ `notes`, 24h — import-linter).

## Варианты

1. **Имя модуля внутри подпакета.** Разбор кладёт `extract.py` в `extract/`, `build.py` в
   `build/`, `checks.py` в `checks/`. Можно (а) оставить имена (`pdf2fb2.build.build`),
   (б) перенести содержимое в `__init__.py` подпакета (старые импорты `from pdf2fb2.checks
   import …` работали бы), (в) назвать модуль по тому, что в нём.
2. **Лаборатория.** Плоско в `lab/` или сразу подпакетами разбора (`lab/judge/`, `lab/synth/`,
   `lab/reference/`…).
3. **IR.** Оставить `Doc`, `Line` и прочее в модуле извлечения или вынести в `model/ir.py`, как
   в разборе.
4. **Тесты из разных папок берут общие помощники** (`sample_book`, `PNG`, `paged_book`,
   `FakeClient` из чужих тестовых файлов): так работает, только пока оба файла в одной папке.
   Можно сделать `tests/` пакетом (`from tests.output.test_fb2 import …`) или собрать общее в
   `tests/conftest.py`, откуда тесты уже берут `line` и `body_lines`.

## Решение

- **Имена — по содержимому (в):** `extract/textlayer.py` (текстовый слой и разметка; рядом
  `extract/ocr.py`), `build/rules.py` (сборка по правилам; рядом `build/headings.py`),
  `checks/report.py` (проверки и отчёт; рядом `witness.py`, `outline.py`), `llm/client.py`
  (как в разборе), `service/server.py` (HTTP, хранилище, очередь, OPDS — разбор делит его на
  `http`, `store`, `worker`, `opds`, но дробить модуль — не раскладка, это можно позже).
  `pdf2fb2.build.build` читается плохо, а код в `__init__.py` прячет модуль и тянет весь
  подпакет при импорте любой его части. `__init__.py` подпакетов — только строка описания, без
  реэкспорта: импорт пишется полным путём (`from pdf2fb2.checks.report import Check`), чтобы
  import-linter (24h) видел настоящие рёбра. Где модуль импортировался целиком, имя в коде
  сохранено псевдонимом (`from pdf2fb2.checks import report as checks`) — меньше правок.
- **`lab/` — плоско.** Подпакеты лаборатории — дело 24i, когда она станет своим пакетом
  (`pdf2fb2_lab`); раскладывать её дважды незачем.
- **IR — в `model/ir.py`** (как в разборе): типы и роли строк (`Doc`, `Page`, `Line`, `Span`,
  `TocEntry`, `Tick`, `BODY`, `DROPPED`…), без изменений в коде. От них зависят все слои, а
  извлечение — лишь один из них; иначе проверки и сборка зависели бы от `extract`.
- **Раскладка по разбору:** `model/` — `ir`, `book`; `stages/` — `profile`, `proofread`,
  `structure`, `blocks`, `review`, `repair`; `output/` — `fb2`, `pdfview`, `schema/`;
  `llm/` — `client`, `config.toml`; `service/` — `server`, `reader`; `lab/` — `bench`, `mutate`,
  `assertions`, `blockref`, `refgold`, `refeval`, `placemap`, `synth`, `synthscan`, `synthsrc`,
  `judge`, `judgeeval`, `notes`, `holdout`, `defects`. Наверху — `text`, `pipeline`, `client`,
  `cli`. `notes` — в `lab/` целиком; часть сервиса из него вынимает 24g.
- **HTML и CSS — файлами через `importlib.resources`:** `service/templates/index.html`
  (главная; по-прежнему `str.format`, скобки CSS и JS удвоены), `service/static/reader.css`,
  `reader_pdf.css`, `reader_notes.css` и туда же `reader_pdf.js`, `reader_notes.js`. Мелкие
  куски HTML, собираемые f-строками (строка таблицы, голова и хвост страницы книги, OPDS),
  остались в коде: это не шаблоны, а сборка из данных. Исключение E501 снято. HTML вычитки в
  `notes.py` и судьи в `judge.py` — лаборатория, их не трогали (страницу вычитки переносит 24g).
- **Тесты:** `tests/<подпакет>/test_*.py`; `tests/model/` пуст — отдельного теста модели нет.
  Общие помощники — в `tests/conftest.py` (`PNG`, `sample_book`, `paged_book`, `FakeClient`).
  Папка `tests/build/` попадает под `norecursedirs` pytest по умолчанию (`build` — папка
  сборки), поэтому `norecursedirs` в `pyproject.toml` задан явно без `build`.
- Страж `tests/test_private_names.py` считает модули полными именами (`pdf2fb2.llm.client` и
  `pdf2fb2.client` — разные), плюс тест, что он видит подпакеты.

## Последствия

- Хорошо: файл говорит, в каком он слое; 24h пишет контракты import-linter прямо по папкам.
  Шаблоны и стили правятся как HTML и CSS, ruff проверяет весь код без исключений.
- Плохо: импорты длиннее; пути в старых снимках и ADR (`checks.py`, `service.py`) — история,
  их не правили.
- Видимое пользователю не изменилось: команда `pdf2fb2` (`pdf2fb2.cli:main`) та же; `python -m`
  для пакета не было и нет. Главная страница и страница книги отличаются только переводом
  строки в конце HTML и в начале каждого блока CSS. Колесо `uv build` содержит
  `service/templates/`, `service/static/`, `output/schema/`, `llm/config.toml`.
- Логика конвейера не изменилась: FB2 и отчёты образцов `--no-llm` до и после совпадают (как
  сравнивали — в описании PR).

## Подробнее

- Разбор: [`docs/research/2026-12-25-repo-structure.md`](../research/2026-12-25-repo-structure.md) разд. 3.1.
- Предыдущий шаг: [0058](0058-text-layer-no-foreign-private-names.md); стандарты — [0048](0048-repo-structure-standards.md).
