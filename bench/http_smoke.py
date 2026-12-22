"""Quick HTTP latency check without k6 (closed-loop, Python + httpx).

    python bench/http_smoke.py b1 --mode offset --depth 50
    python bench/http_smoke.py b1 --mode keyset --depth 50
    python bench/http_smoke.py b2

For sanity checks while developing. The numbers that go on a resume come
from k6 (open-model arrival rate, 3-run medians): a closed loop slows its own
request rate when the server slows down, which hides queueing delay
("coordinated omission"), so this tool UNDER-states tail latency.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def _pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


async def _run(url_fn, headers, concurrency, duration):
    lat, errors = [], 0
    end = time.perf_counter() + duration
    async with httpx.AsyncClient(timeout=30) as client:
        async def worker():
            nonlocal errors
            while time.perf_counter() < end:
                t0 = time.perf_counter()
                r = await client.get(url_fn(), headers=headers)
                lat.append((time.perf_counter() - t0) * 1000)
                errors += r.status_code >= 400
        await asyncio.gather(*(worker() for _ in range(concurrency)))
    return {"requests": len(lat), "rps": round(len(lat) / duration, 1), "errors": errors,
            "p50_ms": round(statistics.median(lat), 2), "p95_ms": round(_pct(lat, 95), 2),
            "p99_ms": round(_pct(lat, 99), 2)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("experiment", choices=["b1", "b2"])
    ap.add_argument("--mode", default="keyset", choices=["keyset", "offset"])
    ap.add_argument("--depth", type=int, default=50)
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--duration", type=float, default=15)
    args = ap.parse_args()
    fx = json.loads((ROOT / "bench" / ".fixture.json").read_text())
    api = f"{args.base}/api/v1"
    token = httpx.post(f"{api}/auth/login", json={"email": fx["email"], "password": fx["password"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    if args.experiment == "b1":
        base = f"{api}/lessons/{fx['hot_lesson_id']}/events?limit=50"
        if args.mode == "offset":
            url = f"{base}&offset={(args.depth - 1) * 50}"
        else:
            cursor = None
            for _ in range(args.depth - 1):
                cursor = httpx.get(base + (f"&cursor={cursor}" if cursor else ""), headers=headers).json()["next_cursor"]
            url = base + (f"&cursor={cursor}" if cursor else "")
        label = f"B1 {args.mode} page {args.depth}"
    else:
        url = f"{api}/lessons?limit=50"
        label = "B2 lesson list"
    httpx.get(url, headers=headers)  # warm-up
    result = asyncio.run(_run(lambda: url, headers, args.concurrency, args.duration))
    result["label"] = label
    print(json.dumps(result))


if __name__ == "__main__":
    main()
