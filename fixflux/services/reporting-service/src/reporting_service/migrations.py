"""Idempotent schema upgrades for regulatory_reports, run at every startup.

Base.metadata.create_all only creates missing tables; it never changes a
column that already exists. Upgrades to an existing table go here, and must be
safe to run again and again (each one checks before it changes anything).
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine

from reporting_service.models import RegulatoryReportModel
from reporting_service.public_view import VIEW_NAME
from reporting_service.restricted_view import RESTRICTED_VIEW_NAME

TABLE = RegulatoryReportModel.__tablename__
BIGINT_COLUMNS = ("quantity", "publication_latency_ms")

_NARROW_COLUMNS_SQL = text(
    "SELECT column_name FROM information_schema.columns "
    "WHERE table_schema = current_schema() AND table_name = :table "
    "AND column_name = ANY(:columns) AND data_type = 'integer' "
    "ORDER BY column_name"
)


def widen_integer_columns(engine: Engine) -> list[str]:
    """Turn any INTEGER column in BIGINT_COLUMNS into BIGINT. Returns the
    columns changed (empty once done).

    Both views select these columns, and Postgres refuses to change the type
    of a column a view uses, so the views are dropped first, in the same
    transaction. They and their reader grants are recreated right after this
    by ensure_public_view / ensure_restricted_view, which run on every start.
    """
    with engine.begin() as conn:
        narrow = list(
            conn.execute(
                _NARROW_COLUMNS_SQL,
                {"table": TABLE, "columns": list(BIGINT_COLUMNS)},
            ).scalars()
        )
        if not narrow:
            return []
        conn.execute(text(f"DROP VIEW IF EXISTS {VIEW_NAME}, {RESTRICTED_VIEW_NAME}"))
        alters = ", ".join(f"ALTER COLUMN {c} TYPE BIGINT" for c in narrow)
        conn.execute(text(f"ALTER TABLE {TABLE} {alters}"))
    return narrow
