# syntax=docker/dockerfile:1

FROM python:3.11-slim AS base

ENV TZ=Asia/Taipei \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata ca-certificates \
    && ln -snf /usr/share/zoneinfo/Asia/Taipei /etc/localtime \
    && echo "Asia/Taipei" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/


FROM base AS web

RUN uv sync --frozen --no-dev --extra web

EXPOSE 8080

CMD ["uv", "run", "--no-sync", "auto-apply-web"]


FROM base AS worker

RUN uv sync --frozen --no-dev --extra worker \
    && uv run --no-sync playwright install --with-deps chromium

CMD ["uv", "run", "--no-sync", "auto-apply-worker"]
