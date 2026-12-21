"""live_check.py: its probe plan and what it catches.

The live run needs the droplet; these tests pin the plan against the real
apps and the behaviour against small FastAPI apps (TestClient is an httpx
client, as live_check uses).
"""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel

from contract_registry import HTTP_APIS
from live_check import LIVE_PORTS, PROBES, Probe, check_api, unprobed_get_operations
from openapi_snapshot import normalize_openapi

_COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


# --- the plan --------------------------------------------------------------


def test_every_api_has_probes_and_a_port():
    assert set(PROBES) == set(HTTP_APIS) == set(LIVE_PORTS)


@pytest.mark.parametrize("name", sorted(HTTP_APIS))
def test_every_get_operation_has_a_probe(name):
    spec = HTTP_APIS[name].load().openapi()

    assert unprobed_get_operations(spec, PROBES[name]) == []


@pytest.mark.parametrize("name", sorted(HTTP_APIS))
def test_probes_only_use_documented_operations(name):
    spec = HTTP_APIS[name].load().openapi()
    templates = set(spec["paths"])
    for probe in PROBES[name]:
        path = probe.path.split("?")[0]
        if "{" in path:
            assert path in templates, probe


@pytest.mark.parametrize("name", sorted(LIVE_PORTS))
def test_live_ports_match_docker_compose(name):
    compose = _COMPOSE.read_text(encoding="utf-8")
    block = re.search(
        rf"^  {re.escape(name)}:\n(.*?)(?=^  \S)", compose, re.MULTILINE | re.DOTALL
    )
    assert block, f"{name} not in docker-compose.yml"
    host_port = re.search(r'- "(?:127\.0\.0\.1:)?(\d+):\d+"', block.group(1))

    assert host_port and int(host_port.group(1)) == LIVE_PORTS[name]


# --- what it catches -------------------------------------------------------


class Item(BaseModel):
    item_id: str
    qty: int


class Error(BaseModel):
    detail: str


def _app(items: list[dict], broken: bool = False, extra_get: bool = False):
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/items", response_model=list[Item])
    def list_items():
        if broken:  # bypasses the response model, like a hand-built response
            return JSONResponse([{"item_id": "A", "qty": "lots"}])
        return items

    @app.get("/items/{item_id}", response_model=Item, responses={404: {"model": Error}})
    def get_item(item_id: str):
        for item in items:
            if item["item_id"] == item_id:
                return item
        raise HTTPException(404, "no such item")

    @app.post("/items", response_model=Item)
    def add_item(item: Item):
        return item

    if extra_get:

        @app.get("/new")
        def new():
            return {}

    return app


_PROBES = [
    Probe("/health"),
    Probe("/items"),
    Probe("/items/{item_id}", source=("/items", "item_id")),
    Probe("/items/NOPE", expect=404),
]
_ITEMS = [{"item_id": "A1", "qty": 2}]


def _check(app, probes=_PROBES, snapshot=None):
    if snapshot is None:
        snapshot = normalize_openapi(app.openapi())
    client = TestClient(app, raise_server_exceptions=False)
    return check_api("api", client, snapshot, probes, wait_seconds=0)


def test_a_conforming_api_passes_and_fills_the_path_from_the_list():
    report = _check(_app(_ITEMS))

    assert report.failures == []
    assert "GET /items: 1 item(s) checked" in report.notes
    # The POST is reported, never sent: the check is read-only.
    assert any("POST /items" in n for n in report.notes)


def test_an_empty_list_skips_the_dependent_probe_without_failing():
    report = _check(_app([]))

    assert report.failures == []
    assert any(n.startswith("skipped /items/{item_id}") for n in report.notes)


def test_a_body_that_breaks_the_schema_fails():
    report = _check(_app(_ITEMS, broken=True))

    assert any("GET /items" in f and "lots" in f for f in report.failures)


def test_an_unexpected_status_fails():
    probes = [*_PROBES[:3], Probe("/items/A1", expect=404)]

    report = _check(_app(_ITEMS), probes=probes)

    assert report.failures == ["GET /items/A1: status 200, expected 404"]


def test_a_server_error_fails():
    app = _app(_ITEMS)

    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    report = _check(app, probes=[*_PROBES, Probe("/boom")])

    assert "GET /boom: status 500, expected 200" in report.failures


def test_a_get_operation_without_a_probe_fails():
    report = _check(_app(_ITEMS, extra_get=True))

    assert report.failures == ["GET /new: no probe (add one to PROBES)"]


def test_a_deployed_api_that_differs_from_its_snapshot_fails_with_labels():
    snapshot = normalize_openapi(_app(_ITEMS, extra_get=True).openapi())

    report = _check(_app(_ITEMS), snapshot=snapshot)

    assert report.failures == [
        "deployed API differs from its snapshot: BREAKING GET /new: operation removed"
    ]


def test_an_unhealthy_api_fails_without_probing():
    app = FastAPI()

    report = _check(app, probes=[Probe("/health")])

    assert report.failures == ["not healthy: /health returned 404"]
