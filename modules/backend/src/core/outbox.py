"""Transactional outbox and its relay to the event stream.

Writers call :func:`record` inside the same DB transaction as the state change.
If the transaction rolls back, the event never existed; if it commits, the
relay is guaranteed to publish it eventually.

Delivery is **at-least-once**: the relay can crash after ``XADD`` and before
marking the row published, so a row may be published twice. Every event
carries ``outbox_id`` and consumers (the WS client) dedupe on it.

Multiple relays (one per API replica) are safe on PostgreSQL: each claims a
batch with ``FOR UPDATE SKIP LOCKED``, so no two relays publish the same row
concurrently.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from modules.backend.src.core import event_bus, metrics
from modules.backend.src.db.base import IS_POSTGRES, SessionLocal
from modules.backend.src.db.models import OutboxEvent

logger = logging.getLogger(__name__)

RELAY_INTERVAL_SEC = 0.1
RETENTION = timedelta(days=1)


def record(db: Session, topic: str, event_type: str, payload: Optional[dict] = None) -> OutboxEvent:
    """Stage an event in the caller's transaction (no commit here)."""
    row = OutboxEvent(topic=topic, event_type=event_type, payload=payload or {})
    db.add(row)
    return row


def relay_once(batch: int = 200) -> int:
    """Publish one batch of unpublished events; returns how many were sent."""
    with SessionLocal() as db:
        query = (
            select(OutboxEvent)
            .where(OutboxEvent.published_at.is_(None))
            .order_by(OutboxEvent.id)
            .limit(batch)
        )
        if IS_POSTGRES:
            query = query.with_for_update(skip_locked=True)
        rows = db.scalars(query).all()
        if not rows:
            return 0
        now = datetime.now(timezone.utc)
        sent = 0
        for row in rows:
            data = dict(row.payload or {})
            data["outbox_id"] = row.id
            try:
                event_bus.get_bus().publish(row.topic, row.event_type, data)
            except Exception:
                # Leave it unpublished; the next tick retries.
                row.attempts += 1
                logger.warning("Outbox publish failed for row %s", row.id, exc_info=True)
                break
            row.published_at = now
            sent += 1
        db.commit()
        metrics.OUTBOX_RELAYED.inc(sent)
        return sent


def pending_count() -> int:
    with SessionLocal() as db:
        return int(db.scalar(select(func.count()).select_from(OutboxEvent)
                             .where(OutboxEvent.published_at.is_(None))) or 0)


def purge_published(older_than: timedelta = RETENTION) -> int:
    cutoff = datetime.now(timezone.utc) - older_than
    with SessionLocal() as db:
        result = db.execute(
            delete(OutboxEvent).where(OutboxEvent.published_at.is_not(None), OutboxEvent.published_at < cutoff)
        )
        db.commit()
        return result.rowcount or 0


async def relay_forever(stop: asyncio.Event) -> None:
    """Background relay loop (runs in the API process or a worker)."""
    loop = asyncio.get_running_loop()
    ticks = 0
    while not stop.is_set():
        try:
            sent = await loop.run_in_executor(None, relay_once)
            ticks += 1
            if ticks % 600 == 0:  # about once a minute when idle
                await loop.run_in_executor(None, purge_published)
                metrics.OUTBOX_LAG.set(await loop.run_in_executor(None, pending_count))
        except Exception:
            logger.warning("Outbox relay tick failed", exc_info=True)
            sent = 0
        if not sent:
            try:
                await asyncio.wait_for(stop.wait(), RELAY_INTERVAL_SEC)
            except asyncio.TimeoutError:
                pass
