# Регрессионный набор (bench)

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k). Формат утверждений — [`docs/reference/assertions.md`](../reference/assertions.md).*

**Регрессионный набор.** `pdf2fb2-lab bench` прогоняет все PDF из `~/books/samples` обычным конвейером (кэш этапов — в `~/books/bench-runs/work`, ответы моделей — в общем кэше, поэтому повтор без правок почти бесплатный), собирает цифры отчётов (статусы проверок, покрытие, лишний текст, форма абзацев, структура, сноски, таблицы, рисунки, траты, время), сравнивает скелет книги с эталоном из `~/books/samples/outlines/` и печатает таблицу и разницу с прошлым прогоном в том же режиме: ↑ — стало лучше, ↓ — хуже. Итог — JSON в `~/books/bench-runs/<время>-<ревизия>.json`. Книги идут по одной: модель разметки сама занимает все ядра. Полный прогон долгий — в фоне с логом:

```sh
nohup uv run pdf2fb2-lab bench > ~/books/bench-runs/last.log 2>&1 &
uv run pdf2fb2-lab bench --no-llm                   # без моделей, сравнивается с прошлым --no-llm
uv run pdf2fb2-lab bench книга.pdf папка/ --against ~/books/bench-runs/<итог>.json
```

Невиденные наборы (`~/books/holdout*`) bench сам не берёт — только если передать путь явно.

Проверить одну книгу утверждениями ([формат](../reference/assertions.md)):

```sh
uv run pdf2fb2-lab assertions книга.fb2 ~/books/samples/assertions/книга.txt        # невыполненные
uv run pdf2fb2-lab assertions книга.fb2 файл.txt --all                              # все
```
