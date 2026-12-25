# pdf2fb2 — сервис конвертации. Сборка идёт на сервере (`./deploy` с Мака).
FROM python:3.13-slim

# OCR сканов: tesseract с русским и английским (этап 9)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# uv workspace из двух пакетов (решение 0062); в образ — только пакет pdf2fb2 (`--package`),
# лаборатория (packages/pdf2fb2-lab) не ставится, её кода нет и в контексте сборки
# (.dockerignore). Слой зависимостей — по руководству uv (docs.astral.sh/uv/guides/
# integration/docker, «Intermediate layers in workspaces»): только uv.lock и pyproject.toml
# всех участников workspace (bind-mount, в слой не попадают), кэш uv — между сборками. С ними
# uv может проверить lock (`--locked`); `--no-install-workspace` — без самих пакетов, так что
# правка кода не пересобирает зависимости.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=packages/pdf2fb2/pyproject.toml,target=packages/pdf2fb2/pyproject.toml \
    --mount=type=bind,source=packages/pdf2fb2-lab/pyproject.toml,target=packages/pdf2fb2-lab/pyproject.toml \
    uv sync --locked --no-dev --no-install-workspace --package pdf2fb2
# pyproject лаборатории — только чтобы uv видел workspace целиком и проверил lock
COPY pyproject.toml uv.lock ./
COPY packages/pdf2fb2-lab/pyproject.toml ./packages/pdf2fb2-lab/
COPY packages/pdf2fb2 ./packages/pdf2fb2
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --package pdf2fb2

# конфиг сервиса — в образ (правило homeserver): ключ, журнал трат и кэш — в /secrets и /data
COPY docker/config.toml /app/config.toml
ENV PDF2FB2_CONFIG=/app/config.toml PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

EXPOSE 8000
HEALTHCHECK --interval=1m --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["pdf2fb2", "serve", "--data", "/data", "--port", "8000"]
