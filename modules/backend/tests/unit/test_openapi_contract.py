"""The CI contract check catches breaking changes and allows additive ones."""
import copy
import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[4] / "scripts" / "openapi_contract.py"
_spec = importlib.util.spec_from_file_location("openapi_contract", _PATH)
contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contract)

BASE = {
    "paths": {
        "/api/v1/lessons/{id}": {
            "get": {
                "parameters": [{"in": "path", "name": "id", "required": True}],
                "responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/L"}}}}},
            },
            "post": {
                "requestBody": {"content": {"application/json": {"schema": {
                    "properties": {"topic": {}, "level": {}}, "required": ["topic"]}}}},
                "responses": {"201": {}},
            },
        }
    },
    "components": {"schemas": {"L": {"properties": {"id": {}, "title": {}}}}},
}


def _mut(fn):
    spec = copy.deepcopy(BASE)
    fn(spec)
    return contract.breaking_changes(BASE, spec)


def test_identical_spec_has_no_breaking_changes():
    assert contract.breaking_changes(BASE, copy.deepcopy(BASE)) == []


def test_additive_changes_are_allowed():
    def add(s):
        s["paths"]["/api/v1/new"] = {"get": {"responses": {"200": {}}}}
        s["components"]["schemas"]["L"]["properties"]["extra"] = {}
        s["paths"]["/api/v1/lessons/{id}"]["get"]["parameters"].append({"in": "query", "name": "x"})
    assert _mut(add) == []


@pytest.mark.parametrize("mutation, expected", [
    (lambda s: s["paths"].pop("/api/v1/lessons/{id}"), "removed path"),
    (lambda s: s["paths"]["/api/v1/lessons/{id}"].pop("post"), "removed operation"),
    (lambda s: s["components"]["schemas"]["L"]["properties"].pop("title"), "lost field 'title'"),
    (lambda s: s["paths"]["/api/v1/lessons/{id}"]["get"]["parameters"].append(
        {"in": "query", "name": "must", "required": True}), "new required query parameter"),
    (lambda s: s["paths"]["/api/v1/lessons/{id}"]["post"]["requestBody"]["content"]["application/json"]
        ["schema"]["required"].append("level"), "request field 'level' became required"),
    (lambda s: s["paths"]["/api/v1/lessons/{id}"]["post"]["responses"].pop("201"), "response 201 removed"),
])
def test_breaking_changes_are_reported(mutation, expected):
    problems = _mut(mutation)
    assert any(expected in p for p in problems), problems


def test_committed_spec_matches_the_app():
    """The committed docs/api/openapi.json has no breaking drift from the code."""
    import json

    committed = json.loads((_PATH.parents[1] / "docs" / "api" / "openapi.json").read_text())
    from modules.backend.src.main import app

    assert contract.breaking_changes(committed, app.openapi()) == []
