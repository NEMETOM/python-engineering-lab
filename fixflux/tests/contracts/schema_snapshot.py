"""Snapshot the JSON schema of every Kafka message model (layer A).

A snapshot is a model's ``model_json_schema()`` reduced to what defines the
contract, written to ``snapshots/<name>.json``. The test fails on any
difference, and labels each one so the reviewer knows what kind of change it is:

  BREAKING    a field was removed, became required, was added as required, or
              changed type. Messages valid before may now be rejected.
  REVIEW      a constraint, enum, format or default changed. Whether that is
              breaking depends on direction (tighter for a consumer, wider for
              a producer), so a person has to decide.
  COMPATIBLE  a new optional field, or a required field became optional.

Update the snapshots on purpose, after reading the labels:

    python schema_snapshot.py --update     (from fixflux/tests/contracts)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic.types import AllowInfNan

SNAPSHOT_DIR = Path(__file__).resolve().parent / "snapshots"

# Documentation only: a reworded title or docstring is not a contract change.
_DROPPED_KEYS = {"title", "description"}
# A field whose schema differs only in these keys is a REVIEW change.
_TYPE_KEYS = {"type", "anyOf", "$ref", "items", "allOf", "oneOf"}


def _strip_docs(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip_docs(v) for k, v in node.items() if k not in _DROPPED_KEYS}
    if isinstance(node, list):
        return [_strip_docs(v) for v in node]
    return node


def normalize(model: type[BaseModel]) -> dict[str, Any]:
    """The contract-relevant part of a model's JSON schema, deterministic."""
    schema = _strip_docs(model.model_json_schema())
    if "$defs" in schema:
        raise ValueError(
            f"{model.__name__} nests other models; extend normalize() before "
            "snapshotting it"
        )
    fields = schema.get("properties", {})
    # JSON schema has no keyword for allow_inf_nan=False, yet it is a real
    # constraint (it keeps inf prices out of trade-store and reporting).
    for name, info in model.model_fields.items():
        key = info.alias or name
        if any(
            isinstance(m, AllowInfNan) and m.allow_inf_nan is False
            for m in info.metadata
        ):
            fields[key]["x-allow-inf-nan"] = False
    return {
        "additionalProperties": schema.get("additionalProperties", True),
        "fields": fields,
        "required": sorted(schema.get("required", [])),
    }


def render(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True) + "\n"


def classify(old: dict[str, Any], new: dict[str, Any]) -> list[tuple[str, str]]:
    """Every difference between two snapshots as (label, explanation)."""
    changes: list[tuple[str, str]] = []
    old_fields, new_fields = old["fields"], new["fields"]
    old_req, new_req = set(old["required"]), set(new["required"])

    for name in sorted(old_fields.keys() - new_fields.keys()):
        changes.append(("BREAKING", f"field '{name}' removed"))
    for name in sorted(new_fields.keys() - old_fields.keys()):
        if name in new_req:
            changes.append(("BREAKING", f"required field '{name}' added"))
        else:
            changes.append(("COMPATIBLE", f"optional field '{name}' added"))
    for name in sorted(old_fields.keys() & new_fields.keys()):
        if name in new_req and name not in old_req:
            changes.append(("BREAKING", f"field '{name}' became required"))
        elif name in old_req and name not in new_req:
            changes.append(("COMPATIBLE", f"field '{name}' became optional"))
        before, after = old_fields[name], new_fields[name]
        if before == after:
            continue
        type_before = {k: v for k, v in before.items() if k in _TYPE_KEYS}
        type_after = {k: v for k, v in after.items() if k in _TYPE_KEYS}
        if type_before != type_after:
            changes.append(
                ("BREAKING", f"field '{name}' type {type_before} -> {type_after}")
            )
        rest_before = {k: v for k, v in before.items() if k not in _TYPE_KEYS}
        rest_after = {k: v for k, v in after.items() if k not in _TYPE_KEYS}
        if rest_before != rest_after:
            changes.append(
                ("REVIEW", f"field '{name}' rules {rest_before} -> {rest_after}")
            )
    if old["additionalProperties"] != new["additionalProperties"]:
        changes.append(
            (
                "REVIEW",
                (
                    "extra fields policy "
                    f"{old['additionalProperties']} -> {new['additionalProperties']}"
                ),
            )
        )
    return changes


def snapshot_path(name: str) -> Path:
    return SNAPSHOT_DIR / f"{name}.json"


def update_all() -> list[str]:
    """Rewrite every snapshot from the current models; returns what changed."""
    from contract_registry import MESSAGE_MODELS

    SNAPSHOT_DIR.mkdir(exist_ok=True)
    changed = []
    expected = set()
    for name, spec in MESSAGE_MODELS.items():
        path = snapshot_path(name)
        expected.add(path.name)
        text = render(normalize(spec.load()))
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            changed.append(name)
    for stale in sorted(
        p for p in SNAPSHOT_DIR.glob("*.json") if p.name not in expected
    ):
        stale.unlink()
        changed.append(f"{stale.stem} (removed)")
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--update", action="store_true", help="rewrite snapshots from the models"
    )
    args = parser.parse_args(argv)
    if not args.update:
        parser.print_help()
        return 2
    import openapi_snapshot

    # Kafka message models, then the REST APIs' OpenAPI documents.
    changed = update_all() + openapi_snapshot.update_all()
    print("\n".join(f"updated: {c}" for c in changed) or "all snapshots up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
