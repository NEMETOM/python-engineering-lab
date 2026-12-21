"""Snapshot each REST API's OpenAPI document (layer C).

The snapshot is app.openapi() without documentation-only keys, in
`snapshots/http/<api>.openapi.json`. The test fails on any difference and
labels each one from an API client's point of view:

  BREAKING    an operation, a content type or a response field was removed, a
              field may now be missing or null, a type changed, or a new
              request parameter is required. Existing clients can fail.
  REVIEW      a status code, constraint, enum or default changed, or a request
              parameter was removed. A person has to judge the impact.
  COMPATIBLE  a new operation, content type, response field or optional
              parameter.

Updated by the same command as the Kafka snapshots:
    python schema_snapshot.py --update
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SNAPSHOT_DIR = Path(__file__).resolve().parent / "snapshots" / "http"

# Documentation only. operationId stays: client generators name methods after
# it, so renaming a route function shows up as a REVIEW change.
_DOC_KEYS = {"title", "description", "summary"}
_TYPE_KEYS = {"type", "anyOf", "oneOf", "allOf", "$ref", "items", "enum", "const"}


def _strip(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in _DOC_KEYS}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def normalize_openapi(spec: dict[str, Any]) -> dict[str, Any]:
    """The contract part of an OpenAPI document, deterministic."""
    return {
        "components": _strip(spec.get("components", {})),
        "paths": _strip(spec.get("paths", {})),
    }


def render(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True) + "\n"


def snapshot_path(name: str) -> Path:
    return SNAPSHOT_DIR / f"{name}.openapi.json"


def _deref(node: Any, components: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            name = ref.rsplit("/", 1)[1]
            return _deref(components.get("schemas", {})[name], components)
        return {k: _deref(v, components) for k, v in node.items()}
    if isinstance(node, list):
        return [_deref(v, components) for v in node]
    return node


def _may_be_null(schema: dict[str, Any]) -> bool:
    return any(s.get("type") == "null" for s in schema.get("anyOf", []))


def _diff_response_schema(old: Any, new: Any, where: str) -> list[tuple[str, str]]:
    """Differences in a response body schema, as seen by a client reading it."""
    if old == new:
        return []
    if not (isinstance(old, dict) and isinstance(new, dict)):
        return [("BREAKING", f"{where}: schema {old!r} -> {new!r}")]

    if "properties" in old and "properties" in new:
        changes: list[tuple[str, str]] = []
        o_props, n_props = old["properties"], new["properties"]
        o_req, n_req = set(old.get("required", [])), set(new.get("required", []))
        for name in sorted(o_props.keys() - n_props.keys()):
            changes.append(("BREAKING", f"{where}.{name}: field removed"))
        for name in sorted(n_props.keys() - o_props.keys()):
            changes.append(("COMPATIBLE", f"{where}.{name}: field added"))
        for name in sorted(o_props.keys() & n_props.keys()):
            if name in o_req and name not in n_req:
                changes.append(("BREAKING", f"{where}.{name}: may now be missing"))
            changes += _diff_response_schema(
                o_props[name], n_props[name], f"{where}.{name}"
            )
        rest_old = {k: v for k, v in old.items() if k not in ("properties", "required")}
        rest_new = {k: v for k, v in new.items() if k not in ("properties", "required")}
        if rest_old != rest_new:
            changes.append(("REVIEW", f"{where}: {rest_old} -> {rest_new}"))
        return changes

    if "items" in old and "items" in new and old.keys() == new.keys():
        return _diff_response_schema(old["items"], new["items"], f"{where}[]")

    if _may_be_null(new) and not _may_be_null(old):
        return [("BREAKING", f"{where}: may now be null")]
    type_old = {k: v for k, v in old.items() if k in _TYPE_KEYS}
    type_new = {k: v for k, v in new.items() if k in _TYPE_KEYS}
    if type_old != type_new:
        return [("BREAKING", f"{where}: type {type_old} -> {type_new}")]
    return [("REVIEW", f"{where}: rules {old} -> {new}")]


def _operations(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        f"{method.upper()} {path}": _deref(op, snapshot["components"])
        for path, ops in snapshot["paths"].items()
        for method, op in ops.items()
    }


def classify_openapi(old: dict[str, Any], new: dict[str, Any]) -> list[tuple[str, str]]:
    """Every difference between two OpenAPI snapshots as (label, explanation)."""
    changes: list[tuple[str, str]] = []
    old_ops, new_ops = _operations(old), _operations(new)

    for op in sorted(old_ops.keys() - new_ops.keys()):
        changes.append(("BREAKING", f"{op}: operation removed"))
    for op in sorted(new_ops.keys() - old_ops.keys()):
        changes.append(("COMPATIBLE", f"{op}: operation added"))

    for op in sorted(old_ops.keys() & new_ops.keys()):
        before, after = old_ops[op], new_ops[op]

        o_params = {(p["in"], p["name"]): p for p in before.get("parameters", [])}
        n_params = {(p["in"], p["name"]): p for p in after.get("parameters", [])}
        for key in sorted(o_params.keys() - n_params.keys()):
            changes.append(("REVIEW", f"{op}: parameter {key[1]} removed"))
        for key in sorted(n_params.keys() - o_params.keys()):
            label = "BREAKING" if n_params[key].get("required") else "COMPATIBLE"
            changes.append((label, f"{op}: parameter {key[1]} added"))
        for key in sorted(o_params.keys() & n_params.keys()):
            p_old, p_new = o_params[key], n_params[key]
            if p_new.get("required") and not p_old.get("required"):
                changes.append(("BREAKING", f"{op}: parameter {key[1]} now required"))
            if p_old.get("schema") != p_new.get("schema"):
                changes.append(
                    (
                        "REVIEW",
                        (
                            f"{op}: parameter {key[1]} {p_old.get('schema')} -> "
                            f"{p_new.get('schema')}"
                        ),
                    )
                )

        o_resp, n_resp = before.get("responses", {}), after.get("responses", {})
        for status in sorted(o_resp.keys() ^ n_resp.keys()):
            what = "removed" if status in o_resp else "added"
            changes.append(("REVIEW", f"{op}: status {status} {what}"))
        for status in sorted(o_resp.keys() & n_resp.keys()):
            o_content = o_resp[status].get("content") or {}
            n_content = n_resp[status].get("content") or {}
            for media in sorted(o_content.keys() - n_content.keys()):
                changes.append(("BREAKING", f"{op} {status}: {media} removed"))
            for media in sorted(n_content.keys() - o_content.keys()):
                changes.append(("COMPATIBLE", f"{op} {status}: {media} added"))
            for media in sorted(o_content.keys() & n_content.keys()):
                changes += _diff_response_schema(
                    o_content[media].get("schema"),
                    n_content[media].get("schema"),
                    f"{op} {status} {media}",
                )

        rest = {"parameters", "responses"}
        o_rest = {k: v for k, v in before.items() if k not in rest}
        n_rest = {k: v for k, v in after.items() if k not in rest}
        if o_rest != n_rest:
            changes.append(("REVIEW", f"{op}: {o_rest} -> {n_rest}"))

    if not changes and old != new:
        # e.g. an unused component schema: not part of any operation.
        changes.append(("REVIEW", "document changed outside any operation"))
    return changes


def update_all() -> list[str]:
    """Rewrite every API snapshot from the current apps; returns what changed."""
    from contract_registry import HTTP_APIS

    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    changed, expected = [], set()
    for name, api in HTTP_APIS.items():
        path = snapshot_path(name)
        expected.add(path.name)
        text = render(normalize_openapi(api.load().openapi()))
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            changed.append(f"http/{name}")
    for stale in sorted(SNAPSHOT_DIR.glob("*.json")):
        if stale.name not in expected:
            stale.unlink()
            changed.append(f"http/{stale.name} (removed)")
    return changed
