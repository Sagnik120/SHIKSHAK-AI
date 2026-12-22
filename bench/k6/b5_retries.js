// B5: client retries (up to 5x) against a server that loses 5% of responses
// AFTER committing the work (CHAOS_DROP_RESPONSE_RATE=0.05 on the API).
//   k6 run -e MODE=naive      bench/k6/b5_retries.js   (before: new key per attempt = no idempotency)
//   k6 run -e MODE=idempotent bench/k6/b5_retries.js   (after: same key on every retry)
// Then: python bench/count_jobs.py --since <start> compares jobs created with
// the `logical_requests` counter printed by k6. Duplicates = jobs - logical.
import http from 'k6/http';
import { sleep } from 'k6';
import { Counter } from 'k6/metrics';
import { API, HOT_LESSON, SUMMARY_TREND_STATS, authHeaders, login, rateScenario } from './lib.js';

const MODE = __ENV.MODE || 'idempotent';
const logical = new Counter('logical_requests');
const retries = new Counter('client_retries');
const gaveUp = new Counter('gave_up');

export const options = {
  scenarios: { b5: rateScenario(__ENV.RATE || 10, __ENV.DURATION || '60s', 20) },
  summaryTrendStats: SUMMARY_TREND_STATS,
  tags: { experiment: 'B5', mode: MODE },
};

export function setup() {
  return { token: login() };
}

export default function (data) {
  const base = `b5-${MODE}-${__VU}-${__ITER}-${Date.now()}`;
  logical.add(1);
  for (let attempt = 0; attempt < 5; attempt++) {
    const key = MODE === 'idempotent' ? base : `${base}-try${attempt}`;
    const res = http.post(`${API}/lessons/${HOT_LESSON}/nodes/n2/renders`, '{}',
      authHeaders(data.token, { 'Idempotency-Key': key }));
    if (res.status === 202) return;
    retries.add(1);
    sleep(Math.min(2, 0.1 * 2 ** attempt) * (0.5 + Math.random() / 2)); // backoff + jitter
  }
  gaveUp.add(1);
}
