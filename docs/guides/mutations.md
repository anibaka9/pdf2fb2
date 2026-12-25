# Мутации

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k).*

**Мутации** ([`docs/reports/2026-12-24-mutations.md`](../reports/2026-12-24-mutations.md)): `pdf2fb2-lab mutate [PDF…] [--only P1,T5-known] [--save папка] [--update-catalog]` вносит в книги рабочего набора дефекты классов каталога (в модель книги или в IR до сборки) и смотрит, ловит ли их отчёт; без моделей, бесплатно; итог — `~/books/bench-runs/mutations/<время>-<ревизия>.json`, полнота по классам — в `pdf2fb2_lab/defects.toml` (`measured`).
