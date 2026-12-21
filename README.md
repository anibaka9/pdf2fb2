# pdf2fb2

Конвертация научных статей и книг из PDF в FB2 для удобного чтения. Работает на домашнем сервере `home`: закинул PDF (веб-страница или просьба Claude) — через какое-то время получил аккуратную книгу, потратив немного лимитов подписки.

Главное требование — **ничего не потерять**: ни главы, ни абзаца, ни сноски. Каждая конвертация сопровождается отчётом проверок; книга без зелёного отчёта не считается готовой.

| Документ | Что |
|---|---|
| `docs/architecture.md` | Как устроено: этапы конвейера, проверки, модели, развёртывание |
| `docs/plan.md` | Что делаем и в каком порядке |
| `docs/decisions.md` | Журнал решений: почему так |
| `CLAUDE.md` | Правила работы для Claude в этом репозитории |

Статус: конвейер готов (этапы 1–9 в `docs/plan.md`), сервис подготовлен к выкладке.

## Как пользоваться

- Командная строка: `uv run pdf2fb2 convert книга.pdf -o книга.fb2` — FB2 и рядом `книга.report.md`. `--no-llm` — без моделей (бесплатно, только правила и tesseract), `--force` — пересчитать разведку и OCR. `uv run pdf2fb2 spend` — сколько потрачено на модели.
- Отправить в сервис и дождаться: `uv run pdf2fb2 submit книга.pdf -o книга.fb2` (адрес — `--server` или `$PDF2FB2_URL`, по умолчанию `http://localhost:8080/pdf2fb2/`). Навык Claude — `.claude/skills/pdf2fb2`.
- Сервис: `uv run pdf2fb2 serve --data data` → страница загрузки на `:8000`, список заданий с отчётами, `opds` — каталог готовых книг для читалки, `healthz`.

## Сервис на сервере `home`

Контейнер `pdf2fb2` (`compose.yaml`, `Dockerfile`), за Caddy: `https://home.tail2c8dd4.ts.net/pdf2fb2/` (только tailnet). Данные — `/srv/pdf2fb2/data` (задания, PDF, книги, кэш этапов, журнал трат), ключ Zen — `/srv/pdf2fb2/secrets/opencode.key`. Конфиг сервиса — `docker/config.toml` (запечён в образ): потолок трат сервиса на модели — $5 всего; без ключа или сверх потолка книги собираются без моделей, с замечанием в отчёте.

Первая выкладка (человек):

1. На сервере, с sudo:
   ```
   sudo install -d -m 755 /srv/pdf2fb2/data
   sudo install -d -m 700 /srv/pdf2fb2/secrets
   sudo install -m 600 /home/anibaka/.config/pdf2fb2/opencode.key /srv/pdf2fb2/secrets/opencode.key
   ```
2. На Маке: `./deploy` в этом репозитории (собирает образ на сервере), затем `./deploy proxy` в `homeserver` (маршрут `/pdf2fb2/`).
3. Kuma: монитор HTTP на `http://caddy/pdf2fb2/healthz` (как в `homeserver/kuma/README.md`).

Дальше — только `./deploy` из этого репозитория. Что выложено: `docker --context home inspect -f '{{index .Config.Labels "deploy.rev"}}' pdf2fb2`.
