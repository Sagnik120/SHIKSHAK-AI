// B1: lesson timeline page DEPTH pages deep, at RATE requests/s.
//   k6 run -e MODE=offset -e DEPTH=50 -e RATE=200 bench/k6/b1_events_pagination.js   (before)
//   k6 run -e MODE=keyset -e DEPTH=50 -e RATE=200 bench/k6/b1_events_pagination.js   (after)
// One variable changes between runs: the pagination strategy.
import http from 'k6/http';
import { API, HOT_LESSON, SUMMARY_TREND_STATS, authHeaders, login, ok, rateScenario } from './lib.js';

const MODE = __ENV.MODE || 'keyset';
const DEPTH = Number(__ENV.DEPTH || 50);
const LIMIT = 50;

export const options = {
  scenarios: { b1: rateScenario(__ENV.RATE || 200, __ENV.DURATION || '60s') },
  summaryTrendStats: SUMMARY_TREND_STATS,
  thresholds: { http_req_failed: ['rate<0.01'] },
  tags: { experiment: 'B1', mode: MODE, depth: String(DEPTH) },
};

export function setup() {
  const token = login();
  let cursor = null;
  if (MODE === 'keyset') {
    // A real client reaches page N by following next_cursor N-1 times.
    for (let p = 1; p < DEPTH; p++) {
      const url = `${API}/lessons/${HOT_LESSON}/events?limit=${LIMIT}` + (cursor ? `&cursor=${cursor}` : '');
      cursor = http.get(url, authHeaders(token)).json('next_cursor');
    }
  }
  return { token, cursor };
}

export default function (data) {
  const base = `${API}/lessons/${HOT_LESSON}/events?limit=${LIMIT}`;
  const url = MODE === 'offset'
    ? `${base}&offset=${(DEPTH - 1) * LIMIT}`
    : base + (data.cursor ? `&cursor=${data.cursor}` : '');
  ok(http.get(url, authHeaders(data.token)), 'events page');
}
