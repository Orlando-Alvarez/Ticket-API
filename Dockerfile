
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

FROM base AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /bin/

ENV UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md .python-version ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked \
    --no-dev \
    --no-install-project \
    --no-python-downloads

COPY app ./app

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked \
    --no-dev \
    --no-editable \
    --no-python-downloads

FROM base AS runtime

ENV PATH="/app/.venv/bin:$PATH"

COPY --from=builder /app/.venv /app/.venv

COPY alembic.ini ./
COPY alembic ./alembic

RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --create-home appuser

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
