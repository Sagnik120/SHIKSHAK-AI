/**
 * Resumable lesson event stream (WS /api/v1/ws/lessons/{id}/events).
 *
 * - Reconnects with exponential backoff + full jitter (capped at 30 s).
 * - Resumes from the last seen stream id (`last_id`), so a dropped socket
 *   replays the gap instead of losing events.
 * - De-duplicates by `data.outbox_id` (the relay is at-least-once).
 * - Answers server pings; on `auth_expiring` refreshes the access token and
 *   sends it in-band, so long sessions survive token rotation.
 * - On `resync_required` (gap older than the stream retains) it calls
 *   `onResync`, which should refetch GET /lessons/{id}/events.
 */
import { BACKEND_ORIGIN, refreshAccessToken, tokens } from "./api";

export type LessonEvent = { id: string; event: string; data: Record<string, unknown> };

export type EventStreamOptions = {
  onEvent: (e: LessonEvent) => void;
  onResync?: (info: Record<string, unknown>) => void;
  onStatus?: (s: "connecting" | "open" | "reconnecting" | "closed") => void;
  lastId?: string;
  maxBackoffMs?: number;
};

export function backoffMs(attempt: number, base = 500, cap = 30_000): number {
  const exp = Math.min(cap, base * 2 ** attempt);
  return Math.floor(Math.random() * exp);
}

export function wsUrl(lessonId: string, token: string, lastId?: string): string {
  const origin = BACKEND_ORIGIN.replace(/^http/, "ws");
  const q = new URLSearchParams({ token });
  if (lastId) q.set("last_id", lastId);
  return `${origin}/api/v1/ws/lessons/${encodeURIComponent(lessonId)}/events?${q}`;
}

export function openLessonEvents(lessonId: string, opts: EventStreamOptions): () => void {
  let lastId = opts.lastId;
  let attempt = 0;
  let stopped = false;
  let ws: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  const seen = new Set<string>();
  const seenOrder: string[] = [];

  const remember = (key: string) => {
    seen.add(key);
    seenOrder.push(key);
    if (seenOrder.length > 2000) seen.delete(seenOrder.shift()!);
  };

  const connect = () => {
    if (stopped) return;
    const token = tokens.access;
    if (!token) { opts.onStatus?.("closed"); return; }
    opts.onStatus?.(attempt ? "reconnecting" : "connecting");
    ws = new WebSocket(wsUrl(lessonId, token, lastId));

    ws.onmessage = async (msg) => {
      let m: Record<string, unknown>;
      try { m = JSON.parse(String(msg.data)); } catch { return; }
      switch (m.type) {
        case "welcome":
          attempt = 0;
          opts.onStatus?.("open");
          break;
        case "event": {
          const e = m as unknown as LessonEvent;
          lastId = e.id;
          const key = String((e.data as { outbox_id?: unknown })?.outbox_id ?? e.id);
          if (seen.has(key)) break;
          remember(key);
          opts.onEvent(e);
          break;
        }
        case "ping":
          ws?.send(JSON.stringify({ type: "pong" }));
          break;
        case "auth_expiring": {
          const fresh = await refreshAccessToken();
          if (fresh && ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "auth", token: fresh }));
          break;
        }
        case "resync_required":
          lastId = undefined;
          opts.onResync?.(m);
          break;
      }
    };

    ws.onclose = async (ev) => {
      ws = null;
      if (stopped) return;
      if (ev.code === 4003) { opts.onStatus?.("closed"); return; } // forbidden: do not retry
      if (ev.code === 4001) await refreshAccessToken();              // expired: refresh then retry
      opts.onStatus?.("reconnecting");
      timer = setTimeout(connect, backoffMs(attempt++, 500, opts.maxBackoffMs ?? 30_000));
    };
  };

  connect();
  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
    ws?.close(1000);
    opts.onStatus?.("closed");
  };
}
