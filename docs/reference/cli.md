# Команды CLI

Все команды и параметры — по `--help` и `cli.py` обоих пакетов (`packages/pdf2fb2/src/pdf2fb2/cli.py`, `client.py`; `packages/pdf2fb2-lab/src/pdf2fb2_lab/cli.py`); правится вместе с ними, что каждая команда описана, сверяет `tests/test_docs.py`. Как пользоваться командами лаборатории — [руководства](../guides/development.md#руководства).

Две команды — по пакету workspace ([решение 0062](../decisions/0062-lab-workspace-package.md)):

- `pdf2fb2 <команда>` — конвейер и сервис (пакет `pdf2fb2`, он же в образе);
- `pdf2fb2-lab <команда>` — лаборатория оценки (пакет `pdf2fb2-lab`, в образ не ставится; его зависимости — Playwright, Pillow, fontTools).

В копии репозитория `uv sync` ставит оба пакета, запуск — `uv run pdf2fb2 …` и `uv run pdf2fb2-lab …`. `--version` — версия своего пакета.

`pdf2fb2`:

| команда | что делает | для кого |
|---|---|---|
| [`convert`](#convert) | сконвертировать PDF в FB2 | пользователь |
| [`submit`](#submit) | отправить PDF в сервис и дождаться FB2 | пользователь |
| [`spend`](#spend) | расходы на модели по журналу | пользователь |
| [`inspect`](#inspect) | разведка: текстовый слой, колонтитулы, закладки | разработка |
| [`serve`](#serve) | веб-сервис: загрузка, очередь, OPDS | сервис |

`pdf2fb2-lab`:

| команда | что делает |
|---|---|
| [`bench`](#bench) | регрессионный набор: прогнать образцы и сравнить с прошлым прогоном |
| [`assertions`](#assertions) | проверить FB2 утверждениями о страницах |
| [`refgold`](#refgold) | эталоны справочного набора из исходников |
| [`refeval`](#refeval) | оценить FB2 по эталону справочного набора |
| [`synth`](#synth) | синтетический набор: PDF с эталоном по построению |
| [`mutate`](#mutate) | мутации: насколько отчёт ловит каждый класс дефекта |
| [`judge`](#judge) | визуальный судья: страница PDF против места книги |
| [`holdout`](#holdout) | отложенный набор: прогон и только сводка цифрами |
| [`review-notes`](#review-notes) | вычитка человеком: задание, замечания, раскладка по классам, замер |

Переменные окружения: `PDF2FB2_URL` — адрес сервиса по умолчанию для `submit` и `review-notes push`/`pull` (иначе `http://localhost:8080/pdf2fb2/`); `PDF2FB2_CONFIG` — свой конфиг поверх пакетного ([`config.md`](config.md)); `PDF2FB2_PANDOC` — путь к pandoc для `refgold`.

## convert

`pdf2fb2 convert [-o OUTPUT] [--work WORK] [--no-llm] [--force] [--judge-pages JUDGE_PAGES] pdf`

| параметр | по умолчанию | что значит |
|---|---|---|
| `pdf` | — | входной PDF |
| `-o`, `--output` | рядом с PDF, `.fb2` | выходной FB2 |
| `--work` | `work` | папка заданий с кэшем этапов |
| `--no-llm` | | без моделей: только правила (бесплатно) |
| `--force` | | пересчитать разведку и OCR |
| `--judge-pages` | из конфига (`[stages.judge] pages`, 8) | страниц выборки судьи в отчёте; `0` — без судьи |

Печатает путь к FB2 и отчёт; отчёт ложится рядом с книгой (`книга.report.md`). Код возврата: 0 — готово, 1 — итог отчёта ❌, 2 — нет файла.

## submit

`pdf2fb2 submit [--server SERVER] [-o OUTPUT] [--timeout TIMEOUT] [--shelf {,eval}] pdf`

| параметр | по умолчанию | что значит |
|---|---|---|
| `pdf` | — | входной PDF |
| `--server` | `$PDF2FB2_URL` или `http://localhost:8080/pdf2fb2/` | адрес сервиса |
| `-o`, `--output` | | куда сохранить FB2 (иначе — только ссылка) |
| `--timeout` | `3600` | ждать не дольше, с |
| `--shelf` | пусто (личная полка) | полка сервиса: `eval` — книга для вычитки и оценок (не в OPDS и «пересобрать все») |

Печатает ссылку на FB2 и отчёт. Код возврата: 0 — готово, 1 — ошибка сборки или итог отчёта ❌, 2 — нет файла, 3 — сервис недоступен, 4 — не дождался за `--timeout`.

## spend

`pdf2fb2 spend` — сколько потрачено на модели из бюджета (`[api] budget_usd`) и где журнал (`[api] ledger`).

## inspect

`pdf2fb2 inspect [--work WORK] [--force] pdf` — разведка: печатает папку задания, цифры извлечения и до 30 пунктов оглавления. `--work` — по умолчанию `work`; `--force` — пересчитать, не брать из кэша.

## serve

`pdf2fb2 serve [--data DATA] [--host HOST] [--port PORT] [--no-llm]`

| параметр | по умолчанию | что значит |
|---|---|---|
| `--data` | `data` | папка данных сервиса |
| `--host` | `0.0.0.0` | |
| `--port` | `8000` | |
| `--no-llm` | | без моделей |

## Команды лаборатории: `pdf2fb2-lab`

Дальше — команды `pdf2fb2-lab`. В снимках и решениях до 2026-12-25 они записаны подкомандами `pdf2fb2` (`pdf2fb2 bench`) — это они же, параметры те же ([старые имена](../README.md#старые-пути-и-имена)).

## bench

`pdf2fb2-lab bench [--work WORK] [--runs RUNS] [--samples SAMPLES] [--no-llm] [--force] [--against AGAINST] [paths ...]` — [руководство](../guides/bench.md).

| параметр | по умолчанию | что значит |
|---|---|---|
| `paths` | `~/books/samples` | PDF или папки (holdout — только явно) |
| `--work` | `~/books/bench-runs/work` | папка заданий с кэшем этапов (общая для всех копий репозитория) |
| `--runs` | `~/books/bench-runs` | куда сохранять итоги |
| `--samples` | `~/books/samples` | где искать эталоны (`outlines/`, `blocks/`, `assertions/`, `gold/`) |
| `--no-llm` | | без моделей |
| `--force` | | пересчитать разведку и OCR |
| `--against` | прошлый на ревизии из `main` | итог, с которым сравнивать |

## assertions

`pdf2fb2-lab assertions [--all] fb2 file` — проверить FB2 файлом утверждений ([формат](assertions.md)). Печатает невыполненные (`--all` — и выполненные) и счёт; код возврата 1, если в файле есть ошибки разбора.

## refgold

`pdf2fb2-lab refgold [--root ROOT] [names ...]` — эталоны справочного набора из исходников через pandoc ([руководство](../guides/reference-set.md)). `names` — книги из `manifest.toml` (по умолчанию все); `--root` — по умолчанию `~/books/reference`.

## refeval

`pdf2fb2-lab refeval fb2 gold` — оценить FB2 по эталону `gold/<имя>.json`; печатает метрики JSON и примеры расхождений.

## synth

`pdf2fb2-lab synth [--root ROOT] [names ...]` — синтетический набор ([руководство](../guides/synthetic.md)). `names` — рецепты (`synth.RECIPES`; по умолчанию все); `--root` — по умолчанию `~/books/synthetic`.

## mutate

`pdf2fb2-lab mutate [--work WORK] [--runs RUNS] [--only ONLY] [--shares SHARES] [--save SAVE] [--jobs JOBS] [--update-catalog] [paths ...]` — [руководство](../guides/mutations.md).

| параметр | по умолчанию | что значит |
|---|---|---|
| `paths` | 6 книг рабочего набора (`mutate.DEFAULT_BOOKS` из `~/books/samples`) | PDF или папки |
| `--work` | `~/books/bench-runs/work` | папка заданий с кэшем этапов |
| `--runs` | `~/books/bench-runs/mutations` | куда сохранять итоги |
| `--only` | все | мутации через запятую (`P1,T5-known`) |
| `--shares` | `0.01,0.05,0.2` | доли мест через запятую |
| `--save` | | сохранить мутантов: FB2 и список дефектов |
| `--jobs` | `1` | книг одновременно (процессов) |
| `--update-catalog` | | записать полноту по классам в каталог `defects.toml` пакета лаборатории (поле `measured`) |

## judge

`pdf2fb2-lab judge [--fb2 FB2] --pages PAGES [--model MODEL] [--images IMAGES] [--json JSON] pdf` — [руководство](../guides/judge.md).

| параметр | по умолчанию | что значит |
|---|---|---|
| `pdf` | — | PDF книги |
| `--fb2` | рядом с PDF, `.fb2` | книга |
| `--pages` | — (обязателен) | страницы PDF: `3,5-7` |
| `--model` | `[stages.judge]` | модель вместо конфига |
| `--images` | | сохранить пары картинок в папку |
| `--json` | | записать вердикты в JSON |

## holdout

`pdf2fb2-lab holdout [--work WORK] [--runs RUNS] [--no-llm] [--judge-pages N] [--judge-usd USD] [--judge-books N] [--gold] [--against AGAINST] [--resummarize RAW] root` — [руководство](../guides/holdout.md).

| параметр | по умолчанию | что значит |
|---|---|---|
| `root` | — | папка набора с `manifest.json` |
| `--work` | `~/books/bench-runs/work` | папка заданий с кэшем этапов |
| `--runs` | `~/books/bench-runs/<имя папки набора>` | куда сохранять сырой итог и сводки |
| `--no-llm` | | конвейер без моделей, без судьи |
| `--judge-pages` | `6` | страниц на книгу (0 — без судьи) |
| `--judge-usd` | `0.8` | потолок трат судьи на прогон |
| `--judge-books` | все | судья только на стольких книгах (случайно) |
| `--gold` | | сначала собрать эталоны из исходников |
| `--against` | прошлая сводка в том же режиме | сводка, с которой сравнить (`.summary.json`) |
| `--resummarize` | | пересчитать сводку из сырого итога (`.raw.json`) |

## review-notes

`pdf2fb2-lab review-notes [--data DATA] [--seed SEED] [--no-judge] [--book BOOK] [--pages PAGES] [--label LABEL] [--server SERVER] [--json JSON] {make,make-book,push,push-judge,pull,classify,score} folder` — [руководство](../guides/review.md).

| действие | что делает |
|---|---|
| `make` | задание из книг сервиса: выборка страниц (`--seed`), проверка показа, судья на страницах (если не `--no-judge`); `task.json` уходит в сервис, `key.json` остаётся в лаборатории |
| `make-book` | одна книга сервиса (`--book`) и страницы подряд (`--pages`) |
| `push` | выложить задание в сервис |
| `push-judge` | находки судьи слоем в просмотр (вычитка: верно / неверно) |
| `pull` | забрать замечания из сервиса |
| `classify` | модель раскладывает замечания по классам каталога; спорное — `questions.md` |
| `score` | судья и отчёт против замечаний |

| параметр | по умолчанию | что значит |
|---|---|---|
| `folder` | — | папка задания (имя папки — имя задания) |
| `--data` | `/srv/pdf2fb2/data` | данные сервиса, где лежат книги задания (читаются, не пишутся) |
| `--seed` | `2026122415` | `make`: зерно выборки страниц |
| `--no-judge` | | `make`: без судьи на страницах |
| `--book` | | `make-book`: id книги в сервисе |
| `--pages` | | `make-book`: страницы PDF, «18-79» |
| `--label` | | `make-book`: имя книги для судьи |
| `--server` | `$PDF2FB2_URL` или `http://localhost:8080/pdf2fb2/` | `push`/`pull`: адрес сервиса |
| `--json` | | `score`: записать итог в JSON |
