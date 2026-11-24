"""casepal API (FastAPI). M1: health endpoint, PII-safe access log, generic error handling."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.routing import Match

from casepal_core.logging import configure_logging, get_logger
from casepal_core.settings import Settings
from casepal_llm import build_llm_client

_log = get_logger("api")


def _route_template(request: Request) -> str:
    """The route *template* (``/i/{token}``), never the concrete path, which can hold secrets."""
    for route in request.app.router.routes:
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            return str(getattr(route, "path", "unmatched"))
    return "/unmatched"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging()
    app = FastAPI(
        title="casepal",
        docs_url=None if settings.env.is_deployed else "/docs",
        redoc_url=None,
        openapi_url=None if settings.env.is_deployed else "/openapi.json",
    )
    app.state.settings = settings
    app.state.llm = build_llm_client(settings)

    @app.middleware("http")
    async def access_log(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = uuid.uuid4().hex
        started = time.monotonic()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            _log.info(
                "http.request",
                request_id=request_id,
                method=request.method,
                route=_route_template(request),
                status_code=status_code,
                duration_ms=round((time.monotonic() - started) * 1000),
            )

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        _log.error("http.unhandled_exception", route=_route_template(request), exc_info=exc)
        return JSONResponse({"error": "internal_error"}, status_code=500)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "env": settings.env.value}

    return app


def app() -> FastAPI:  # uvicorn --factory casepal_api.main:app
    return create_app()
