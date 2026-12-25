# План

Здесь — только открытое ([`docs/README.md`](../README.md), правило 4). Сделанный пункт отмечай `[x]` в том же PR; когда этап закрыт целиком, его описание сворачивается в строку «Сделано» со ссылками на решения [`docs/decisions/`](../decisions/README.md) и отчёты `docs/reports/`, а то, что изменилось для пользователя, уже записано в [`CHANGELOG.md`](../../CHANGELOG.md) (раздел «Не выложено»). Найденное по ходу — добавляй.

## Ждём от человека

- [ ] Проверка оформления на Digma A6 — в самом конце
- [ ] (отложено) драйвер NVIDIA + nvidia-container-toolkit — на Debian 13 не «быстро и просто», пока всё на CPU

Сделанное (репозиторий и токен, ключ и бюджет Zen, Taildrop, образцы, языки и читалка) — `CHANGELOG.md`, «0. Подготовка с человеком»; решения [0004](../decisions/0004-languages-and-reader.md), [0006](../decisions/0006-zen-key-checked.md), [0007](../decisions/0007-budget-samples-gpu.md).

## Сделано

Этапы 1–22 — ещё и в [`CHANGELOG.md`](../../CHANGELOG.md), «Этапы 1–22», по строке на этап; обоснования — решения (индекс [`docs/decisions/`](../decisions/README.md)), замеры — `docs/reports/`, итог оценки — [`docs/explanation/quality.md`](../explanation/quality.md).

- 1–6. Каркас, FB2, текстовый слой, проверки полноты, модель разметки, сборка по правилам — решения [0005](../decisions/0005-own-fb2-writer.md), [0008](../decisions/0008-pdf-line-provenance.md), [0009](../decisions/0009-coverage-metric.md), [0013](../decisions/0013-layout-model-pymupdf.md) ([отчёт](../reports/2026-12-21-layout-models.md)), [0010](../decisions/0010-rule-based-assembly.md).
- 6a. Проверка на невиденных PDF — [0011](../decisions/0011-unseen-pdf-check-approach-holds.md), [отчёт](../reports/2026-12-21-holdout.md).
- 7–9. Клиент Zen и профиль, вычитка решениями, OCR — [0012](../decisions/0012-zen-models-proofread-decisions.md), [0014](../decisions/0014-ocr-tesseract-plus-vlm.md), [0016](../decisions/0016-kiselev-full-scan-ocr.md).
- 10–15. Сервис, `submit` и навык, прогресс, название сразу, «читать», понятный отчёт — [0015](../decisions/0015-service.md), [0018](../decisions/0018-job-progress-and-quick-profile.md), [0019](../decisions/0019-book-viewer.md), [0017](../decisions/0017-readable-report.md).
- 16, 16a. Структура книги, `bench` — [0020](../decisions/0020-book-structure-sources.md) ([отчёт](../reports/2026-12-22-structure-holdouts.md)), [0024](../decisions/0024-bench.md) ([отчёт](../reports/2026-12-23-bench-first-run.md)).
- 17, 18. Виды блоков моделью, рецензент — [0023](../decisions/0023-model-decides-book-structure.md), [0026](../decisions/0026-structure-model-edits.md), [0027](../decisions/0027-book-block-kinds.md), [0025](../decisions/0025-reviewer-advisory.md); отчёты [образцы](../reports/2026-12-23-stage17-samples.md), [скелет](../reports/2026-12-23-structure-model.md), [блоки](../reports/2026-12-23-blocks.md), [рецензент](../reports/2026-12-23-reviewer.md).
- 18a, 19, 19a. Проверка на holdout4, переделка таблиц, исправления — [отчёт holdout4](../reports/2026-12-23-holdout4.md), [0028](../decisions/0028-table-repair.md) ([отчёт](../reports/2026-12-23-repair.md)), [0029](../decisions/0029-fixes-after-holdout4.md) ([отчёт](../reports/2026-12-24-holdout4-fixes.md)).
- 19b–19e. holdout5, проверка на нём, исправления (остаток — этап 23), holdout6 — [набор holdout5](../reports/2026-12-23-holdout5-set.md), [проверка](../reports/2026-12-24-holdout5.md), [0030](../decisions/0030-margin-notes-as-subtitles.md), [0038](../decisions/0038-holdout6.md) ([отчёт](../reports/2026-12-24-holdout6.md)).
- 20. Оценка качества как система — [`quality.md`](../explanation/quality.md), [исследование](../research/2026-12-24-evals.md); решения [0031](../decisions/0031-quality-evaluation-as-system.md)–[0046](../decisions/0046-stage20-closed.md), отчёты `docs/reports/2026-12-24-*`, `2026-12-25-*`.
- 21, 22. Книга рядом с PDF, пересборка — [0039](../decisions/0039-pdf-side-by-side-images.md) ([отчёт](../reports/2026-12-24-pdf-side.md)), [0042](../decisions/0042-service-rebuild.md).
- 24. Устройство репозитория (2026-12-25; внутреннее, для пользователя ничего не меняет — в `CHANGELOG.md` не пишется) — [разбор](../research/2026-12-25-repo-structure.md), решение [0048](../decisions/0048-repo-structure-standards.md); проверки и тесты — [0050](../decisions/0050-local-checks.md), [0056](../decisions/0056-fast-tests.md) ([отчёт](../reports/2026-12-25-fast-tests.md)); образ — [0052](../decisions/0052-dockerfile-uv.md); документы — [0051](../decisions/0051-docs-diataxis.md), [0053](../decisions/0053-adr-madr.md), [0054](../decisions/0054-changelog-calver-deploy-tags.md), [0055](../decisions/0055-readme-user-only.md), [0057](../decisions/0057-docs-rewrite-allowed.md) (вычитка живых документов, 24m); код — [0058](../decisions/0058-text-layer-no-foreign-private-names.md)–[0062](../decisions/0062-lab-workspace-package.md) (подпакеты по слоям, вычитка без цикла, import-linter, лаборатория отдельным пакетом).

## Хвосты сделанных этапов

Что в закрытых этапах осталось несделанным (было строкой «не сделано» в их описании).

- [ ] Вычитка (этап 8) идёт последовательно — распараллелить вызовы.
- [ ] Сканы (этап 9): вырезать иллюстрации из скана.
- [ ] Навык `pdf2fb2` (этап 11) подключить к `life` — по решению человека.
- [ ] Переделка (этап 19): сетка PDF, ставшая абзацами; страницы с низким покрытием и оборванными абзацами (частью — 23b).
- [ ] Сборка (этап 19a): заголовок не на своём месте, указатели в две колонки.
- [ ] «PDF рядом» (этап 21): чистка кэша картинок страниц.

## Открытые этапы

23. [ ] **Повышение качества по итогам оценки** (2026-12-25; порядок — по тяжести × частоте, [`quality.md`](../explanation/quality.md#приоритеты-доработки); как вести — [`workflow.md`](workflow.md); одна доработка — одна сессия и PR):
    - 23a. [ ] Конвейер падает на двух PDF МЦНМО из holdout6 (`FzErrorArgument` PyMuPDF): одну книгу перевести в рабочий набор (решение — новым файлом в `docs/decisions/`), найти причину, не падать — в худшем случае страница целиком в OCR или картинкой.
    - 23b. [ ] Рваные абзацы (P1/P2/P6): arXiv, две колонки, сканы. Цели — F1 абзацев справочного набора, находки судьи P1/P2/P6, «молчит при беде» семьи абзацев в holdout6.
    - 23c. [ ] Потерянный текст и сканы: сначала отличить настоящую потерю от расхождения эталона (Gutenberg 2–5%), потом сканы без слоя (Викитека: пропущено 55% и 100%) и скан с невидимым чужим слоем (19d) — на Киселёве и синтетике.
    - 23d. [ ] Честный отчёт для живых книг: судья на 6–10 страницах каждой книги сервиса, только надёжные классы; в итоге — «судья видит разрывы на N стр. из M» рядом с ✅/⚠️. Трата бюджета сервиса — решение человека.
    - 23e. [ ] Рисунки и таблицы строками текста, врезки с выпавшими таблицами и листингами (F1–F3, B3; Брайант, OpenStax): если распознать не вышло — картинкой области страницы; векторные рисунки и таблицы без линеек (19d).
    - 23f. [ ] Символы: старинные цифры в символах частного использования, чужой OCR-слой (T3; 19d).
    - 23g. [ ] Служебный текст (номера страниц оригинала, колонтитулы в извлечении — 19d), заголовки, сноски.
    - 23h. [ ] Мелочи: «¬» (P4), выделение в тексте — моноширинный и жирный (T7), склеенные символы (T8), диакритика (T6).
    - Попутно: цитата находки судьи — дословный фрагмент, проверка кодом; новый невиденный набор holdout7 — итоговая проверка после 23a–23e.
