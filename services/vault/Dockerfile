# Build from the repository root: docker build -f services/vault/Dockerfile .
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs ./libs
COPY services ./services
RUN uv sync --frozen --no-dev --no-editable --package casepal-vault

FROM python:3.12-slim
RUN useradd --uid 10001 --create-home casepal
COPY --from=build /opt/venv /opt/venv
COPY services/vault/alembic.ini /app/alembic.ini
COPY services/vault/migrations /app/migrations
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1
USER casepal
WORKDIR /app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn --factory casepal_vault.app:app --host 0.0.0.0 --port 8000 --no-access-log"]
