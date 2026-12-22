"""One error envelope for every 4xx/5xx the API returns.

    {"error": {"code": "LESSON_NOT_FOUND", "message": "...", "request_id": "...", "details": {}},
     "detail": "..."}

``detail`` duplicates ``message`` so clients written against the original
``{"detail": ...}`` shape (the Next.js and Expo apps) keep working: the change
is purely additive (see DESIGN.md, "Contract evolution").
"""
from __future__ import annotations

import logging
from enum import Enum
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from modules.backend.src.core.request_context import REQUEST_ID_HEADER, current_request_id

logger = logging.getLogger(__name__)


class ErrorCode(str, Enum):
    """Stable, documented error codes. Clients branch on these, never on text."""

    BAD_REQUEST = "BAD_REQUEST"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    LESSON_NOT_FOUND = "LESSON_NOT_FOUND"
    DOCUMENT_NOT_FOUND = "DOCUMENT_NOT_FOUND"
    RENDER_JOB_NOT_FOUND = "RENDER_JOB_NOT_FOUND"
    CONFLICT = "CONFLICT"
    IDEMPOTENCY_KEY_REUSED = "IDEMPOTENCY_KEY_REUSED"
    IDEMPOTENCY_IN_PROGRESS = "IDEMPOTENCY_IN_PROGRESS"
    INVALID_CURSOR = "INVALID_CURSOR"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


_STATUS_DEFAULT_CODE = {
    400: ErrorCode.BAD_REQUEST,
    401: ErrorCode.UNAUTHENTICATED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    409: ErrorCode.CONFLICT,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.RATE_LIMITED,
    502: ErrorCode.UPSTREAM_ERROR,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}


class AppError(HTTPException):
    """An HTTPException that carries a machine-readable code and details."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode | str,
        message: str,
        details: Optional[dict] = None,
        headers: Optional[dict] = None,
    ):
        super().__init__(status_code=status_code, detail=message, headers=headers)
        self.code = code.value if isinstance(code, ErrorCode) else str(code)
        self.details = details or {}


def error_body(status_code: int, message: str, code: Optional[str] = None,
               details: Optional[dict] = None) -> dict:
    resolved = code or _STATUS_DEFAULT_CODE.get(status_code, ErrorCode.INTERNAL_ERROR if status_code >= 500 else ErrorCode.BAD_REQUEST)
    if isinstance(resolved, ErrorCode):
        resolved = resolved.value
    return {
        "error": {
            "code": resolved,
            "message": message,
            "request_id": current_request_id(),
            "details": details or {},
        },
        # Back-compat for clients that read `detail`.
        "detail": message,
    }


def _response(status_code: int, body: dict, headers: Optional[dict] = None) -> JSONResponse:
    out = dict(headers or {})
    out[REQUEST_ID_HEADER] = current_request_id()
    return JSONResponse(status_code=status_code, content=body, headers=out)


def _message_of(detail: Any) -> tuple[str, dict]:
    if isinstance(detail, str):
        return detail, {}
    if isinstance(detail, dict):
        msg = str(detail.get("message") or detail.get("detail") or "Request failed")
        return msg, {k: v for k, v in detail.items() if k not in ("message", "detail")}
    return "Request failed", {"raw": detail}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_request: Request, exc: AppError):
        return _response(exc.status_code, error_body(exc.status_code, str(exc.detail), exc.code, exc.details),
                         exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException):
        message, details = _message_of(exc.detail)
        return _response(exc.status_code, error_body(exc.status_code, message, details=details),
                         getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError):
        """First field error as a readable sentence + the full list in details."""
        errors = exc.errors()
        if errors:
            first = errors[0]
            field = ".".join(str(p) for p in first.get("loc", []) if p not in ("body", "query"))
            message = first.get("msg", "Invalid input")
            message = f"{field}: {message}" if field else message
        else:
            message = "Invalid request."
        fields = [
            {"loc": [str(p) for p in e.get("loc", [])], "msg": e.get("msg"), "type": e.get("type")}
            for e in errors[:20]
        ]
        return _response(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_body(422, message, ErrorCode.VALIDATION_ERROR.value, {"fields": fields}),
        )

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception):
        # Never leak internals; the request id lets an operator find the trace.
        logger.exception("Unhandled error: %s", exc)
        return _response(
            500,
            error_body(500, "Something went wrong on our side. Please try again.",
                       ErrorCode.INTERNAL_ERROR.value),
        )
