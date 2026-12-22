"""Per-request correlation id.

Every request gets an ``X-Request-ID`` (taken from Nginx / the client when it
is well formed, generated otherwise). It is stored in a ContextVar so log
records, error bodies and outgoing events can all carry it without threading
it through every function signature.
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from contextvars import ContextVar

REQUEST_ID_HEADER = "X-Request-ID"
_VALID = re.compile(r"^[A-Za-z0-9._\-]{8,128}$")

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


def new_request_id() -> str:
    """Time-ordered, URL-safe id (ULID-like: ms timestamp + randomness)."""
    return f"{int(time.time() * 1000):013x}{uuid.uuid4().hex[:16]}"


def accept_or_generate(incoming: str | None) -> str:
    """Trust an upstream id only if it looks like one (no log injection)."""
    if incoming and _VALID.match(incoming):
        return incoming
    return new_request_id()


def current_request_id() -> str:
    return request_id_var.get()


class RequestIdLogFilter(logging.Filter):
    """Adds ``%(request_id)s`` to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        record.request_id = request_id_var.get()
        return True
