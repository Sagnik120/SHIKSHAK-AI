// B4 (after): how long does a learner wait for "render accepted"?
//   k6 run -e RATE=20 bench/k6/b4_render_request.js
// Start the API with RENDER_WORKER_INPROCESS=false so this measures only the
// request path (202 + job id); workers drain the queue separately.
// The "before" number (synchronous render) comes from bench/render_sync_bench.py.
import http from 'k6/http';
import { check } from 'k6';
import { API, HOT_LESSON, SUMMARY_TREND_STATS, authHeaders, login, rateScenario } from './lib.js';

export const options = {
  scenarios: { b4: rateScenario(__ENV.RATE || 20, __ENV.DURATION || '60s', 20) },
  summaryTrendStats: SUMMARY_TREND_STATS,
  thresholds: { http_req_failed: ['rate<0.01'] },
  tags: { experiment: 'B4' },
};

export function setup() {
  return { token: login() };
}

export default function (data) {
  const key = `b4-${__VU}-${__ITER}-${Date.now()}`;
  const res = http.post(`${API}/lessons/${HOT_LESSON}/nodes/n1/renders`, '{}',
    authHeaders(data.token, { 'Idempotency-Key': key }));
  check(res, { '202 accepted': (r) => r.status === 202, 'has job id': (r) => !!r.json('job_id') });
}
