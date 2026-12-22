"""Repo-wide pytest setup (runs before any app module loads .env).

Tests never call the real Gemini API: the key is blanked and adapter tests
mock the HTTP layer. Their mocked "calls" must not wait on the real 10/min
window, so the adapter's limiter is swapped for a no-op here, and the window
state goes to a throwaway directory. The limiter itself is tested directly.
"""
import os
import tempfile

import pytest

os.environ["RATE_LIMIT_STATE_DIR"] = tempfile.mkdtemp(prefix="shikshak_test_ratelimit_")
os.environ["GEMINI_API_KEY"] = ""


class _NoWait:
    def acquire(self, *_a, **_k):
        return 0.0


@pytest.fixture(autouse=True)
def _no_rate_limit_wait_for_mocked_calls(monkeypatch):
    from modules.ai_agent_orchestration.src.adapters import gemini_adapter
    monkeypatch.setattr(gemini_adapter, "limiter", lambda _name: _NoWait())
