import os
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_FIXFLUX = _HERE.parent.parent
# This suite's helper modules, and the filedrop client (a script directory,
# not an installable package: it imports `config`, `logger`, `validator`).
for _p in (_HERE, _FIXFLUX, _FIXFLUX / "clients" / "fix-filedrop-client"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# Some service packages read it at import; nothing here connects to Postgres.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://ct:ct@127.0.0.1:1/ct")

from pipeline_capture import Captured, capture_all


@pytest.fixture(scope="session")
def captured(tmp_path_factory) -> Captured:
    return capture_all(tmp_path_factory.mktemp("filedrop"))
