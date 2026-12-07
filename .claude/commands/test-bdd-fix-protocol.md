---
description: Run every FixFlux BDD suite - each service that has tests/bdd/features (discovered, not hard-coded), shared, and integration (persistence only).
---

Run all BDD tests for the fixflux project.

This covers three layers in sequence:
1. Component BDD tests for **every** service that has a `tests/bdd/features/` directory
2. Shared module BDD tests
3. Integration BDD tests (persistence only — PostgreSQL must be running; Kafka tests are skipped)

Execute each block below in sequence from the repo root. Print the full raw output of every command verbatim — all scenario names, step results, timing lines, warnings, and any error tracebacks. Do not truncate, summarise, or omit any lines.

Use an interpreter with CI's pins (`kafka-python==3.0.12`, check with
`python -m pip show kafka-python`); if the active one differs, say so next to the results.

---

**Component BDD — discover the services first**

The list is discovered on every run so a new service can't be silently skipped:

```bash
ls -d fixflux/services/*/tests/bdd/features | cut -d/ -f3
```

Then, for **each** service printed, run (one block per service, in that order):

```bash
cd fixflux/services/<service> && python -m behave tests/bdd/features/
```

**Shared BDD**
```bash
cd fixflux/shared && python -m behave
```

**Integration BDD (persistence, no Kafka)**
```bash
cd fixflux/tests/integration && python -m behave features/ --tags="@integration" --tags="~@needs_kafka"
```

---

After all output, append a summary table with one row per discovered service, then shared and
integration:

| Suite | Scenarios passed | Scenarios failed |
|---|---|---|
| `<service>` BDD (one row each) | ? | ? |
| shared BDD | ? | ? |
| integration (persistence) | ? | ? |

State how many services were discovered. If any suite produced failures, note which ones clearly
at the end.
