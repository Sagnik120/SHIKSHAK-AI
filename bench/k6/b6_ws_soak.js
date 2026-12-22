// B6: WebSocket soak with forced reconnects. Counts missed / duplicate events.
//
//   1. API: ACCESS_TOKEN_TTL_MIN=60 (one token outlives the soak), REDIS_URL set
//      for the 2-replica variant (both replicas behind Nginx).
//   2. python bench/ws_publisher.py --lessons 20 --rate 1      (1 event/s per lesson)
//   3. k6 run -e SOCKETS=200 -e LESSONS=20 -e DURATION=30m -e RECONNECT_SEC=45 bench/k6/b6_ws_soak.js
//
// Every socket force-closes itself every RECONNECT_SEC (+ jitter) and resumes
// with last_id. The publisher stamps a per-lesson sequence number, so a gap in
// the sequence a client sees is a missed event. Target: missed_events = 0.
import exec from 'k6/execution';
import ws from 'k6/ws';
import { check, sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';
import { BASE, SUMMARY_TREND_STATS, login } from './lib.js';

const fixture = JSON.parse(open('../.fixture.json'));
const LESSONS = fixture.bench_lessons.slice(0, Number(__ENV.LESSONS || 20));
const RECONNECT_MS = Number(__ENV.RECONNECT_SEC || 45) * 1000;
const WS_BASE = BASE.replace(/^http/, 'ws');

const missed = new Counter('missed_events');
const duplicates = new Counter('duplicate_events');
const received = new Counter('events_received');
const reconnects = new Counter('reconnects');
const resyncs = new Counter('resync_required');
const deliveryLag = new Trend('event_delivery_lag_ms', true);

export const options = {
  scenarios: {
    soak: {
      executor: 'constant-vus',
      vus: Number(__ENV.SOCKETS || 200),
      duration: __ENV.DURATION || '30m',
      gracefulStop: '10s',
    },
  },
  summaryTrendStats: SUMMARY_TREND_STATS,
  thresholds: { missed_events: ['count==0'] },
  tags: { experiment: 'B6' },
};

export function setup() {
  return { token: login() };
}

export default function (data) {
  const lesson = LESSONS[(__VU - 1) % LESSONS.length];
  let lastId = null;
  let expected = null; // next sequence number we should see

  // Each loop iteration is one connection; the VU reconnects until the test ends.
  while (exec.scenario.progress < 0.99) {
    const url = `${WS_BASE}/api/v1/ws/lessons/${lesson}/events?token=${data.token}` + (lastId ? `&last_id=${lastId}` : '');
    const res = ws.connect(url, {}, (socket) => {
      socket.on('message', (raw) => {
        const msg = JSON.parse(raw);
        if (msg.type === 'ping') {
          socket.send(JSON.stringify({ type: 'pong' }));
        } else if (msg.type === 'resync_required') {
          resyncs.add(1);
        } else if (msg.type === 'event' && msg.event === 'bench_tick') {
          const seq = msg.data.payload.seq;
          received.add(1);
          if (msg.data.payload.sent_ms) deliveryLag.add(Date.now() - msg.data.payload.sent_ms);
          if (expected !== null && seq > expected) missed.add(seq - expected);
          if (expected !== null && seq < expected) duplicates.add(1);
          expected = expected === null ? seq + 1 : Math.max(expected, seq + 1);
          lastId = msg.id;
        }
      });
      // Forced disconnect, like a mobile network switch or a replica restart.
      socket.setTimeout(() => socket.close(), RECONNECT_MS * (0.75 + Math.random() / 2));
    });
    check(res, { 'ws upgraded (101)': (r) => r && r.status === 101 });
    reconnects.add(1);
    sleep(0.2 + Math.random() * 0.8); // reconnect backoff with jitter
  }
}
