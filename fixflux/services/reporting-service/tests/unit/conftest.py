import os
from unittest.mock import MagicMock

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://localhost/fixdb")

import shared.infrastructure.db as _db

_db.Base.metadata.create_all = MagicMock()

import pytest

from shared.testing.openapi_contract import (
    validate_responses_against_openapi,
)


@pytest.fixture(autouse=True)
def _responses_match_openapi():
    # Every TestClient response in this suite is checked against the app's
    # OpenAPI document: status, content type and JSON body schema.
    with validate_responses_against_openapi():
        yield
