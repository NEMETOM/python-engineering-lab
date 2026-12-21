"""Layer C: each REST API's OpenAPI document still matches its snapshot, and
documents a schema for every JSON response."""

import json

import pytest
from shared.testing.openapi_contract import untyped_json_responses

from contract_registry import HTTP_APIS
from openapi_snapshot import (
    SNAPSHOT_DIR,
    classify_openapi,
    normalize_openapi,
    render,
    snapshot_path,
)

_HOW_TO_UPDATE = (
    "If the change is intended, run `python schema_snapshot.py --update` from "
    "fixflux/tests/contracts and commit the snapshot with the change. For a "
    "BREAKING change, tell the API's clients first (reporting-api's feed is "
    "public)."
)


@pytest.mark.parametrize("name", sorted(HTTP_APIS))
def test_api_matches_its_openapi_snapshot(name):
    path = snapshot_path(name)
    assert path.exists(), f"no OpenAPI snapshot for {name}. {_HOW_TO_UPDATE}"

    current = normalize_openapi(HTTP_APIS[name].load().openapi())
    recorded = json.loads(path.read_text(encoding="utf-8"))

    if current != recorded:
        changes = "\n".join(
            f"  {label:<10} {what}"
            for label, what in classify_openapi(recorded, current)
        )
        pytest.fail(
            f"{name} API differs from its snapshot:\n{changes}\n{_HOW_TO_UPDATE}"
        )
    assert path.read_text(encoding="utf-8") == render(current)


@pytest.mark.parametrize("name", sorted(HTTP_APIS))
def test_every_json_response_documents_a_schema(name):
    # Without a response model FastAPI documents {} ("anything"): a client, or
    # a response check, validating against that proves nothing.
    assert untyped_json_responses(HTTP_APIS[name].load().openapi()) == []


def test_every_api_snapshot_belongs_to_a_registered_api():
    names = {snapshot_path(n).name for n in HTTP_APIS}
    orphans = sorted(p.name for p in SNAPSHOT_DIR.glob("*.json") if p.name not in names)
    assert not orphans, f"OpenAPI snapshots without an API in the registry: {orphans}"
