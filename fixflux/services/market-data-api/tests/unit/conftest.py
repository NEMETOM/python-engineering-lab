import pytest

from shared.testing.openapi_contract import validate_responses_against_openapi


@pytest.fixture(autouse=True)
def _responses_match_openapi():
    # Every TestClient response in this suite is checked against the app's
    # OpenAPI document: status, content type and JSON body schema.
    with validate_responses_against_openapi():
        yield
