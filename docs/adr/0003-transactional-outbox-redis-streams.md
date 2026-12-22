# ADR-0003: Transactional outbox → Redis Streams

**Context.** Lesson events must reach WebSocket clients on any replica, survive
reconnects, and never announce something that was rolled back (or miss
something that committed).

**Decision.** State changes write an `outbox_events` row in the same
transaction. A relay publishes the rows to a per-lesson Redis Stream (`XADD
MAXLEN ~N`) and marks them published. Clients resume with `last_id`; if the gap
was trimmed the server sends `resync_required` and the client refetches over REST.

**Why Streams, not Pub/Sub.** Pub/Sub drops messages for disconnected
subscribers. Streams keep a bounded, ordered log with ids to resume from.

**Consequences.**
+ No dual-write bug; cross-replica fan-out; zero-loss reconnects (fault test
  with repeated forced reconnects).
− At-least-once delivery: consumers de-duplicate on `outbox_id`.
− Without Redis, an in-memory bus with identical semantics serves one process.
