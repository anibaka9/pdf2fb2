# Сервер и выкладка

*Перенесено дословно из `README.md`, раздел «Сервер» (2026-12-25, этап 24k).*

Контейнер `pdf2fb2` на `home`, вход через Caddy из [homeserver](https://github.com/anibaka9/homeserver) по пути `/pdf2fb2/`.

- Выложить: `./deploy` на Маке (только запушенный `main`).
- Что сейчас выложено: `docker --context home inspect -f '{{index .Config.Labels "deploy.rev"}}' pdf2fb2`
- Данные: `/srv/pdf2fb2/data`, ключ: `/srv/pdf2fb2/secrets/opencode.key`.
- Образ ставит только пакет `pdf2fb2` (`uv sync --package pdf2fb2` в `Dockerfile`): лаборатории `pdf2fb2-lab` в нём нет, её кода нет и в контексте сборки (`.dockerignore`) — [решение 0062](../decisions/0062-lab-workspace-package.md).
- Траты сервиса на модели ограничены $5 (`docker/config.toml`). Сверх этого книги собираются без моделей, с замечанием в отчёте.
