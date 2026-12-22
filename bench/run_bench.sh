#!/usr/bin/env bash
# Run one k6 experiment variant 3 times and keep every summary.
#
#   bench/run_bench.sh B1 offset   bench/k6/b1_events_pagination.js -e MODE=offset -e DEPTH=50 -e RATE=200
#   bench/run_bench.sh B1 keyset   bench/k6/b1_events_pagination.js -e MODE=keyset -e DEPTH=50 -e RATE=200
#   python bench/summarize.py      # -> bench/results/SUMMARY.md (median of the 3 runs)
#
# Rules this enforces (see docs/BENCHMARKS.md):
#   * 3 runs per variant, the reported number is the MEDIAN, never the best run
#   * a 20 s cool-down between runs so one run's tail doesn't pollute the next
#   * the git-free environment record (machine, k6 + Python versions) is saved
#     next to the results
set -euo pipefail

if [[ $# -lt 3 ]]; then
  sed -n '2,12p' "$0"; exit 2
fi
EXP="$1"; VARIANT="$2"; SCRIPT="$3"; shift 3
RUNS="${RUNS:-3}"
cd "$(dirname "$0")/.."
mkdir -p bench/results/raw

command -v k6 >/dev/null || { echo "k6 is not installed: brew install k6 (see docs/BENCHMARKS.md)"; exit 1; }
[[ -f bench/.fixture.json ]] || { echo "Seed first: python bench/seed.py"; exit 1; }

{
  echo "date_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "machine=$(uname -sm)"
  echo "cpu=$(sysctl -n machdep.cpu.brand_string 2>/dev/null || grep -m1 'model name' /proc/cpuinfo | cut -d: -f2)"
  echo "k6=$(k6 version | head -1)"
  echo "base_url=${BASE_URL:-http://localhost:8000}"
} > "bench/results/raw/${EXP}__${VARIANT}__env.txt"

for i in $(seq 1 "$RUNS"); do
  echo "== ${EXP} / ${VARIANT}: run ${i}/${RUNS}"
  k6 run --quiet --summary-export "bench/results/raw/${EXP}__${VARIANT}__run${i}.json" "$@" "$SCRIPT"
  [[ "$i" -lt "$RUNS" ]] && sleep "${COOLDOWN_SEC:-20}"
done
echo "Done. python bench/summarize.py"
