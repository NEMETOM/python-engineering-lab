"""Live check: the deployed APIs answer as their OpenAPI documents say.

For each REST API this checks, against the running service:
  1. its deployed /openapi.json equals the committed snapshot
     (snapshots/http/<api>.openapi.json), so the droplet runs the contract
     that was reviewed, and any difference is labelled BREAKING/REVIEW/
     COMPATIBLE;
  2. every response to the probes in PROBES matches that document (status,
     content type, JSON body schema), using the same check as the services'
     unit tests (shared/testing/openapi_contract.py);
  3. every GET operation in the document has a probe, so a new endpoint can't
     go unchecked.

Read-only by design: only GET requests, so it is safe against live data. The
POST/PATCH operations (rule toggle, order injection, violation review) are
reported as not exercised; their responses are checked by the unit tests.

Runs on the droplet from cloud-e2e.yml, against localhost, so loopback-only
ports (reporting-api's 127.0.0.1:8013) stay that way. From fixflux/:

    PYTHONPATH=. python3 tests/contracts/live_check.py

Needs only httpx and jsonschema (no FastAPI). Exits 1 on any failure.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from shared.testing.openapi_contract import check_response, find_operation

from openapi_snapshot import classify_openapi, normalize_openapi, snapshot_path


@dataclass(frozen=True)
class Probe:
    """One GET request and the status it must return.

    A path with a {param} is filled from the first item of an earlier probe's
    JSON list: source = (that probe's path, the item's key). With no items the
    probe is skipped and noted (an empty table is not a failure).
    """

    path: str
    expect: int = 200
    source: tuple[str, str] | None = None


_MISSING = "__live_check_missing__"

PROBES: dict[str, list[Probe]] = {
    "trade-store": [
        Probe("/health"),
        Probe("/trades"),
        Probe("/trades/{trade_id}", source=("/trades", "trade_id")),
        Probe(f"/trades/{_MISSING}", expect=404),
    ],
    "reporting-api": [
        Probe("/health"),
        Probe("/post-trade?limit=50"),
        Probe("/post-trade?limit=5&format=csv"),
        # A naive timestamp: the documented 422, without touching the database.
        Probe("/post-trade?since=2026-01-01T00:00:00", expect=422),
    ],
    "compliance-api": [
        Probe("/health"),
        Probe("/violations?limit=20"),
        Probe("/violations/{violation_id}", source=("/violations?limit=20", "id")),
        Probe("/violations/00000000-0000-0000-0000-000000000000", expect=404),
        Probe("/violations?severity=EXTREME", expect=422),
        Probe("/risk?limit=20"),
        Probe("/risk/{client_id}", source=("/risk?limit=20", "client_id")),
        Probe(f"/risk/{_MISSING}", expect=404),
        Probe("/audit?limit=20"),
        Probe("/"),
        Probe("/admin/compliance"),
        Probe("/market-data"),
    ],
    "market-data-api": [
        Probe("/health"),
    ],
}

# Host ports from docker-compose.yml (test_live_check.py keeps them in step).
LIVE_PORTS: dict[str, int] = {
    "trade-store": 8000,
    "reporting-api": 8013,
    "compliance-api": 8010,
    "market-data-api": 8006,
}


@dataclass
class Report:
    api: str
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def probed_operations(spec: dict[str, Any], probes: list[Probe]) -> set[str]:
    """The GET path templates the probes exercise."""
    templates = set()
    for probe in probes:
        path = urlsplit(probe.path).path
        if "{" in path:
            templates.add(path)
        elif found := find_operation(spec, "get", path):
            templates.add(found[0])
    return templates


def unprobed_get_operations(spec: dict[str, Any], probes: list[Probe]) -> list[str]:
    get_templates = {t for t, ops in spec.get("paths", {}).items() if "get" in ops}
    return sorted(get_templates - probed_operations(spec, probes))


def _wait_until_healthy(client: httpx.Client, wait_seconds: float) -> str | None:
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            status = client.get("/health").status_code
            if status == 200:
                return None
            problem = f"/health returned {status}"
        except httpx.HTTPError as exc:
            problem = f"/health unreachable: {exc!r}"
        if time.monotonic() >= deadline:
            return problem
        time.sleep(3)


def _fill(probe: Probe, results: dict[str, Any]) -> str | None:
    """The probe's concrete path, or None when its source list is empty."""
    if probe.source is None:
        return probe.path
    source_path, key = probe.source
    items = results.get(source_path)
    if not items:
        return None
    param = probe.path[probe.path.index("{") : probe.path.index("}") + 1]
    return probe.path.replace(param, quote(str(items[0][key]), safe=""))


def check_api(
    name: str,
    client: httpx.Client,
    snapshot: dict[str, Any],
    probes: list[Probe],
    wait_seconds: float = 60,
) -> Report:
    report = Report(name)
    if problem := _wait_until_healthy(client, wait_seconds):
        report.failures.append(f"not healthy: {problem}")
        return report

    spec = client.get("/openapi.json").json()

    if normalize_openapi(spec) != snapshot:
        changes = classify_openapi(snapshot, normalize_openapi(spec))
        report.failures.extend(
            f"deployed API differs from its snapshot: {label} {what}"
            for label, what in changes
        )

    for template in unprobed_get_operations(spec, probes):
        report.failures.append(f"GET {template}: no probe (add one to PROBES)")

    other_ops = sorted(
        f"{method.upper()} {template}"
        for template, ops in spec.get("paths", {}).items()
        for method in ops
        if method != "get"
    )
    if other_ops:
        report.notes.append(f"not exercised (not read-only): {', '.join(other_ops)}")

    results: dict[str, Any] = {}
    for probe in probes:
        path = _fill(probe, results)
        if path is None:
            report.notes.append(f"skipped {probe.path}: {probe.source[0]} was empty")  # type: ignore[index]
            continue
        response = client.get(path)
        where = f"GET {path}"
        if response.status_code != probe.expect:
            report.failures.append(
                f"{where}: status {response.status_code}, expected {probe.expect}"
            )
        if response.status_code >= 500:
            continue
        report.failures.extend(
            check_response(
                spec,
                "GET",
                urlsplit(path).path,
                response.status_code,
                response.headers.get("content-type"),
                response.content,
            )
        )
        if response.headers.get("content-type", "").startswith("application/json"):
            body = response.json()
            results[probe.path] = body
            if isinstance(body, list):
                report.notes.append(f"{where}: {len(body)} item(s) checked")
    return report


def main() -> int:
    host = os.environ.get("FIXFLUX_LIVE_HOST", "localhost")
    reports = []
    for name, probes in PROBES.items():
        snapshot = json.loads(snapshot_path(name).read_text(encoding="utf-8"))
        with httpx.Client(
            base_url=f"http://{host}:{LIVE_PORTS[name]}", timeout=30
        ) as client:
            reports.append(check_api(name, client, snapshot, probes))

    for report in reports:
        print(f"{'FAIL' if report.failures else 'OK':4} {report.api}")
        for failure in report.failures:
            print(f"     x {failure}")
        for note in report.notes:
            print(f"     - {note}")
    return 1 if any(r.failures for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
