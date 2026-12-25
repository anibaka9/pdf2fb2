# Визуальный судья

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k).*

**Визуальный судья** ([`docs/reports/2026-12-24-visual-judge.md`](../reports/2026-12-24-visual-judge.md); инструмент лаборатории, не конвейера): `uv sync` (ставит и пакет лаборатории с Playwright; браузер — `uv run playwright install chromium`), затем `uv run pdf2fb2-lab judge книга.pdf --fb2 книга.fb2 --pages 3,10-12 [--images папка] [--json итог.json]` — модель (`[stages.judge]`, gemini-3.8-flash) сравнивает страницу PDF с тем же местом книги и называет беды классами каталога, цитаты сверяет код; ~$0.005 за страницу. Замер судьи — `pdf2fb2_lab.judgeeval`, чему верить по классу — поле `judge` в `pdf2fb2_lab/defects.toml`.
