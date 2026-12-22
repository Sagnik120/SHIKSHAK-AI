# ADR-0004: Keyset pagination for event history

**Context.** A lesson can hold about 100k events. `OFFSET n` reads and discards n rows.

**Decision.** Cursor = opaque base64 of `(occurred_at, id)`. Query
`WHERE lesson_id=? AND (occurred_at,id) > (?,?) ORDER BY occurred_at,id LIMIT k`
on the composite index `(lesson_id, occurred_at, id)`. The offset form stays
on the old shape, marked deprecated.

**Evidence** (`docs/bench/B1_explain.md`, 1M rows, Postgres 16): page 1999 takes
21.5 ms with OFFSET+index and 0.039 ms with keyset. Without the index every page
costs 175–207 ms.

**Consequences.** No "jump to page N"; 74 MB of index per 1M events; a malformed
cursor is a 400 (`INVALID_CURSOR`), never a 500.
