# Worker: procrastinate on Postgres (ADR-0008). Documents (Tesseract OCR, German), the nightly
# legal-source ingestion (ADR-0020) and the analysis reports (ADR-0021).
# Build from the repository root: docker build -f services/worker/Dockerfile .
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs ./libs
COPY services ./services
RUN uv sync --frozen --no-dev --no-editable --package casepal-api

FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-deu fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home casepal
COPY --from=build /opt/venv /opt/venv
COPY prompts /app/prompts
COPY config /app/config
ENV PATH=/opt/venv/bin:$PATH CASEPAL_PROMPTS_DIR=/app/prompts PYTHONUNBUFFERED=1
# /app belongs to root; the legal-source cache goes where casepal may write (lost on restart).
ENV CASEPAL_LEGAL_CACHE_DIR=/home/casepal/.cache/casepal-legal
USER casepal
WORKDIR /app
CMD ["sh", "-c", "python -m casepal_api.jobs ensure-schema && exec procrastinate --app=casepal_api.jobs.app worker --queues=documents,legal,analysis"]
