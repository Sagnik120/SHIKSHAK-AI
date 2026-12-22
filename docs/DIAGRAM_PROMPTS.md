# Diagram prompts (for Gemini image generation)

Paste one prompt at a time. Shared style, added to every prompt so the set
looks consistent:

> **Style:** clean technical architecture diagram, flat vector, white background,
> thin dark-grey outlines, rounded rectangles, one accent colour (indigo #4F46E5)
> for the main path and amber (#F59E0B) for failure/retry paths, sans-serif
> labels (Inter), left-to-right flow, no 3D, no people, no logos, no gradients,
> 16:9, every label spelled exactly as given.

Image models often misspell text. Check every label, and regenerate or fix it in
any editor (Excalidraw, Figma) before using the image. Save the results to
`docs/images/` with the file names given.

---

### 1. System architecture → `docs/images/architecture.png`

Draw a system architecture diagram. Left: a box "Next.js frontend" with two
small inner tags "typed API client" and "resumable WebSocket". Arrow labelled
"HTTPS / WSS" to a box "nginx load balancer". nginx fans out to two identical
boxes "API replica 1 (FastAPI)" and "API replica 2 (FastAPI)". Both replicas
connect down to a cylinder "PostgreSQL 16" (inner labels: "lessons & events",
"render_jobs", "outbox", "idempotency keys") and to a cylinder "Redis 7" (inner
labels: "Streams", "cache", "rate limits"). Bottom: a box "Render workers +
outbox relay" with arrows "claim (SKIP LOCKED)" to PostgreSQL and "XADD events"
to Redis. Inside the workers box, a small pipeline: "TTS → Visuals → Avatar →
Compose". Right side: "Prometheus" scraping both API replicas via "/metrics",
with an arrow to "Grafana dashboard". [STYLE]

### 2. Durable render job lifecycle → `docs/images/render_job_state_machine.png`

Draw a state machine. States as rounded boxes: "queued", "running",
"succeeded", "succeeded (degraded: slides only)", "dead (DLQ)". Arrows:
"queued → running" labelled "worker claims, lease set"; "running → succeeded"
labelled "all stages done"; "running → succeeded (degraded)" labelled "avatar
timeout"; "running → queued" in amber labelled "failure: retry with jittered
backoff"; "running → queued" dashed amber labelled "lease expired (worker
crashed)"; "running → dead (DLQ)" in amber labelled "attempts exhausted";
"dead (DLQ) → queued" labelled "admin requeue". Small note near "running":
"heartbeat extends lease • fenced writes • stage checkpoints". [STYLE]

### 3. Transactional outbox → WebSocket → `docs/images/outbox_events_flow.png`

Draw a left-to-right sequence. Box "API request" → box "One DB transaction"
containing two stacked rows "lesson_events row" and "outbox_events row" (a
bracket labelled "atomic"). Arrow "poll (SKIP LOCKED)" from "Outbox relay" to
the outbox row. Relay → "Redis Stream lesson:{id}:events" labelled "XADD". Stream →
two boxes "API replica 1" and "API replica 2" labelled "XREAD". Each replica →
"Browser WebSocket" labelled "event {id, outbox_id}". Below the browser, a
small loop: "disconnect → backoff + jitter → reconnect with last_id → replay
gap → live". An amber side-path from the stream: "gap trimmed → resync_required
→ REST keyset fetch". [STYLE]

### 4. Idempotency key flow → `docs/images/idempotency_flow.png`

Draw a decision flowchart. Start "POST /renders + Idempotency-Key". Diamond
"key exists?". No → "insert key (in_progress)" → "do work" → "store response"
→ "201/202". Yes → diamond "same request hash?". No → amber "422 key reused".
Yes → diamond "status?". "in_progress" → amber "409 retry later";
"completed" → "replay stored response + Idempotent-Replayed: true". Side note:
"5xx → key released, client may retry". [STYLE]

### 5. Keyset vs OFFSET pagination → `docs/images/keyset_vs_offset.png`

Two panels side by side. Left, titled "OFFSET 99,900": a long horizontal strip
of grey row blocks, almost all crossed out with the label "read and discarded",
and the last small segment highlighted "50 rows returned". Under it: "21.5 ms
at page 1999". Right, titled "Keyset (occurred_at, id) > cursor": the same
strip, with an arrow labelled "index seek" jumping directly to a highlighted
segment "50 rows returned". Under it: "0.039 ms at any page". Footer: "1M
events, PostgreSQL 16, composite index (lesson_id, occurred_at, id)". [STYLE]

### 6. Benchmark results chart → `docs/images/benchmarks.png`

Better: make this one as a real chart from the numbers in `docs/BENCHMARKS.md`
(Google Sheets or matplotlib) instead of an image model, so the bars are
exact. If you still want a generated one: three small grouped bar charts with
titles "B1 deep page p95 (ms)": Offset 95.7, Keyset 37.0; "B2 lesson list
throughput (req/s)": N+1 44, Batched 174; "B3 retrieval work executed":
No cache 400, Cache 228. Grey for before, indigo for after, values printed
on the bars. [STYLE]

### 7. Failure modes → `docs/images/failure_modes.png`

Draw a 2-column grid of 6 cards. Each card has an amber title (the failure)
and an indigo line (the response): "Worker killed mid-render" → "lease expires,
another worker resumes from checkpoint"; "Redis down" → "local cache + memory
bus, API stays ready"; "Client retries POST" → "Idempotency-Key replays the
same job"; "WebSocket drops" → "reconnect with last_id, zero missed events";
"Avatar model slow" → "degrade to narrated slides"; "Job keeps failing" →
"dead-letter queue + admin requeue". [STYLE]

---

Embed them in the README "System Architecture" section, for example
`![Architecture](docs/images/architecture.png)`.
