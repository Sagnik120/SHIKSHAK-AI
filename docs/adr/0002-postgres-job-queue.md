# ADR-0002: Render queue in Postgres, not a broker

**Context.** Avatar rendering takes from seconds to minutes and used to run
inside the request. It needs retries, a dead-letter queue, progress reporting,
crash recovery and no duplicate renders.

**Options.** (a) Celery/RabbitMQ, (b) SQS, (c) a `render_jobs` table claimed
with `FOR UPDATE SKIP LOCKED`.

**Decision.** (c). Enqueue happens in the same transaction as the outbox event,
so a job is never created without its event or the other way round. Job state
can be queried with SQL (admin DLQ view), and the queue needs no extra service
on free tiers. Leases, heartbeats and fenced updates give crash recovery
without exactly-once claims from the broker.

**Consequences.**
+ One source of truth; a partial index keeps the claim fast as history grows.
+ Fault test: SIGKILL a worker mid-job, another finishes it, with no duplicate video.
− Polling latency (the worker poll interval) and DB load grow with workers.
  Revisit past roughly 100s of jobs/s or more than about 20 workers; LISTEN/NOTIFY
  is the cheap next step.
