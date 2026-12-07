---
description: Run a FixFlux service's unit tests (CI's exact coverage-gated command) and BDD suite against CI's pinned dependencies.
argument-hint: <service dir, e.g. fixflux/services/trade-store>
---

Run the full test suite for the service component at: $ARGUMENTS

### 0. Check the interpreter matches CI's pins

CI installs `fixflux/shared` (pins `kafka-python==3.0.12`) and the service into a clean env. Before
running anything, check the active Python:

```bash
python -m pip show kafka-python 2>/dev/null | grep -i '^version'
```

If it is not `3.0.12`, do **not** report results from that interpreter as CI-equivalent. Use (or
create) a scratch venv in the session scratchpad and install
`-e fixflux/shared -e <service dir> pytest pytest-cov httpx behave` into it, then run the commands
below with that venv's `python`. Say which interpreter and kafka-python version were used.

### 1. Unit tests, exactly as CI runs them

```bash
cd "$ARGUMENTS" && python -m pytest --cov=src --cov-report=term-missing --cov-fail-under=85 -v
```

This is the command in `.github/workflows/<service>.yml`; a failure of the 85% gate is a failure
even if every test passed.

### 2. BDD

```bash
cd "$ARGUMENTS" && python -m behave tests/bdd/features/
```

Skip with "no BDD tests found" if `tests/bdd/features/` does not exist.

### Output

Print the full raw output of both commands verbatim, exactly as they would appear in a terminal
session — including all test names, statuses, coverage tables, timing lines, warnings, and any error
tracebacks. Do not truncate, summarise, or omit any lines.

After the raw output, append a concise summary:
- Interpreter: path, kafka-python version
- Unit tests: X passed, Y failed, coverage Z% (gate 85%: pass/fail) (or "no unit tests found")
- BDD tests:  X scenarios passed, Y failed (or "no BDD tests found")

If any tests failed, the failure details will already be visible in the full output above.
