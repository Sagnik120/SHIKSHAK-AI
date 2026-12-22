"""Opaque keyset cursors.

A cursor is base64url(JSON) of the sort key of the last row on the page,
e.g. ``{"t": "2026-12-22T10:00:00.123456+00:00", "i": 41231}``. Clients must
treat it as opaque. Tampering is harmless: every query is also filtered by
the caller's ownership, so a forged cursor can only page through your own rows.

Why not OFFSET: ``OFFSET 5000`` makes the database walk and discard 5000 rows
on every request, so latency grows with page depth. A keyset predicate
``(t, i) < (:t, :i)`` on a matching index is one range scan at any depth.
Tie-break on the primary key so rows sharing a timestamp are never skipped
or repeated.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any, Optional

from modules.backend.src.core.errors import AppError, ErrorCode

MAX_LIMIT = 100
DEFAULT_LIMIT = 50


def encode_cursor(values: dict[str, Any]) -> str:
    raw = json.dumps(values, separators=(",", ":"), default=str).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: Optional[str], required: tuple[str, ...]) -> Optional[dict[str, Any]]:
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        if not isinstance(values, dict) or any(k not in values for k in required):
            raise ValueError("missing keys")
        return values
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise AppError(400, ErrorCode.INVALID_CURSOR, "The pagination cursor is invalid or expired.") from exc


def parse_ts(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise AppError(400, ErrorCode.INVALID_CURSOR, "The pagination cursor is invalid or expired.") from exc


def page(items: list, next_cursor: Optional[str]) -> dict:
    return {"items": items, "next_cursor": next_cursor, "has_more": next_cursor is not None}
