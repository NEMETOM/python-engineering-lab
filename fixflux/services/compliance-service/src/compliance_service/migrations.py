"""Idempotent schema upgrades for compliance_audit_trail, run on every start
of compliance-api and compliance-consumer (after Base.metadata.create_all).

create_all only creates missing tables; it never adds a column to an existing
one. Each step checks before it changes anything, and the whole run holds an
advisory lock so the two containers starting together can't race.

The append-only trigger rejects UPDATE and DELETE on the audit table. It does
not stop TRUNCATE (scripts/clear_db.py and the reset-pipeline-state workflow
use it for deliberate dev resets, which restart the chain from empty), and the
table owner (`fixuser`, which every service uses) can still drop the trigger.
It blocks accidental and casual edits; the hash chain is what detects the rest.
"""

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

TABLE = "compliance_audit_trail"
TRIGGER = "compliance_audit_trail_append_only"
_MIGRATION_LOCK_KEY = 7_316_052_002

_NEW_COLUMNS = {
    "prev_checksum": "VARCHAR(64)",
    "hash_alg": "VARCHAR(32)",
    "source_topic": "VARCHAR(255)",
    "source_partition": "INTEGER",
    "source_offset": "BIGINT",
}

_COLUMNS_SQL = text(
    "SELECT column_name FROM information_schema.columns "
    "WHERE table_schema = current_schema() AND table_name = :table"
)
_TRIGGER_EXISTS_SQL = text(
    "SELECT 1 FROM pg_trigger WHERE tgname = :name AND NOT tgisinternal"
)
_FUNCTION_SQL = text(f"""
CREATE OR REPLACE FUNCTION {TRIGGER}() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION USING MESSAGE = '{TABLE} is append-only, ' || TG_OP || ' rejected';
END;
$$ LANGUAGE plpgsql
""")
_TRIGGER_SQL = text(
    f"CREATE TRIGGER {TRIGGER} BEFORE UPDATE OR DELETE ON {TABLE} "
    f"FOR EACH ROW EXECUTE FUNCTION {TRIGGER}()"
)


def add_chain_columns(conn: Connection) -> list[str]:
    """Add any missing hash-chain/provenance column. Returns those added."""
    existing = {row[0] for row in conn.execute(_COLUMNS_SQL, {"table": TABLE})}
    added = []
    for name, sql_type in _NEW_COLUMNS.items():
        if name not in existing:
            conn.execute(text(f"ALTER TABLE {TABLE} ADD COLUMN {name} {sql_type}"))
            added.append(name)
    return added


def ensure_append_only_trigger(conn: Connection) -> bool:
    """Create the UPDATE/DELETE-rejecting trigger if absent. True if created."""
    if conn.execute(_TRIGGER_EXISTS_SQL, {"name": TRIGGER}).scalar():
        return False
    conn.execute(_FUNCTION_SQL)
    conn.execute(_TRIGGER_SQL)
    return True


def run_migrations(engine: Engine) -> list[str]:
    """Apply every upgrade; returns a description of each that changed something."""
    applied = []
    with engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _MIGRATION_LOCK_KEY}
        )
        applied += [f"{TABLE}.{name} added" for name in add_chain_columns(conn)]
        if ensure_append_only_trigger(conn):
            applied.append(f"{TRIGGER} trigger created")
    return applied
