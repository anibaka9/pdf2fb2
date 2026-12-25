# Мутации

`pdf2fb2-lab mutate` вносит в книги рабочего набора дефекты классов каталога — в модель книги или в IR до сборки — и смотрит, ловит ли их отчёт. Так меряется полнота проверок отчёта по классам. Без моделей, бесплатно. Что намерили — [отчёт](../reports/2026-12-24-mutations.md); параметры — [`cli.md`](../reference/cli.md#mutate).

```sh
uv run pdf2fb2-lab mutate                          # 6 книг рабочего набора, все мутации
uv run pdf2fb2-lab mutate --only P1,T5-known       # только эти мутации
uv run pdf2fb2-lab mutate --save папка             # сохранить мутантов: FB2 и список дефектов
uv run pdf2fb2-lab mutate --update-catalog         # записать полноту в каталог
```

Итог — `~/books/bench-runs/mutations/<время>-<ревизия>.json`. С `--update-catalog` полнота по классам записывается в каталог дефектов (`pdf2fb2_lab/defects.toml`, поле `measured` — [`defects.md`](../reference/defects.md)).
