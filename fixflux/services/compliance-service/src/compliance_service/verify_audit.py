"""Verify the compliance audit trail's checksums and hash chain.

    docker compose exec compliance-consumer python -m compliance_service.verify_audit

Prints a JSON report and exits 0 if every record checks out, 1 otherwise.

A CLI, not an HTTP route: compliance-api's port is published on all
interfaces, and a full-table scan is not something to expose unauthenticated
on a small droplet.

The chain cannot show that the newest rows were deleted (nothing links to
them). Record `last_id` and `head_checksum` from each run somewhere outside
this database: a later run whose chain no longer contains them has lost rows.
"""

import json
import sys

from compliance_service.engine.audit_logger import hmac_key
from compliance_service.engine.audit_verifier import verify_rows
from compliance_service.repository.audit_repository import AuditRepository


def main() -> int:
    report = verify_rows(AuditRepository().iter_ascending(), hmac_key())
    print(json.dumps(report.as_dict(), indent=2))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
