# Build from the repository root: docker build -f services/pseudonymizer/Dockerfile .
# Contains Presidio and the German spaCy model de_core_news_lg (pinned in uv.lock).
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs ./libs
COPY services ./services
RUN uv sync --frozen --no-dev --no-editable --package casepal-pseudonymizer

FROM python:3.12-slim
RUN useradd --uid 10001 --create-home casepal
COPY --from=build /opt/venv /opt/venv
COPY config /app/config
COPY services/pseudonymizer/recordings /app/recordings
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 \
    CASEPAL_PSEUDO_AZURE_RECORDING=/app/recordings/azure_pii_corpus.json
USER casepal
WORKDIR /app
EXPOSE 8000
CMD ["uvicorn", "--factory", "casepal_pseudo.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
