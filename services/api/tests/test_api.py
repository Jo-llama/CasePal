from __future__ import annotations

import io
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from casepal_api.main import create_app
from casepal_core.logging import configure_logging
from casepal_core.settings import Settings


@pytest.fixture
def app() -> FastAPI:
    return create_app(Settings(_env_file=None))  # type: ignore[call-arg]


@pytest.fixture
def log_stream(app: FastAPI) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(stream=stream)
    return stream


def test_healthz(app: FastAPI) -> None:
    response = TestClient(app).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers["X-Request-ID"]


def test_access_log_uses_route_template_not_path(app: FastAPI, log_stream: io.StringIO) -> None:
    @app.get("/i/{token}")
    async def entry(token: str) -> dict[str, str]:
        return {"ok": "yes"}

    secret = "q8Zt3sYV1kq9xYz-SECRET-TOKEN"
    TestClient(app).get(f"/i/{secret}?otp=123456")
    TestClient(app).get(f"/nope/{secret}")
    out = log_stream.getvalue()
    assert '"route": "/i/{token}"' in out
    assert '"route": "/unmatched"' in out
    assert secret not in out
    assert "123456" not in out


def test_unhandled_errors_do_not_leak_details(app: FastAPI, log_stream: io.StringIO) -> None:
    @app.get("/boom")
    async def boom() -> None:
        raise ValueError("IBAN DE89 3704 0044 0532 0130 00 ungültig")

    response = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 500
    assert response.json() == {"error": "internal_error"}
    assert "DE89" not in response.text
    assert "DE89" not in log_stream.getvalue()
    logging.getLogger().handlers.clear()
