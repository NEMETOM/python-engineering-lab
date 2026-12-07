"""Idempotent schema upgrades for the trades table, run when the API starts.

Base.metadata.create_all only creates missing tables; it never changes an
existing column. Each upgrade checks before it changes anything, so running
them on every start is safe.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine

from trade_store.models import TradeModel

TABLE = TradeModel.__tablename__

_QUANTITY_TYPE_SQL = text(
    "SELECT data_type FROM information_schema.columns "
    "WHERE table_schema = current_schema() AND table_name = :table "
    "AND column_name = 'quantity'"
)


def widen_quantity_column(engine: Engine) -> bool:
    """Make trades.quantity BIGINT if it is still INTEGER. True if changed."""
    with engine.begin() as conn:
        data_type = conn.execute(_QUANTITY_TYPE_SQL, {"table": TABLE}).scalar()
        if data_type != "integer":
            return False
        conn.execute(text(f"ALTER TABLE {TABLE} ALTER COLUMN quantity TYPE BIGINT"))
    return True


def run_migrations(engine: Engine) -> list[str]:
    """Apply every upgrade; returns the names of those that changed something."""
    return ["trades.quantity -> BIGINT"] if widen_quantity_column(engine) else []
