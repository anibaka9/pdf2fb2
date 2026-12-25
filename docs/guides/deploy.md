# Сервер и выкладка

Контейнер `pdf2fb2` на сервере `home`, вход через Caddy из [homeserver](https://github.com/anibaka9/homeserver) по пути `/pdf2fb2/`. Как сервис устроен в развёртывании — [`architecture.md`](../explanation/architecture.md#7-развёртывание); конфиг сервиса — [`config.md`](../reference/config.md).

## Выложить

Выкладывает человек с Мака: у Claude на сервере нет sudo и группы `docker`.

```sh
./deploy             # только закоммиченный и запушенный main
./deploy --tag-name  # какой тег получит выкладка, ничего не выкладывая
```

После успешной выкладки `./deploy` ставит на коммит аннотированный тег `deploy-ГГГГ-ММ-ДД` (вторая выкладка за день — `-2`, `-3`…; номер — по тегам в GitHub), в сообщение тега кладёт раздел «Не выложено» из `CHANGELOG.md` и пушит тег. Повторная выкладка того же коммита нового тега не ставит. После выкладки следующий PR переносит раздел «Не выложено» под заголовок тега ([`CHANGELOG.md`](../../CHANGELOG.md), [решение 0054](../decisions/0054-changelog-calver-deploy-tags.md)).

Что сейчас выложено (ревизия, время и тег):

```sh
docker --context home inspect -f '{{index .Config.Labels "deploy.rev"}}' pdf2fb2
```

## Что где

- Данные — `/srv/pdf2fb2/data`, ключ — `/srv/pdf2fb2/secrets/opencode.key`.
- Образ ставит только пакет `pdf2fb2` (`uv sync --package pdf2fb2` в `Dockerfile`): лаборатории `pdf2fb2-lab` в нём нет, её кода нет и в контексте сборки (`.dockerignore`) — [решение 0062](../decisions/0062-lab-workspace-package.md).
- Траты сервиса на модели ограничены $5 (`docker/config.toml`). Сверх этого книги собираются без моделей, с замечанием в отчёте.
