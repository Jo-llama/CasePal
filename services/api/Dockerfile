# Build from the repository root: docker build -f services/api/Dockerfile .
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs ./libs
COPY services ./services
RUN uv sync --frozen --no-dev --no-editable --package casepal-api

FROM python:3.12-slim
# fonts-dejavu-core: Unicode font for the PDF report export („ “ § – ✓)
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home casepal
COPY --from=build /opt/venv /opt/venv
COPY prompts /app/prompts
COPY config/templates /app/config/templates
COPY config/legal /app/config/legal
COPY config/demo /app/config/demo
COPY services/api/alembic.ini /app/alembic.ini
COPY services/api/migrations /app/migrations
WORKDIR /app
ENV PATH=/opt/venv/bin:$PATH CASEPAL_PROMPTS_DIR=/app/prompts PYTHONUNBUFFERED=1
USER casepal
WORKDIR /app
EXPOSE 8000
# --no-access-log: uvicorn's access log prints full paths (which may contain link tokens).
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn --factory casepal_api.main:app --host 0.0.0.0 --port 8000 --no-access-log --proxy-headers"]
