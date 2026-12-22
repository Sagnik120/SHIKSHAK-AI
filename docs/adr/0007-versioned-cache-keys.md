# ADR-0007: Versioned cache keys + single-flight for retrieval

**Decision.** Key = `rag:{doc}:v{global}.{doc_version}:{sha256(normalised query + retrieval params)}`.
Re-indexing a document bumps its version, so stale entries become unreachable
and expire by TTL. No pattern deletes. On a miss, a `SET NX PX` lock lets one
caller compute while others wait briefly. Redis errors trip a circuit breaker
and fall back to an in-process LRU.

**Evidence** (`bench/results/B3_rag_cache.json`): repeated-query p95 goes from
1.297 ms to 0.025 ms, and 43% of retrieval work is saved at a 40% repeat rate.
Overall p95 is unchanged because misses dominate the tail. This is stated in the
benchmark doc rather than hidden.
