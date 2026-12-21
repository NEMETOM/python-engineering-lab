import os
from unittest.mock import MagicMock

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg2://test:test@localhost/testdb"
)

import compliance_service.infrastructure.db as _db

_db.Base.metadata.create_all = MagicMock()

# Startup schema upgrades need a real Postgres; unit tests have none.
# test_audit_trail.py tests the real function by reloading the module.
import compliance_service.migrations as _migrations

_migrations.run_migrations = MagicMock(return_value=[])

import pytest

from shared.testing.openapi_contract import validate_responses_against_openapi


@pytest.fixture(autouse=True)
def _responses_match_openapi():
    # Every TestClient response must match the app's OpenAPI document.
    with validate_responses_against_openapi():
        yield
