import importlib
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import BigInteger
from sqlalchemy.exc import OperationalError

from trade_store import migrations
from trade_store.models import TradeModel


def _engine(current_type):
    """Engine whose information_schema lookup reports trades.quantity as
    `current_type`. Returns (engine, SQL strings executed)."""
    executed: list[str] = []
    conn = MagicMock()

    def execute(statement, params=None):
        executed.append(str(statement))
        result = MagicMock()
        result.scalar.return_value = current_type
        return result

    conn.execute.side_effect = execute
    engine = MagicMock()
    engine.begin.return_value.__enter__.return_value = conn
    return engine, executed


def test_integer_quantity_is_widened_to_bigint():
    engine, executed = _engine("integer")

    assert migrations.widen_quantity_column(engine) is True
    assert executed[-1] == "ALTER TABLE trades ALTER COLUMN quantity TYPE BIGINT"


@pytest.mark.parametrize("current_type", ["bigint", None], ids=["done", "no-table"])
def test_nothing_to_do_changes_nothing(current_type):
    # Runs on every API start; once migrated (or before the table exists)
    # it must not touch the table.
    engine, executed = _engine(current_type)

    assert migrations.widen_quantity_column(engine) is False
    assert len(executed) == 1


def test_database_error_propagates():
    # Fail fast at startup rather than serve a half-known schema.
    engine = MagicMock()
    engine.begin.side_effect = OperationalError("SELECT", {}, Exception("refused"))

    with pytest.raises(OperationalError, match="refused"):
        migrations.widen_quantity_column(engine)


@pytest.mark.parametrize(
    ("changed", "expected"),
    [(True, ["trades.quantity -> BIGINT"]), (False, [])],
)
def test_run_migrations_reports_what_changed(changed, expected):
    # conftest stubs run_migrations for every API test; reload for the real one.
    real = importlib.reload(migrations)
    with patch.object(real, "widen_quantity_column", return_value=changed):
        assert real.run_migrations(MagicMock()) == expected


def test_model_declares_quantity_as_bigint():
    # New databases get the column from the model, old ones from the migration.
    assert isinstance(TradeModel.__table__.c.quantity.type, BigInteger)
