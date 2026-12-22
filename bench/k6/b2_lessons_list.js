// B2: the lesson list (dashboard cards) at RATE requests/s.
//   Server started with LESSON_LIST_STRATEGY=naive   -> before (N+1 queries)
//   Server started with LESSON_LIST_STRATEGY=batched -> after  (constant queries)
// Restart the API between the two runs; nothing else changes.
import http from 'k6/http';
import { API, SUMMARY_TREND_STATS, authHeaders, login, ok, rateScenario } from './lib.js';

export const options = {
  scenarios: { b2: rateScenario(__ENV.RATE || 100, __ENV.DURATION || '60s') },
  summaryTrendStats: SUMMARY_TREND_STATS,
  thresholds: { http_req_failed: ['rate<0.01'] },
  tags: { experiment: 'B2', strategy: __ENV.STRATEGY || 'unknown' },
};

export function setup() {
  return { token: login() };
}

export default function (data) {
  ok(http.get(`${API}/lessons?limit=50`, authHeaders(data.token)), 'lesson list');
}
