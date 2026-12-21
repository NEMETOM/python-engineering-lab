# Contract tests (Kafka and REST)

Checks, without a broker or a database, that every Kafka message FixFlux
publishes can still be read correctly by everything that consumes it, and that
the REST APIs' documented contracts (OpenAPI) don't change unnoticed.
CI: `.github/workflows/contract-tests.yml`, on any change to a producer, a
consumer, a message model or an API.

## Why this exists

Messages are plain JSON. Services don't share one schema: most consumers parse
with their **own copy** of a model (reporting-service, risk-service and
order-service each define their own), and producers build their payloads as
hand-written dicts. Nothing stopped a producer and a consumer from drifting
apart, and the usual symptom is silent: a missing `client_id` becomes
`"UNKNOWN"`, a bad message is logged and skipped.

## What it checks

| Layer | File | Fails when |
|---|---|---|
| A. Schema snapshots | `test_schema_snapshots.py` | Any Kafka message model's JSON schema differs from `snapshots/<name>.json`. Each difference is labelled **BREAKING**, **REVIEW** or **COMPATIBLE**. |
| B. Producer -> consumer | `test_topic_contracts.py` | A real producer's payload is rejected by a consumer, lacks a key the consumer reads (it would fall back to a default), or changes value when parsed (e.g. `"10"` coerced to `10`). |
| B. End to end | `test_topic_contracts.py` | A value from the FIX file (client ID, symbol, price, quantity) doesn't reach the trade and the fill, or any message carries the `"UNKNOWN"` placeholder. |
| C. OpenAPI snapshots | `test_openapi_snapshots.py` | A REST API's OpenAPI document differs from `snapshots/http/<api>.openapi.json` (labelled the same way), or a JSON response is documented without a schema. |
| Tooling | `test_contract_tooling.py`, `test_openapi_tooling.py` | The checks themselves stop catching what they exist to catch. |

Layer B runs the **real** producer and consumer code: `pipeline_capture.py`
replaces only `KafkaProducer` (applying its real JSON serializer) and feeds each
stage with the previous stage's output:

```
FIX file -> fix-filedrop-client -> raw_orders -> order-service -> validated_orders
  -> risk-service -> risk_approved_orders / risk_rejected_orders / execution_reports
  -> matching-engine -> trades / execution_reports / order_book_updates
  -> market-data-service -> market_data
```

compliance-api's injector and fix-replay also publish to `raw_orders` and are
checked too.

### REST APIs (layer C and the response check)

Covered: every FastAPI app (`HTTP_APIS` in `contract_registry.py`):
trade-store, reporting-api, compliance-api and market-data-api. Every JSON endpoint declares a Pydantic
`response_model` with `extra="forbid"`, so the OpenAPI document states exactly
which fields a client gets, and an undeclared field (e.g. an LEI leaking into
the public feed) fails the request instead of being served.

Two checks keep the document honest:

- **Layer C** (here) snapshots each API's normalised OpenAPI document. Removing
  a field or an operation, making a field nullable, or adding a required
  parameter is **BREAKING**; adding a field or an operation is **COMPATIBLE**;
  a status code or parameter schema change is **REVIEW**. Titles and
  descriptions are ignored.
- **Response check** (in each service's unit tests):
  `shared/testing/openapi_contract.py` wraps `TestClient`, and an autouse
  fixture in the service's `tests/unit/conftest.py` validates every JSON
  response against `app.openapi()` (status documented, content type
  documented, body matches the schema). A handler that returns something the
  document doesn't promise fails the test that called it.

market-data-api's WebSocket stream isn't in OpenAPI (OpenAPI can't describe
WebSockets). Its messages are `MarketDataEvent`, covered by layer A instead.

### Live check on the droplet

`live_check.py` checks the **deployed** APIs, from `cloud-e2e.yml` (after any
suite, or alone with the `api-contracts` choice). It runs on the droplet over
SSH against `localhost`, so loopback-only ports stay closed, and it sends only
GET requests, so live data is never changed. For each API it fails when:

- the deployed `/openapi.json` differs from the committed snapshot (labelled
  as above; usually the droplet isn't running the code on `main`);
- a response to a probe in `PROBES` doesn't match the document, or returns
  another status than the probe expects;
- a GET operation has no probe (`test_live_check.py` also checks this in CI).

The POST/PATCH operations are listed as not exercised; the unit tests cover
them. Probes on one item (`/trades/{trade_id}`) use the first row of the list
probe, and are skipped with a note when that list is empty.

## When a snapshot test fails

1. Read the labels. **BREAKING** means messages valid before can now be
   rejected: update every producer and consumer of that topic in the same change.
   **REVIEW** (a constraint, enum or default changed) needs a person to decide
   which direction it goes. For an API, BREAKING means existing clients can
   break: reporting-api's feed is read by people outside the repo.
2. If the change is intended, from `fixflux/tests/contracts`:
   ```bash
   python schema_snapshot.py --update
   ```
   This refreshes both the Kafka and the OpenAPI snapshots.
3. Commit the updated snapshot with the change, so the reviewer sees the
   contract diff.

## Adding a topic, producer or consumer

Register it in `contract_registry.py` (`MESSAGE_MODELS`, `PRODUCERS`,
`CONSUMERS`), make `pipeline_capture.py` drive it, then run
`python schema_snapshot.py --update`. Publishing on a topic with no registered
contract fails `test_nothing_is_published_without_a_registered_contract`.

## Running locally

Needs `shared`, every service and `clients/fix-replay` installed in one venv,
as the workflow does (they install together cleanly; `pip check` passes):

```bash
pip install -e ./shared -e ./services/<each service> -e ./clients/fix-replay pytest httpx jsonschema
cd tests/contracts && python -m pytest
```

## Not covered

- `dead_letter_orders`: read by operators only; the capture sends valid input.
- compliance-service reads `raw_orders`/`validated_orders` as dicts; only the
  keys its rules read are checked, not their types.
- Messages already sitting in a topic: a breaking change can still fail on
  those after deploy, even when producer and consumer agree.
