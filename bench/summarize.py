"""Turn k6 --summary-export files into a median-of-3 table.

    python bench/summarize.py                 # reads bench/results/raw/*.json
Files are named  <experiment>__<variant>__run<k>.json  by run_bench.sh.
Writes bench/results/SUMMARY.md and SUMMARY.json.
"""
from __future__ import annotations

import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "bench" / "results" / "raw"
NAME = re.compile(r"^(?P<exp>[^_]+(?:_[^_]+)*)__(?P<variant>.+)__run(?P<run>\d+)\.json$")


def _metric(summary: dict, name: str, stat: str):
    m = summary.get("metrics", {}).get(name)
    if not m:
        return None
    if "values" in m:  # k6 >= 0.4x JSON shape
        m = m["values"]
    return m.get(stat)


def main() -> int:
    files = sorted(RAW.glob("*.json"))
    if not files:
        print(f"No k6 summaries in {RAW}. Run bench/run_bench.sh first.", file=sys.stderr)
        return 1
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for f in files:
        m = NAME.match(f.name)
        if m:
            groups[(m["exp"], m["variant"])].append(json.loads(f.read_text()))

    rows = []
    for (exp, variant), runs in sorted(groups.items()):
        def med(name, stat):
            vals = [v for v in (_metric(r, name, stat) for r in runs) if v is not None]
            return round(statistics.median(vals), 2) if vals else None

        rows.append({
            "experiment": exp, "variant": variant, "runs": len(runs),
            "p50_ms": med("http_req_duration", "med"), "p95_ms": med("http_req_duration", "p(95)"),
            "p99_ms": med("http_req_duration", "p(99)"), "rps": med("http_reqs", "rate"),
            "error_rate": med("http_req_failed", "rate"),
            "missed_events": med("missed_events", "count"), "duplicate_events": med("duplicate_events", "count"),
            "logical_requests": med("logical_requests", "count"), "client_retries": med("client_retries", "count"),
        })

    cols = ["experiment", "variant", "runs", "p50_ms", "p95_ms", "p99_ms", "rps", "error_rate",
            "missed_events", "logical_requests", "client_retries"]
    lines = ["# k6 results (median of runs)", "", "| " + " | ".join(cols) + " |",
             "|" + "---|" * len(cols)]
    for r in rows:
        lines.append("| " + " | ".join("" if r[c] is None else str(r[c]) for c in cols) + " |")
    out = ROOT / "bench" / "results"
    (out / "SUMMARY.md").write_text("\n".join(lines) + "\n")
    (out / "SUMMARY.json").write_text(json.dumps(rows, indent=2))
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
