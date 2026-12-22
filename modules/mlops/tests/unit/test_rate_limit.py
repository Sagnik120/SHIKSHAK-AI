"""Gemini free tier allows 15 requests/minute; we never exceed 10."""

import threading

import pytest

from modules.mlops.src import rate_limit


def test_shared_window_caps_calls_per_minute(tmp_path, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_STATE_DIR", str(tmp_path))
    lim = rate_limit.SharedWindowLimiter("t", per_minute=3, max_wait_sec=0)
    for _ in range(3):
        lim.acquire()
    with pytest.raises(rate_limit.RateLimited):
        lim.acquire()
    # Another process sees the same window.
    assert rate_limit.SharedWindowLimiter("t", per_minute=3, max_wait_sec=0).used() == 3


@pytest.mark.parametrize("env_rpm", ["500", "15", "11"])
def test_gemini_never_above_ten_per_minute(monkeypatch, tmp_path, env_rpm):
    monkeypatch.setenv("RATE_LIMIT_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_RATE_LIMIT_RPM", env_rpm)
    monkeypatch.setenv("LLM_RATE_LIMIT_HARD_MAX", "1000")  # ignored: the ceiling is in code
    rate_limit.reset()
    try:
        assert rate_limit.limiter("gemini").limit == rate_limit.GEMINI_MAX_RPM == 10
    finally:
        rate_limit.reset()


def test_parallel_callers_share_ten_slots(monkeypatch, tmp_path):
    monkeypatch.setenv("RATE_LIMIT_STATE_DIR", str(tmp_path))
    limiters = [rate_limit.SharedWindowLimiter("gemini", 10, max_wait_sec=0) for _ in range(4)]  # 4 "processes"
    ok = []

    def worker(lim):
        for _ in range(10):
            try:
                lim.acquire()
                ok.append(1)
            except rate_limit.RateLimited:
                pass

    ts = [threading.Thread(target=worker, args=(l,)) for l in limiters]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ok) == 10


def test_lower_env_value_is_respected(monkeypatch, tmp_path):
    monkeypatch.setenv("RATE_LIMIT_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_RATE_LIMIT_RPM", "5")
    rate_limit.reset()
    try:
        assert rate_limit.limiter("gemini").limit == 5
    finally:
        rate_limit.reset()
