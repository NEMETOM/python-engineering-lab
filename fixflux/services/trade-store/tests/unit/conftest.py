import os
from unittest.mock import MagicMock

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://localhost/fixdb")

import shared.infrastructure.db as _db

_db.Base.metadata.create_all = MagicMock()

# api.main runs the schema migrations when imported; keep them off the DB.
# test_migrations.py tests the real functions directly.
import trade_store.migrations as _migrations

_migrations.run_migrations = MagicMock(return_value=[])
