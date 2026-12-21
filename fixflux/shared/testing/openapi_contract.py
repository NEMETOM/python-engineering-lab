"""Check HTTP responses against the app's own OpenAPI document.

Used from a service's tests/unit/conftest.py:

    from shared.testing.openapi_contract import validate_responses_against_openapi

    @pytest.fixture(autouse=True)
    def _responses_match_openapi():
        with validate_responses_against_openapi():
            yield

Every response a test gets from a FastAPI TestClient is then checked against
the operation it hit in app.openapi(): the status code must be documented, the
content type must be documented for that status, and a JSON body must match
the documented schema (JSON Schema 2020-12, as OpenAPI 3.1 uses). A mismatch
fails the test with ResponseContractError, so every existing API test is also
a schema test.

Not checked: paths outside the OpenAPI document (unknown paths, mounted apps
like /metrics), and 500 responses (an unhandled error is a bug, not a contract).

Needs the `jsonschema` package (a test dependency only). check_response()
needs nothing else, so tests/contracts/live_check.py can use it on a host
without FastAPI; Starlette is imported only by the TestClient hook.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from jsonschema import Draft202012Validator


class ResponseContractError(AssertionError):
    """A response does not match the app's OpenAPI document."""


def _template_regex(template: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[^}/]+\})", template)
    return re.compile(
        "^"
        + "".join("[^/]+" if p.startswith("{") else re.escape(p) for p in parts)
        + "$"
    )


def find_operation(
    spec: dict[str, Any], method: str, path: str
) -> tuple[str, dict[str, Any]] | None:
    """(path template, operation) for a request, or None if undocumented.

    A literal path wins over a templated one (/trades/latest over
    /trades/{id}), as in FastAPI's routing when declared first.
    """
    method = method.lower()
    candidates = [
        (template.count("{"), template, ops[method])
        for template, ops in spec.get("paths", {}).items()
        if method in ops and _template_regex(template).match(path)
    ]
    if not candidates:
        return None
    _, template, operation = min(candidates, key=lambda c: c[0])
    return template, operation


def check_response(
    spec: dict[str, Any],
    method: str,
    path: str,
    status: int,
    content_type: str | None,
    body: bytes,
) -> list[str]:
    """Every way this response breaks the document; [] if it conforms."""
    found = find_operation(spec, method, path)
    if found is None or status == 500:
        return []
    template, operation = found
    where = f"{method.upper()} {template} -> {status}"

    responses = operation.get("responses", {})
    documented = responses.get(str(status)) or responses.get("default")
    if documented is None:
        return [f"{where}: status not documented (documented: {sorted(responses)})"]

    content = documented.get("content") or {}
    if not content:
        return [] if not body else [f"{where}: body returned, none documented"]

    media_type = (content_type or "").split(";")[0].strip()
    if media_type not in content:
        documented_types = sorted(content)
        return [
            (
                f"{where}: content type {media_type!r} not documented "
                f"(documented: {documented_types})"
            )
        ]

    schema = content[media_type].get("schema")
    if media_type != "application/json" or not schema:
        return []
    try:
        payload = json.loads(body)
    except ValueError as exc:
        return [f"{where}: body is not valid JSON ({exc})"]

    # The schema's "#/components/..." references resolve against this root.
    root = {**schema, "components": spec.get("components", {})}
    validator = Draft202012Validator(root)
    return [
        f"{where}: {error.json_path}: {error.message}"
        for error in sorted(validator.iter_errors(payload), key=str)
    ]


def untyped_json_responses(spec: dict[str, Any]) -> list[str]:
    """Success responses documented as JSON but with no schema (`{}`).

    FastAPI documents `{}` ("anything") for a route without a response model,
    so validating against it proves nothing. Should be [] for a typed API.
    """
    untyped = []
    for path, ops in spec.get("paths", {}).items():
        for method, op in ops.items():
            for status, response in op.get("responses", {}).items():
                json_body = (response.get("content") or {}).get("application/json")
                if (
                    status.startswith("2")
                    and json_body is not None
                    and not json_body.get("schema")
                ):
                    untyped.append(f"{method.upper()} {path} -> {status}")
    return sorted(untyped)


@contextmanager
def validate_responses_against_openapi() -> Iterator[None]:
    """Check every TestClient response against the app's OpenAPI document."""
    from starlette.testclient import TestClient

    original = TestClient.request

    def request(self: Any, method: str, url: Any, *args: Any, **kwargs: Any):
        response = original(self, method, url, *args, **kwargs)
        openapi = getattr(self.app, "openapi", None)
        if openapi is None:  # not a FastAPI app
            return response
        problems = check_response(
            openapi(),
            method,
            response.request.url.path,
            response.status_code,
            response.headers.get("content-type"),
            response.content,
        )
        if problems:
            raise ResponseContractError(
                "response does not match the OpenAPI document:\n  "
                + "\n  ".join(problems)
            )
        return response

    TestClient.request = request  # type: ignore[method-assign]
    try:
        yield
    finally:
        TestClient.request = original  # type: ignore[method-assign]
