from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from reporting_service.migrations import BIGINT_COLUMNS, widen_integer_columns


def _engine(narrow_columns):
    """An Engine whose information_schema lookup reports `narrow_columns` as
    still INTEGER. Returns (engine, list of SQL strings executed)."""
    executed: list[str] = []
    conn = MagicMock()

    def execute(statement, params=None):
        executed.append(str(statement))
        result = MagicMock()
        result.scalars.return_value = iter(narrow_columns)
        return result

    conn.execute.side_effect = execute
    engine = MagicMock()
    engine.begin.return_value.__enter__.return_value = conn
    return engine, executed


def test_both_narrow_columns_are_widened_after_dropping_the_views():
    engine, executed = _engine(["publication_latency_ms", "quantity"])

    widened = widen_integer_columns(engine)

    assert widened == ["publication_latency_ms", "quantity"]
    assert executed[1] == (
        "DROP VIEW IF EXISTS regulatory_reports_public, regulatory_reports_restricted"
    )
    assert executed[2] == (
        "ALTER TABLE regulatory_reports "
        "ALTER COLUMN publication_latency_ms TYPE BIGINT, "
        "ALTER COLUMN quantity TYPE BIGINT"
    )


def test_already_bigint_changes_nothing():
    # Runs on every start: once migrated, it must not drop the views again.
    engine, executed = _engine([])

    assert widen_integer_columns(engine) == []
    assert len(executed) == 1  # only the information_schema lookup


def test_only_the_narrow_column_is_altered():
    engine, executed = _engine(["quantity"])

    assert widen_integer_columns(engine) == ["quantity"]
    assert executed[-1] == (
        "ALTER TABLE regulatory_reports ALTER COLUMN quantity TYPE BIGINT"
    )


def test_lookup_asks_only_about_the_bigint_columns():
    engine, _ = _engine([])
    conn = engine.begin.return_value.__enter__.return_value

    widen_integer_columns(engine)

    params = conn.execute.call_args.args[1]
    assert params == {"table": "regulatory_reports", "columns": list(BIGINT_COLUMNS)}


def test_database_error_propagates():
    # Fail fast at startup: never run against a half-known schema.
    engine = MagicMock()
    engine.begin.side_effect = OperationalError("SELECT", {}, Exception("refused"))

    with pytest.raises(OperationalError, match="refused"):
        widen_integer_columns(engine)


@pytest.mark.parametrize("column", BIGINT_COLUMNS)
def test_model_declares_every_migrated_column_as_bigint(column):
    # New databases get their columns from the model (create_all), existing
    # ones from the migration; both must end up BIGINT.
    from sqlalchemy import BigInteger

    from reporting_service.models import RegulatoryReportModel

    assert isinstance(RegulatoryReportModel.__table__.c[column].type, BigInteger)
