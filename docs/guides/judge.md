# Визуальный судья

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k).*

**Визуальный судья** ([`docs/reports/2026-12-24-visual-judge.md`](../reports/2026-12-24-visual-judge.md); инструмент лаборатории, не конвейера): `uv sync --extra lab` (Playwright), затем `uv run --extra lab pdf2fb2 judge книга.pdf --fb2 книга.fb2 --pages 3,10-12 [--images папка] [--json итог.json]` — модель (`[stages.judge]`, gemini-3.8-flash) сравнивает страницу PDF с тем же местом книги и называет беды классами каталога, цитаты сверяет код; ~$0.005 за страницу. Замер судьи — `pdf2fb2.lab.judgeeval`, чему верить по классу — поле `judge` в `evals/defects.toml`.
