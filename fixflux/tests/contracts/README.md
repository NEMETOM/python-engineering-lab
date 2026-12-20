# Kafka contract tests

Checks, without a broker or a database, that every Kafka message FixFlux
publishes can still be read correctly by everything that consumes it.
CI: `.github/workflows/contract-tests.yml`, on any change to a producer, a
consumer or a message model.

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
| Tooling | `test_contract_tooling.py` | The checks themselves stop catching what they exist to catch. |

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

## When a snapshot test fails

1. Read the labels. **BREAKING** means messages valid before can now be
   rejected: update every producer and consumer of that topic in the same change.
   **REVIEW** (a constraint, enum or default changed) needs a person to decide
   which direction it goes.
2. If the change is intended, from `fixflux/tests/contracts`:
   ```bash
   python schema_snapshot.py --update
   ```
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
pip install -e ./shared -e ./services/<each service> -e ./clients/fix-replay pytest
cd tests/contracts && python -m pytest
```

## Not covered

- `dead_letter_orders`: read by operators only; the capture sends valid input.
- compliance-service reads `raw_orders`/`validated_orders` as dicts; only the
  keys its rules read are checked, not their types.
- Messages already sitting in a topic: a breaking change can still fail on
  those after deploy, even when producer and consumer agree.
