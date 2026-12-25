# Синтетика

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k).*

**Синтетика** ([`docs/reports/2026-12-24-synthetic.md`](../reports/2026-12-24-synthetic.md)): `uv run --extra lab pdf2fb2 synth [имя…]` верстает из текстов общественного достояния 16 PDF с эталоном по построению (`synth.RECIPES`: пометы на полях, старинные цифры в символах частного использования, скан с чужим OCR-слоем, две колонки, метки «[N]», сноски и концевые примечания, стихи, эпиграфы, врезки, таблицы без линеек) в `~/books/synthetic/` (`pdf/`, `gold/` — эталон и ловушки, `assertions/`; не в git); оценка — `uv run pdf2fb2 bench ~/books/synthetic/pdf --samples ~/books/synthetic --runs ~/books/bench-runs/synthetic --no-llm`, разбор по классам — `synth.analyze`.
