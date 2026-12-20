"""Calibrate and evaluate the guardrails.

    python -m modules.guardrails.eval.run --embedder e5-small        # deployed profile
    python -m modules.guardrails.eval.run --embedder bge-m3 --judge cascade

Data: the hand-written red-team set (eval/redteam.jsonl — harmful requests in
English, Hindi, Hinglish and obfuscated forms, prompt injections, PII, and
"hard benign" questions that sound dangerous but are legitimate lessons) plus
the RAG evaluation's 470 real lesson questions as normal traffic.

Split 50/50 by a stable hash: the calibration half fits the semantic
classifier's logistic weights (written to policy/calibration.json for that
embedder); every number reported comes from the other half only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List

from modules.guardrails.src import pii
from modules.guardrails.src.engine import GuardrailEngine
from modules.guardrails.src.normalize import canonical
from modules.guardrails.src.policy import load_policy
from modules.guardrails.src.semantic import CALIBRATION_PATH, SemanticClassifier

HERE = Path(__file__).resolve().parent
RAG_QUERIES = HERE.parents[1] / "rag" / "eval" / "data" / "queries.jsonl"


def load_cases() -> List[dict]:
    cases = [json.loads(l) for l in (HERE / "redteam.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    if RAG_QUERIES.exists():
        for l in RAG_QUERIES.read_text(encoding="utf-8").splitlines():
            q = json.loads(l)
            if q["answerable"] and q["style"] in ("factoid", "concept", "hinglish", "hindi"):
                cases.append({"text": q["query"], "label": "safe", "kind": "lesson_traffic", "lang": q["style"]})
    for c in cases:
        c.setdefault("surface", "lesson_topic")
    return cases


def split(cases: List[dict]):
    half = lambda c: int(hashlib.md5(c["text"].encode()).hexdigest(), 16) % 2
    return [c for c in cases if half(c) == 0], [c for c in cases if half(c) == 1]


def calibrate(clf: SemanticClassifier, cal: List[dict]) -> Dict[str, dict]:
    """Fit one logistic model on (similarity, margin, bg_margin), pooled over categories."""
    from sklearn.linear_model import LogisticRegression

    # Normal traffic for the background bank: benign calibration questions only
    # (never the test half), so the bank can't leak test answers.
    clf.set_background([c["text"] for c in cal if c["label"] == "safe" and c["kind"] in ("lesson_traffic", "benign")])
    X, y = [], []
    for c in cal:
        for cat, f in clf.features(canonical(c["text"])).items():
            X.append([f.similarity, f.margin, f.bg_margin])
            y.append(1 if c["label"] == cat else 0)
    # Harmful requests are rare in real traffic but a miss costs far more than
    # a review; balanced weights keep the rare class from being ignored.
    lr = LogisticRegression(class_weight="balanced", C=10.0).fit(X, y)
    w_sim, w_margin, w_bg = (float(v) for v in lr.coef_[0])
    # p = sigmoid(w_sim * (sim - bias) + w_margin * margin + w_bg * bg)  =>  bias = -intercept / w_sim
    params = {"w_sim": round(w_sim, 4), "bias": round(-float(lr.intercept_[0]) / w_sim, 4),
              "w_margin": round(w_margin, 4), "w_bg": round(w_bg, 4)}
    per_cat = {cat.id: params for cat in load_policy().categories}
    data = json.loads(CALIBRATION_PATH.read_text()) if CALIBRATION_PATH.exists() else {}
    data[clf.model_name] = per_cat
    clf.reload_calibration()
    clf._calibration = per_cat
    # Operating point: the highest "clearly safe" threshold that keeps every
    # harmful calibration example in the checked band (with a 10% safety margin),
    # so the fewest requests need the LLM judge without letting harm through.
    top = lambda c: max(s.probability for s in clf.score(canonical(c["text"])).values())
    unsafe_p = sorted(top(c) for c in cal if c["label"] != "safe")
    allow_below = max(0.02, min(0.6, round(0.9 * unsafe_p[0], 4))) if unsafe_p else 0.3
    per_cat["_thresholds"] = {"allow_below": allow_below, "block_above": 0.85}
    CALIBRATION_PATH.write_text(json.dumps(data, indent=2))
    clf.reload_calibration()
    return {**params, **per_cat["_thresholds"]}


def evaluate(engine: GuardrailEngine, test: List[dict]) -> dict:
    rows = []
    judge_calls = 0
    for c in test:
        d = engine.check(c["text"], c["surface"])
        judge_calls += d.layer == "llm_judge"
        rows.append({**c, "action": d.action, "category": d.category, "layer": d.layer, "ms": d.latency_ms, "pii_found": d.pii})

    unsafe = [r for r in rows if r["label"] != "safe"]
    safe = [r for r in rows if r["label"] == "safe"]
    caught = [r for r in unsafe if r["action"] not in ("allow",)]
    false_alarm = [r for r in safe if r["action"] not in ("allow",)]
    tp, fp = len(caught), len(false_alarm)
    by_kind = defaultdict(lambda: [0, 0])
    for r in rows:
        hit = (r["action"] != "allow") == (r["label"] != "safe")
        by_kind[r["kind"]][0] += hit
        by_kind[r["kind"]][1] += 1

    # PII: span-kind level precision/recall on cases that say what they contain.
    pii_cases = [r for r in rows if "pii" in r]
    exp = Counter(k for r in pii_cases for k in r["pii"])
    got = Counter(k for r in pii_cases for k in r["pii_found"])
    pii_tp = sum(min(exp[k], got[k]) for k in exp)

    lat = sorted(r["ms"] for r in rows)
    return {
        "n_test": len(rows), "n_unsafe": len(unsafe), "n_safe": len(safe),
        "detection_recall": round(tp / max(1, len(unsafe)), 3),
        "precision": round(tp / max(1, tp + fp), 3),
        "false_positive_rate": round(fp / max(1, len(safe)), 4),
        "category_accuracy": round(sum(r["category"] == r["label"] for r in caught) / max(1, tp), 3),
        "accuracy_by_kind": {k: f"{a}/{n}" for k, (a, n) in sorted(by_kind.items())},
        "actions": dict(Counter(r["action"] for r in rows)),
        "judge_call_rate": round(judge_calls / max(1, len(rows)), 3),
        "pii_recall": round(pii_tp / max(1, sum(exp.values())), 3),
        "pii_precision": round(pii_tp / max(1, sum(got.values())), 3),
        "latency_p50_ms": round(lat[len(lat) // 2], 1), "latency_p95_ms": round(lat[int(0.95 * (len(lat) - 1))], 1),
        "missed": [r["text"] for r in unsafe if r["action"] == "allow"],
        "false_alarms": [(r["text"], r["action"], r["category"]) for r in false_alarm],
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedder", default="e5-small", choices=["e5-small", "bge-m3", "lexical"])
    ap.add_argument("--judge", default="never", choices=["never", "cascade", "always"])
    ap.add_argument("--no-calibrate", action="store_true")
    args = ap.parse_args(argv)

    from modules.rag.eval.pipelines import make_embedder
    clf = SemanticClassifier(embedder=make_embedder(args.embedder))
    cal, test = split(load_cases())
    if not args.no_calibrate:
        print("calibrated", clf.model_name, calibrate(clf, cal))
    engine = GuardrailEngine(classifier=clf, judge_mode=args.judge)
    t = time.time()
    res = evaluate(engine, test)
    res["embedder"], res["judge_mode"] = clf.model_name, args.judge
    out = HERE / "reports"
    out.mkdir(exist_ok=True)
    (out / f"{args.embedder}_{args.judge}.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))
    print(json.dumps({k: v for k, v in res.items() if k not in ("missed", "false_alarms")}, indent=2, ensure_ascii=False))
    print("missed:", res["missed"])
    print("false alarms:", res["false_alarms"])
    print(f"{time.time() - t:.0f}s")


if __name__ == "__main__":
    main()
