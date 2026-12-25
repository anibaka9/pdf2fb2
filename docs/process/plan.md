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
- 23. Повышение качества по итогам оценки (2026-12-25…26; бюджет — остаток $2.91 лимита разработки, потрачено $2.22, $0.69 осталось) — повёрнутые страницы [0063](../decisions/0063-unrotate-pages.md) ([отчёт](../reports/2026-12-25-23a-rotated-pages.md)); части одной строки [0065](../decisions/0065-same-line-fragments.md); чужой слой и сканы [0066](../decisions/0066-foreign-scan-layer.md); судья в отчёте [0064](../decisions/0064-judge-in-report.md); таблицы и рисунки [0067](../decisions/0067-layout-tables-and-figures.md); концевые примечания [0068](../decisions/0068-endnotes-other-kinds.md); имена глифов [0069](../decisions/0069-glyph-names.md); holdout7 [0070](../decisions/0070-holdout7-set.md); дореформенный слой и рецензент из кэша [0071](../decisions/0071-old-orthography-layer-and-stable-review.md); сведение строк OCR [0073](../decisions/0073-ocr-line-alignment.md); заголовки [0074](../decisions/0074-typographic-headings-false-and-two-line.md); мелочи [0075](../decisions/0075-small-defects.md); отчёты `docs/reports/2026-12-25-23*`, `2026-12-26-23*`, итог на невиденном: [holdout7 после 23a–23e](../reports/2026-12-25-holdout7.md), [после второй волны](../reports/2026-12-26-holdout7-final.md).
- 24. Устройство репозитория (2026-12-25; внутреннее, для пользователя ничего не меняет — в `CHANGELOG.md` не пишется) — [разбор](../research/2026-12-25-repo-structure.md), решение [0048](../decisions/0048-repo-structure-standards.md); проверки и тесты — [0050](../decisions/0050-local-checks.md), [0056](../decisions/0056-fast-tests.md) ([отчёт](../reports/2026-12-25-fast-tests.md)); образ — [0052](../decisions/0052-dockerfile-uv.md); документы — [0051](../decisions/0051-docs-diataxis.md), [0053](../decisions/0053-adr-madr.md), [0054](../decisions/0054-changelog-calver-deploy-tags.md), [0055](../decisions/0055-readme-user-only.md), [0057](../decisions/0057-docs-rewrite-allowed.md) (вычитка живых документов, 24m); код — [0058](../decisions/0058-text-layer-no-foreign-private-names.md)–[0062](../decisions/0062-lab-workspace-package.md) (подпакеты по слоям, вычитка без цикла, import-linter, лаборатория отдельным пакетом).

## Хвосты сделанных этапов

Что в закрытых этапах осталось несделанным (было строкой «не сделано» в их описании).

- [ ] Вычитка (этап 8) идёт последовательно — распараллелить вызовы.
- [ ] Сканы (этап 9): вырезать иллюстрации из скана.
- [ ] Навык `pdf2fb2` (этап 11) подключить к `life` — по решению человека.
- [ ] Служебный текст (этап 23, бывш. 23g3): Служебный текст (T5): колонтитул-адрес Lessig 166 раз в тексте, «Access for free at openstax.org» 30 раз, поле arXiv; синтетика — метки страниц оригинала «[NN]» в тексте (T5 7/32); по эталону служебного в книгах 1.3% слов.
- [ ] Склеенные символы формул (этап 23, бывш. 23h2): Склеенные символы формул (T8): 162 места в рабочих наборах (`arxiv-2003.10935` 82, `ru-mccme-davidovich` 73) — символ отношения вплотную к слову («∪codom», «→∞при»), пробел в TeX только промежутком; пробел по промежутку между символами строк с формулами (геометрия как у 23h). Мелочь, только если останется время.
- [ ] Сноски внизу страницы и перенесённые на следующую (этап 23): на holdout7 эталон «плохо» у 6 из 15, у трёх книг F1 0%; european-morals — 696 из 912 перенесённых.
- [ ] arXiv в две колонки (этап 23): худший срез holdout7 — судья 120 разрывов на 100 стр., F1 абзацев 56–75%, пропущено 4–6% при наличии в слое.
- [ ] Цитата находки судьи — дословный фрагмент, проверка кодом (этап 23, попутно).
- [ ] Переделка (этап 19): сетка PDF, ставшая абзацами; страницы с низким покрытием и оборванными абзацами (частью — 23b).
- [ ] Сборка (этап 19a): заголовок не на своём месте, указатели в две колонки.
- [ ] «PDF рядом» (этап 21): чистка кэша картинок страниц.

## Открытые этапы

25. [ ] **Честный итог отчёта** (предложено 2026-12-26 по [итогу holdout7](../reports/2026-12-26-holdout7-final.md)): после этапа 23 книги лучше, но итог зеленее, а не честнее — ✅ у 6 книг holdout7, из них у 5 эталон или надёжный судья видят серьёзное (разрывы абзацев, заголовки 29–31%, сноски F1 0%). Цель — проверки кода, которые ловят то, что видят эталон и судья, или итог, который не ставит ✅ при таких сигналах; мерить — «✅ при беде» на справочном наборе и мутациях (`mutate`), итог — на новом невиденном наборе holdout8. Деньги: остаток лимита разработки $0.69 — замеры только без моделей; платная проверка (судья, holdout8 с моделями) — решение человека о пополнении.
