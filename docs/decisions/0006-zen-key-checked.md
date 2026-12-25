---
status: принято
date: 2026-12-21
---

# Ключ Zen проверен

*Перенесено из журнала решений `docs/decisions.md` (запись от 2026-12-21) 2026-12-25, этап 24j: текст записи разложен по разделам MADR, не переписан.*

## Решение

Ключ сервисного аккаунта работает на `https://opencode.ai/inference/openai/v1/chat/completions` (и на `https://opencode.ai/zen/v1/...`), `usage.opencode.billing_source = "balance"`, в ответе есть `usage.cost` — по нему считаем стоимость книги. deepseek-v4.1-flash по умолчанию рассуждает (`reasoning_content`): для вычитки задавать бюджет токенов с запасом или отключать рассуждения.

Работа Claude над проектом — через Remote Control `rc-pdf2fb2` (служба из `~/programming/homeserver/systemd/user/`, установлена 2026-12-21).
