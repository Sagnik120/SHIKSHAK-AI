"""OpenAPI contract: export the spec, and fail CI on breaking changes.

    python scripts/openapi_contract.py export   # writes docs/api/openapi.json (commit it)
    python scripts/openapi_contract.py check    # compares the live app to the committed spec

`check` exits 1 when the current API would break an existing client:
  * a path or an operation (method) was removed
  * a new REQUIRED query/path/header parameter or request-body field appeared
  * a field was removed from a 2xx response schema
  * a response status code that clients may rely on disappeared (2xx only)
Additive changes (new endpoints, new optional params, new response fields)
pass. This is the "additive only; deprecate -> stop reading -> remove" rule in
DESIGN.md, enforced by a machine instead of a code review.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = ROOT / "docs" / "api" / "openapi.json"
METHODS = ("get", "post", "put", "patch", "delete")


def current_spec() -> dict:
    os.environ.setdefault("SECRET_KEY", "openapi-export-only")
    os.environ.setdefault("WARM_GRADER", "false")
    os.environ.setdefault("SEED_DEFAULT_USERS", "false")
    os.environ.setdefault("GEMINI_API_KEY", "")
    from modules.backend.src.main import app

    return app.openapi()


def _resolve(spec: dict, schema: dict, depth: int = 0) -> dict:
    if depth > 8 or not isinstance(schema, dict):
        return {}
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return _resolve(spec, spec.get("components", {}).get("schemas", {}).get(name, {}), depth + 1)
    for key in ("allOf", "anyOf", "oneOf"):
        if key in schema:
            merged: dict = {"properties": {}, "required": []}
            for part in schema[key]:
                r = _resolve(spec, part, depth + 1)
                merged["properties"].update(r.get("properties", {}))
                if key == "allOf":
                    merged["required"] += r.get("required", [])
            return merged
    return schema


def _props(spec, schema) -> tuple[set, set]:
    s = _resolve(spec, schema or {})
    return set(s.get("properties", {})), set(s.get("required", []))


def breaking_changes(old: dict, new: dict) -> list[str]:
    problems: list[str] = []
    for path, old_item in old.get("paths", {}).items():
        new_item = new.get("paths", {}).get(path)
        if new_item is None:
            problems.append(f"removed path {path}")
            continue
        for method in METHODS:
            if method not in old_item:
                continue
            op_old, op_new = old_item[method], new_item.get(method)
            where = f"{method.upper()} {path}"
            if op_new is None:
                problems.append(f"removed operation {where}")
                continue
            old_params = {(p["in"], p["name"]) for p in op_old.get("parameters", [])}
            for p in op_new.get("parameters", []):
                if p.get("required") and (p["in"], p["name"]) not in old_params:
                    problems.append(f"{where}: new required {p['in']} parameter '{p['name']}'")
            ob = op_old.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            nb = op_new.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if nb:
                old_props, old_req = _props(old, ob) if ob else (set(), set())
                _new_props, new_req = _props(new, nb)
                for field in sorted(new_req - old_req):
                    problems.append(f"{where}: request field '{field}' became required")
            for code, resp in op_old.get("responses", {}).items():
                if not str(code).startswith("2"):
                    continue
                new_resp = op_new.get("responses", {}).get(code)
                if new_resp is None:
                    problems.append(f"{where}: response {code} removed")
                    continue
                os_ = resp.get("content", {}).get("application/json", {}).get("schema")
                ns_ = new_resp.get("content", {}).get("application/json", {}).get("schema")
                if os_ and ns_:
                    old_fields, _ = _props(old, os_)
                    new_fields, _ = _props(new, ns_)
                    for field in sorted(old_fields - new_fields):
                        problems.append(f"{where}: response {code} lost field '{field}'")
    return problems


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    spec = current_spec()
    if cmd == "export":
        SPEC.parent.mkdir(parents=True, exist_ok=True)
        SPEC.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n")
        print(f"Wrote {SPEC.relative_to(ROOT)} ({len(spec['paths'])} paths)")
        return 0
    if not SPEC.exists():
        print("No committed spec yet: run `python scripts/openapi_contract.py export`", file=sys.stderr)
        return 1
    problems = breaking_changes(json.loads(SPEC.read_text()), spec)
    if problems:
        print("BREAKING API CHANGES (clients built on the committed spec would fail):")
        for p in problems:
            print(f"  - {p}")
        print("\nIf intended: deprecate first, ship clients, then remove and re-export.")
        return 1
    drift = json.dumps(spec, sort_keys=True) != json.dumps(json.loads(SPEC.read_text()), sort_keys=True)
    print("No breaking changes." + (" (Additive changes found: re-export and commit the spec.)" if drift else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
