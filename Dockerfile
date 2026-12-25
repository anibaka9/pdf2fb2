# pdf2fb2 — сервис конвертации. Сборка идёт на сервере (`./deploy` с Мака).
FROM python:3.13-slim

# OCR сканов: tesseract с русским и английским (этап 9)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Слой зависимостей — по руководству uv (docs.astral.sh/uv/guides/integration/docker):
# только pyproject.toml и uv.lock (bind-mount, в слой не попадают), кэш uv — между сборками.
# Без README: правка README не пересобирает зависимости. Проект не ставим — его сборке
# (uv_build) README нужен, он копируется ниже вместе с кодом.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --locked --no-dev --no-install-project
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# конфиг сервиса — в образ (правило homeserver): ключ, журнал трат и кэш — в /secrets и /data
COPY docker/config.toml /app/config.toml
ENV PDF2FB2_CONFIG=/app/config.toml PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

EXPOSE 8000
HEALTHCHECK --interval=1m --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["pdf2fb2", "serve", "--data", "/data", "--port", "8000"]
