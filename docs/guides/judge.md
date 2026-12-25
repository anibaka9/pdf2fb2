# Визуальный судья

Модель сравнивает картинку страницы PDF с тем же местом книги и называет беды классами каталога дефектов; цитаты находок сверяет код. Инструмент лаборатории; ~$0.005 за страницу. В отчёт `convert` входит его узкий родственник — судья конвейера (`stages/judge.py`, этап 23d, [0064](../decisions/0064-judge-in-report.md)): только разрывы абзацев, без снимка книги, общие находка и проверка ответа. Как работает и насколько ему верить — [отчёт](../reports/2026-12-24-visual-judge.md), итог — [`quality.md`](../explanation/quality.md); каким классам верить — поле `judge` каталога ([`defects.md`](../reference/defects.md)).

Нужен браузер: `uv run playwright install chromium` (сам Playwright ставит `uv sync`).

```sh
uv run pdf2fb2-lab judge книга.pdf --fb2 книга.fb2 --pages 3,10-12
uv run pdf2fb2-lab judge книга.pdf --pages 5 --images папка --json итог.json   # сохранить пары картинок и вердикты
```

Модель — `[stages.judge]` конфига ([`config.md`](../reference/config.md)), `--model` — другая на один прогон. Замер судьи против разметки — `pdf2fb2_lab.judgeeval`. Судья на книгах вычитки — слоем в просмотре ([вычитка](review.md)).
