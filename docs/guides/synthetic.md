# Синтетика

18 PDF, сверстанных из текстов общественного достояния, — эталон известен по построению, а беды заложены нарочно: пометы на полях, старинные цифры в символах частного использования, скан с чужим OCR-слоем, скан с хорошим дореформенным слоем и скан без слоя, две колонки, метки «[N]», сноски и концевые примечания, стихи, эпиграфы, врезки, таблицы без линеек. Рецепты — `synth.RECIPES`; что намерили — [отчёт](../reports/2026-12-24-synthetic.md).

```sh
uv run pdf2fb2-lab synth            # все рецепты → ~/books/synthetic/
uv run pdf2fb2-lab synth имя …      # только эти
uv run pdf2fb2-lab bench ~/books/synthetic/pdf --samples ~/books/synthetic --runs ~/books/bench-runs/synthetic --no-llm
```

В `~/books/synthetic/` (не в git): `pdf/`, `gold/` — эталон и ловушки, `assertions/`. Разбор итога `bench` по классам дефектов — `pdf2fb2_lab.synth.analyze`.
