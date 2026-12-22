# B1 (database level): OFFSET vs keyset pagination

Measured 2026-12-21 20:24 UTC with `python bench/explain.py` on PostgreSQL 16.2, arm64 / Darwin. Dataset: 1,000,000 lesson_events, hot lesson with 100,199 events, page size 50. Each cell is the median of 5 warm `EXPLAIN (ANALYZE, BUFFERS)` runs (execution time only; network/ORM excluded).

| Page | OFFSET | A: OFFSET, no composite index | B: OFFSET + index | C: keyset + index | C buffers |
|---:|---:|---:|---:|---:|---:|
| 1 | 0 | 175.192 ms | 0.012 ms | 0.013 ms | 54 |
| 10 | 450 | 187.182 ms | 0.114 ms | 0.032 ms | 8 |
| 50 | 2,450 | 206.777 ms | 0.17 ms | 0.008 ms | 5 |
| 200 | 9,950 | 199.799 ms | 0.656 ms | 0.01 ms | 7 |
| 1000 | 49,950 | 15.674 ms | 14.565 ms | 0.008 ms | 6 |
| 1999 | 99,900 | 21.329 ms | 21.528 ms | 0.039 ms | 11 |

Index size `ix_lesson_events_keyset`: **74 MB** (the trade-off: storage + extra work per INSERT).

Raw plans: `docs/bench/plans/`.
