# Документация pdf2fb2

Раскладка — по [Diátaxis](https://diataxis.fr/) плюс снимки: живые документы описывают, как есть сейчас, снимки — что было и что намерили в свой день.

## Правила

1. **Живые документы правятся вместе с кодом.** `guides/`, `explanation/`, `reference/`, `process/` описывают текущее состояние: правка, которая меняет поведение, правит и их в том же PR.
2. **Снимки не правятся.** `research/` и `reports/` — файлы с датой в имени (`ГГГГ-ММ-ДД-*.md`): исследование или замер на свой день. Устарел — пишут новый снимок, старый остаётся как есть Явную ошибку или неясность можно исправить на месте с пометкой «исправлено ГГГГ-ММ-ДД: что и почему» — так видно, что текст менялся; ссылки при переносах чинятся без пометки. То же — для ADR в `decisions/`: суть решения не переписывают (правило 3), ошибки исправляют с пометкой. Дословный перенос — правило переезда файлов, а не текста: живые документы (правило 1) переписываются свободно.
3. **Решение не переписывают, а заменяют.** Решение — файл ADR в `decisions/` (шаблон — `decisions/template.md`); если от него отказались — новый ADR «заменяет NNNN», который говорит, что изменилось и почему, а у старого статус «заменено NNNN». Цифры замеров — отчётом в `reports/`, в ADR — ссылка.
4. **В плане — только будущее.** `process/plan.md` держит открытые пункты; сделанное уходит в решения, отчёты и историю.
5. **README корня — для пользователя.** Как пользоваться сервисом и CLI; устройство, разработка и оценка — здесь, в `docs/`.

## Карта

| файл | вид | что в нём |
|---|---|---|
| [`explanation/architecture.md`](explanation/architecture.md) | объяснение | как устроена система: конвейер, модули, проверки, риски |
| [`explanation/report-trust.md`](explanation/report-trust.md) | объяснение | отчёт проверок: что делает код, что модели, чему доверять и что смотреть глазами |
| [`explanation/quality.md`](explanation/quality.md) | объяснение | итог этапа 20: что выяснили об оценке, приоритеты доработки |
| [`guides/development.md`](guides/development.md) | руководство | разработка: установка, хуки, `./check`, ключ и образцы; список руководств |
| [`guides/bench.md`](guides/bench.md) | руководство | регрессионный набор `bench`, проверка книги утверждениями |
| [`guides/reference-set.md`](guides/reference-set.md) | руководство | справочный набор: эталоны `refgold`, оценка `refeval` |
| [`guides/judge.md`](guides/judge.md) | руководство | визуальный судья `judge` |
| [`guides/review.md`](guides/review.md) | руководство | книги для замеров на полке оценок, вычитка человеком `review-notes` |
| [`guides/synthetic.md`](guides/synthetic.md) | руководство | синтетический набор `synth` |
| [`guides/holdout.md`](guides/holdout.md) | руководство | отложенный набор `holdout` |
| [`guides/mutations.md`](guides/mutations.md) | руководство | мутации `mutate`: что ловит отчёт |
| [`guides/deploy.md`](guides/deploy.md) | руководство | сервер и выкладка |
| [`reference/cli.md`](reference/cli.md) | справка | все команды `pdf2fb2` и их параметры |
| [`reference/config.md`](reference/config.md) | справка | конфиг: `[api]`, модели по этапам, переменные окружения |
| [`reference/checks.md`](reference/checks.md) | справка | проверки отчёта: что сверяет каждая, итог, пороги, чего отчёт не проверяет |
| [`reference/assertions.md`](reference/assertions.md) | справка | формат утверждений о страницах |
| [`reference/defects.md`](reference/defects.md) | справка | каталог дефектов: поля и классы (`pdf2fb2_lab/defects.toml`) |
| [`reference/datasets.md`](reference/datasets.md) | справка | наборы книг на диске и полки сервиса, что засвечено |
| [`process/plan.md`](process/plan.md) | процесс | план работ |
| [`process/workflow.md`](process/workflow.md) | процесс | как вести одну доработку качества |
| [`decisions/`](decisions/README.md) | решения | решения с обоснованием — по файлу ADR в формате MADR, индекс и шаблон там же |
| [`../CHANGELOG.md`](../CHANGELOG.md) | история | что изменилось для пользователя: этапы 1–22 по строке, дальше — по выкладке (тег `deploy-ГГГГ-ММ-ДД`) |
| [`research/2026-12-23-landscape.md`](research/2026-12-23-landscape.md) | снимок | обзор задачи и чужих решений |
| [`research/2026-12-24-evals.md`](research/2026-12-24-evals.md) | снимок | исследование оценки качества: диагноз, предложенная архитектура, каталог дефектов, источники |
| [`research/2026-12-25-repo-structure.md`](research/2026-12-25-repo-structure.md) | снимок | разбор устройства репозитория и целевая картина этапа 24 |
| [`reports/`](reports/) | снимки | отчёты прогонов и замеров: этап 20 (ниже) и вынесенные из журнала решений (индекс — [`decisions/README.md`](decisions/README.md)) |

## Бывший `docs/evals.md`: где теперь разделы

В текстах (коде, каталоге дефектов, решениях, самих перенесённых разделах) встречаются ссылки «`evals.md` разд. N» — по этой таблице.

| разд. | файл |
|---|---|
| 0–7, приложение А, источники | [`research/2026-12-24-evals.md`](research/2026-12-24-evals.md) |
| 8 — мутации | [`reports/2026-12-24-mutations.md`](reports/2026-12-24-mutations.md) |
| 9 — справочный набор | [`reports/2026-12-24-reference-set.md`](reports/2026-12-24-reference-set.md) |
| 10 — визуальный судья | [`reports/2026-12-24-visual-judge.md`](reports/2026-12-24-visual-judge.md) |
| 11 — синтетика | [`reports/2026-12-24-synthetic.md`](reports/2026-12-24-synthetic.md) |
| 12 — отложенный набор holdout6 | [`reports/2026-12-24-holdout6.md`](reports/2026-12-24-holdout6.md) |
| 13 — разметка человеком, калибровка судьи | [`reports/2026-12-24-judge-calibration.md`](reports/2026-12-24-judge-calibration.md) |
| 14 — проверка показа места книги | [`reports/2026-12-24-placemap-check.md`](reports/2026-12-24-placemap-check.md) |
| 15 — вычитка человеком | [`reports/2026-12-24-human-review.md`](reports/2026-12-24-human-review.md) |
| 16 — находки судьи слоем в вычитке | [`reports/2026-12-25-judge-layer-bryant.md`](reports/2026-12-25-judge-layer-bryant.md) |
| 17, 17.1–17.2 — итог и приоритеты | [`explanation/quality.md`](explanation/quality.md) |
| 17.3 — наборы и книги | [`reference/datasets.md`](reference/datasets.md) |
| 17.4 — как вести доработку | [`process/workflow.md`](process/workflow.md) |
