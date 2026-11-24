"""PII-safe structured logging.

Rules (tested in ``tests/test_logging_no_pii.py``):

* Event names must be code constants matching ``[a-z0-9_.]+``; anything else is replaced.
* Only allowlisted keys are emitted, and each value must match the key's pattern (IDs, pseudonyms,
  enum-like codes, numbers). Everything else is dropped and only the key name is kept.
* Exceptions are reduced to the exception type and stack frames (file, line, function). The
  exception message is never logged, because messages often embed input values.
* Records from third-party loggers keep only their format template; the arguments are dropped.
"""

from __future__ import annotations

import contextlib
import logging
import re
import sys
import traceback
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any, TextIO

import structlog

_EVENT = re.compile(r"^[a-z0-9_.]{1,80}$")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CODE = re.compile(r"^[a-z0-9_.:-]{1,64}$")
_PSEUDONYM = re.compile(r"^\[?[A-Z][A-Z_]{0,30}_\d{1,4}\]?$")
_ROUTE = re.compile(r"^/[A-Za-z0-9_{}/.-]{0,200}$")
_METHOD = re.compile(r"^[A-Z]{3,7}$")

_Validator = Callable[[Any], bool]


def _matches(pattern: re.Pattern[str]) -> _Validator:
    return lambda v: isinstance(v, str) and pattern.fullmatch(v) is not None


def _is_number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _is_bool(v: Any) -> bool:
    return isinstance(v, bool)


def _list_of(check: _Validator) -> _Validator:
    return lambda v: isinstance(v, list | tuple) and len(v) <= 50 and all(check(x) for x in v)


_ALLOWED: Mapping[str, _Validator] = {
    # identifiers
    "case_id": _matches(_ID),
    "message_id": _matches(_ID),
    "document_id": _matches(_ID),
    "report_id": _matches(_ID),
    "invitation_id": _matches(_ID),
    "review_item_id": _matches(_ID),
    "request_id": _matches(_ID),
    "job_id": _matches(_ID),
    "pseudonym": _matches(_PSEUDONYM),
    "pseudonyms": _list_of(_matches(_PSEUDONYM)),
    # codes
    "component": _matches(_CODE),
    "status": _matches(_CODE),
    "reason": _matches(_CODE),
    "purpose": _matches(_CODE),
    "detector": _matches(_CODE),
    "entity_types": _list_of(_matches(_CODE)),
    "error_type": _matches(_CODE),
    "source": _matches(_CODE),
    "deployment": _matches(_CODE),
    "provider": _matches(_CODE),
    "env": _matches(_CODE),
    "logger": _matches(_CODE),
    "level": _matches(_CODE),
    # http
    "method": _matches(_METHOD),
    "route": _matches(_ROUTE),
    "status_code": _is_number,
    # numbers / flags
    "duration_ms": _is_number,
    "count": _is_number,
    "attempt": _is_number,
    "chars": _is_number,
    "input_tokens": _is_number,
    "output_tokens": _is_number,
    "fail_closed": _is_bool,
    # internal (set by processors below)
    "timestamp": _matches(re.compile(r"^[0-9T:.\-+Z]{10,40}$")),
    "frames": _list_of(
        _matches(re.compile(r"^[A-Za-z0-9_./\\-]{1,200}:\d{1,6}:[A-Za-z0-9_<>]{1,80}$"))
    ),
}

REDACTED = "[redacted]"


def _sanitise_exception(
    _logger: Any, _name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    exc_info = event_dict.pop("exc_info", None)
    event_dict.pop("exception", None)
    event_dict.pop("stack", None)
    if exc_info is True:
        exc_info = sys.exc_info()
    if isinstance(exc_info, BaseException):
        exc_info = (type(exc_info), exc_info, exc_info.__traceback__)
    if isinstance(exc_info, tuple) and exc_info[0] is not None:
        exc_type, _exc, tb = exc_info
        event_dict["error_type"] = _code_name(exc_type.__name__)
        event_dict["frames"] = [
            f"{_short_path(f.filename)}:{f.lineno}:{f.name}" for f in traceback.extract_tb(tb)
        ][-15:]
    return event_dict


def _code_name(name: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", name.lower())[:64] or "error"


def _short_path(path: str) -> str:
    parts = re.split(r"[\\/]", path)
    return "/".join(parts[-3:])


def _sanitise_foreign(
    _logger: Any, _name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    record = event_dict.get("_record")
    if isinstance(record, logging.LogRecord) and record.name != "casepal":
        # Keep the format template, drop the arguments (they carry data).
        template = record.msg if isinstance(record.msg, str) else type(record.msg).__name__
        event_dict["event"] = "foreign." + _code_name(record.name)
        event_dict["template_hash"] = hash(template) & 0xFFFFFFFF
        event_dict["logger"] = _code_name(record.name)
    return event_dict


def _enforce_allowlist(
    _logger: Any, _name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    out: dict[str, Any] = {}
    event = event_dict.get("event")
    out["event"] = event if isinstance(event, str) and _EVENT.fullmatch(event) else "invalid_event"
    dropped: list[str] = []
    for key, value in event_dict.items():
        if key in ("event", "_record", "_from_structlog"):
            continue
        if key == "template_hash" and _is_number(value):
            out[key] = value
            continue
        check = _ALLOWED.get(key)
        if check is not None and check(value):
            out[key] = value
        else:
            dropped.append(_code_name(key) if _ID.fullmatch(key) else "invalid_key")
    if dropped:
        out["redacted_keys"] = sorted(set(dropped))
    return out


_SHARED: list[Any] = [
    structlog.contextvars.merge_contextvars,
    structlog.processors.add_log_level,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
    _sanitise_exception,
    _sanitise_foreign,
    _enforce_allowlist,
]


class _SafeStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """The stdlib default ``handleError`` prints the raw message and its arguments to stderr —
    a leak path. This one writes a constant line instead."""

    def handleError(self, record: logging.LogRecord) -> None:
        with contextlib.suppress(Exception):  # never raise from logging
            self.stream.write('{"event": "logging.handler_error", "level": "error"}\n')


def configure_logging(level: int = logging.INFO, stream: TextIO | None = None) -> None:
    """Route structlog and stdlib logging through the same sanitising pipeline (JSON lines)."""
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[],
        processors=[
            *_SHARED,  # _enforce_allowlist also removes structlog's _record/_from_structlog
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
    )
    handler = _SafeStreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    # Libraries that log request URLs, SQL parameters or payloads are kept at WARNING.
    for noisy in (
        "httpx",
        "httpx2",
        "httpcore",
        "openai",
        "azure",
        "sqlalchemy.engine",
        "uvicorn.access",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    structlog.configure(
        processors=[structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )


def get_logger(component: str) -> Any:
    # Lazy proxy: resolves the configuration at first use, so module-level loggers created
    # before configure_logging() still go through the sanitising pipeline.
    return structlog.get_logger("casepal", component=component)


# Safe default before configure_logging() runs: never structlog's dev renderer, which would print
# every field unfiltered.
structlog.configure(
    processors=[*_SHARED, structlog.processors.JSONRenderer(ensure_ascii=False)],
    logger_factory=structlog.PrintLoggerFactory(),
    cache_logger_on_first_use=False,
)
