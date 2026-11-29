"""CasePal API (FastAPI): staff API, client intake entry, PII-safe access log."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.routing import Match

from casepal_api.routes import admin, export_api, intake, staff
from casepal_api.services import Services, build_services
from casepal_api.settings import ApiSettings
from casepal_core.logging import configure_logging, get_logger

_log = get_logger("api")

_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def _route_template(request: Request) -> str:
    """The route *template* (``/i/{token}``), never the concrete path, which can hold secrets."""
    matched = request.scope.get("route")  # set by FastAPI once a route was selected
    if matched is not None and isinstance(getattr(matched, "path", None), str):
        return str(matched.path)
    for route in request.app.router.routes:
        if not isinstance(getattr(route, "path", None), str):
            continue  # included routers are wrappers without a single path
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            return str(route.path)
    return "/unmatched"


def create_app(settings: ApiSettings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or ApiSettings()
    configure_logging()
    app = FastAPI(
        title="CasePal",
        docs_url=None if settings.env.is_deployed else "/docs",
        redoc_url=None,
        openapi_url=None if settings.env.is_deployed else "/openapi.json",
    )
    app.state.settings = settings
    app.state.services = services or build_services(settings)
    app.state.llm = app.state.services.llm
    app.include_router(staff.router)
    app.include_router(admin.router)
    app.include_router(export_api.router)
    app.include_router(intake.router)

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
            for name, value in _SECURITY_HEADERS.items():
                response.headers.setdefault(name, value)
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
