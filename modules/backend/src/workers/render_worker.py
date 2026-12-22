"""Render worker process.

    python -m modules.backend.src.workers.render_worker --threads 2

Run one or more of these next to the API (with RENDER_WORKER_INPROCESS=false
on the API) to scale rendering independently of request handling. Workers
coordinate only through the database (leases + SKIP LOCKED), so any number
can run on any number of machines. The worker also runs the outbox relay
unless --no-relay is given.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import threading

from modules.backend.src.workers import render_queue

logger = logging.getLogger("render_worker")


def _runner_factory():
    # Import lazily: building the avatar pipeline loads fonts, ffmpeg, models.
    from modules.avatar_voice.src.service import AvatarVoiceService

    return render_queue.PipelineRunner(AvatarVoiceService())


def build_pool(threads: int | None = None) -> render_queue.RenderWorkerPool:
    if threads is None:
        try:
            threads = max(1, int(os.getenv("RENDER_WORKERS", "2")))
        except ValueError:
            threads = 2
    return render_queue.RenderWorkerPool(_runner_factory, threads=threads)


def main() -> None:  # pragma: no cover - process entrypoint
    parser = argparse.ArgumentParser(description="Shikshak AI render worker")
    parser.add_argument("--threads", type=int, default=None)
    parser.add_argument("--no-relay", action="store_true", help="don't run the outbox relay here")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    from modules.backend.src.db.base import init_db

    init_db()
    pool = build_pool(args.threads).start()
    stop = threading.Event()

    def _shutdown(*_a):
        logger.info("Shutting down: finishing claims, leases will lapse for in-flight jobs")
        stop.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    if args.no_relay:
        stop.wait()
    else:
        from modules.backend.src.core import outbox

        async def _relay():
            relay_stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, lambda: (stop.wait(), loop.call_soon_threadsafe(relay_stop.set)))
            await outbox.relay_forever(relay_stop)

        asyncio.run(_relay())
    pool.stop()


if __name__ == "__main__":  # pragma: no cover
    main()
