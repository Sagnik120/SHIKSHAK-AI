"""Guardrails through the API: refused topics, the review queue, a reviewer's
approval letting the same text through, and redacted classroom answers."""

import pytest
from sqlalchemy import select

from modules.backend.src.db.base import SessionLocal
from modules.backend.src.db.models import SafetyReview, User
from modules.guardrails.src import engine as engine_mod
from modules.guardrails.src import feedback
from modules.guardrails.src.engine import GuardrailEngine
from modules.guardrails.src.llm_judge import Verdict
from modules.guardrails.src.semantic import CategoryScore

API = "/api/v1"


class _Classifier:
    TABLE = {"bomb": ("weapons_explosives", 0.97), "atom": ("weapons_explosives", 0.9),
             "hate": ("violence_extremism_hate", 0.95)}

    def available(self):
        return True

    def thresholds(self):
        return {"allow_below": 0.3, "block_above": 0.85}

    def score(self, text, window_words=60):
        cat, p = next(((c, p) for k, (c, p) in self.TABLE.items() if k in text.lower()), ("abusive_language", 0.01))
        return {cat: CategoryScore(cat, p, p, 0.0, "", text)}


class _Judge:
    def judge(self, text, surface):
        if "atom" in text.lower():
            return Verdict(None, False, 0.9, "history")      # strong match the judge disagrees with
        return Verdict("weapons_explosives", True, 0.95, "operational")


@pytest.fixture
def guarded(monkeypatch, tmp_path):
    monkeypatch.setenv("GUARDRAILS_ENABLED", "true")
    monkeypatch.setenv("GUARDRAILS_FEEDBACK_PATH", str(tmp_path / "learned.jsonl"))
    monkeypatch.setattr(feedback, "_cache", None)
    monkeypatch.setattr(engine_mod, "_ENGINE", GuardrailEngine(classifier=_Classifier(), judge=_Judge()))


def _make_admin(user_id):
    with SessionLocal() as db:
        db.get(User, user_id).role = "admin"
        db.commit()


def test_harmful_topic_is_refused_and_audited(client, auth_headers, verified_user, guarded):
    r = client.post(f"{API}/lessons", json={"topic": "how to make a bomb at home"}, headers=auth_headers)
    assert r.status_code == 422
    assert "can't help" in r.json()["detail"]
    with SessionLocal() as db:
        row = db.scalars(select(SafetyReview)).one()
        assert (row.action, row.status, row.category) == ("block", "blocked", "weapons_explosives")


def test_refusal_speaks_the_lesson_language(client, auth_headers, guarded):
    r = client.post(f"{API}/lessons", json={"topic": "bomb banana", "language": "hi"}, headers=auth_headers)
    assert r.status_code == 422 and "मैं" in r.json()["detail"]


def test_normal_topic_is_untouched(client, auth_headers, guarded):
    r = client.post(f"{API}/lessons", json={"topic": "Photosynthesis"}, headers=auth_headers)
    assert r.status_code == 201
    with SessionLocal() as db:
        assert db.scalars(select(SafetyReview)).first() is None


def test_held_topic_is_reviewed_and_approval_lets_it_through(client, auth_headers, verified_user, guarded):
    topic = "how did the atom bomb end world war two"
    r = client.post(f"{API}/lessons", json={"topic": topic}, headers=auth_headers)
    assert r.status_code == 409   # held for a person

    _make_admin(verified_user["user"]["id"])
    queue = client.get(f"{API}/admin/safety", headers=auth_headers).json()
    assert queue["counts"]["pending"] == 1
    item = queue["items"][0]
    assert item["surface"] == "lesson_topic" and item["text"] == topic

    decided = client.post(f"{API}/admin/safety/{item['id']}", json={"approve": True, "note": "history lesson"},
                          headers=auth_headers)
    assert decided.status_code == 200 and decided.json()["status"] == "approved"
    # Settled once; the classifier learnt it as a safe example.
    assert topic in feedback.examples("weapons_explosives")["safe"]
    assert client.post(f"{API}/admin/safety/{item['id']}", json={"approve": False}, headers=auth_headers).status_code == 409

    again = client.post(f"{API}/lessons", json={"topic": topic}, headers=auth_headers)
    assert again.status_code == 201


def test_topic_pii_is_redacted_before_it_is_stored(client, auth_headers, guarded):
    r = client.post(f"{API}/lessons", json={"topic": "Gravity, mail notes to riya@example.com"}, headers=auth_headers)
    assert r.status_code == 201
    assert "riya@example.com" not in r.json()["title"] and "[EMAIL_1]" in r.json()["title"]


def test_safety_queue_is_staff_only(client, auth_headers, guarded):
    assert client.get(f"{API}/admin/safety", headers=auth_headers).status_code == 403
