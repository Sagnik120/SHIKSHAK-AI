// Shared helpers for the Shikshak AI k6 benchmarks.
import http from 'k6/http';
import { check, fail } from 'k6';

export const BASE = __ENV.BASE_URL || 'http://localhost:8000';
export const API = `${BASE}/api/v1`;
const fixture = JSON.parse(open('../.fixture.json'));
export const HOT_LESSON = fixture.hot_lesson_id;

// One login per test run (setup), never per iteration: the login endpoint is
// rate limited on purpose, and we are not benchmarking bcrypt.
export function login() {
  const res = http.post(`${API}/auth/login`, JSON.stringify({ email: fixture.email, password: fixture.password }),
    { headers: { 'Content-Type': 'application/json' } });
  if (res.status !== 200) fail(`login failed: ${res.status} ${res.body}`);
  return res.json('access_token');
}

export function authHeaders(token, extra = {}) {
  return { headers: Object.assign({ Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, extra) };
}

export function ok(res, name) {
  return check(res, { [`${name} 2xx`]: (r) => r.status >= 200 && r.status < 300 });
}

// Arrival-rate (open-model) load: the server can't slow the client down by
// being slow, so latency under load is measured honestly.
export function rateScenario(rate, duration, preAllocatedVUs = 50) {
  return {
    executor: 'constant-arrival-rate',
    rate: Number(rate),
    timeUnit: '1s',
    duration,
    preAllocatedVUs,
    maxVUs: preAllocatedVUs * 4,
  };
}

// `--summary-export` / handleSummary consumers read these.
export const SUMMARY_TREND_STATS = ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'];
