# pdf2fb2

Превращает PDF — книги, статьи, сканы — в FB2 для электронной читалки, ничего не теряя по дороге.

Текст достаёт код, модели только правят спорные места. К каждой книге прилагается отчёт проверок: весь ли текст на месте, найдены ли главы и сноски, корректен ли FB2.

## Как пользоваться

**В браузере** (из tailnet): https://home.tail2c8dd4.ts.net/pdf2fb2/ — загрузить PDF, дождаться, скачать FB2 и отчёт.

**С читалки**: OPDS-каталог готовых книг — https://home.tail2c8dd4.ts.net/pdf2fb2/opds

**Попросить Claude**: «сконвертируй в fb2» и приложить PDF — навык `.claude/skills/pdf2fb2` отправит файл в сервис и перескажет отчёт.

**Из командной строки**:

```sh
uv run pdf2fb2 convert книга.pdf -o книга.fb2   # локально; рядом — книга.report.md
uv run pdf2fb2 submit  книга.pdf -o книга.fb2   # через сервис (--server или $PDF2FB2_URL)
uv run pdf2fb2 spend                            # сколько потрачено на модели
```

`--no-llm` — без моделей: бесплатно, только правила и tesseract.

## Отчёт

Отчёт лежит рядом с книгой: `книга.report.md`. ✅ — проверка пройдена, ⚠️ — есть замечания с номерами страниц, ❌ — книга неполная. Типичные замечания: остатки колонтитулов в тексте, сноска без ссылки, страница, где часть букв не нашлась.

## Разработка

```sh
uv sync
uv run pytest
uv run ruff check src tests
```

Для вызова моделей нужен ключ OpenCode Zen в `~/.config/pdf2fb2/opencode.key`; без ключа работает `--no-llm`. Модели по этапам и бюджет задаются в `src/pdf2fb2/config.toml`. Образцы PDF — в `~/books/samples` на сервере, не в git.

## Сервер

Контейнер `pdf2fb2` на `home`, вход через Caddy из [homeserver](https://github.com/anibaka9/homeserver) по пути `/pdf2fb2/`.

- Выложить: `./deploy` на Маке (только запушенный `main`).
- Что сейчас выложено: `docker --context home inspect -f '{{index .Config.Labels "deploy.rev"}}' pdf2fb2`
- Данные: `/srv/pdf2fb2/data`, ключ: `/srv/pdf2fb2/secrets/opencode.key`.
- Траты сервиса на модели ограничены $5 (`docker/config.toml`). Сверх этого книги собираются без моделей, с замечанием в отчёте.

## Документация

- [`docs/architecture.md`](docs/architecture.md) — как устроено: этапы, проверки, модели.
- [`docs/decisions.md`](docs/decisions.md) — почему сделано так.
- [`docs/plan.md`](docs/plan.md) — что сделано и что дальше.
