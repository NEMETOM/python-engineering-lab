"""Recompute and check the compliance audit trail's checksums and chain links.

Pure: takes rows (dicts with the table's columns) in ascending id order and
returns a report. Reading the rows is the repository's job.

What a clean report proves, and what it does not, depends on the rows'
hash_alg - see engine/audit_logger.py. Row ids are not checked for gaps: a
rolled-back insert consumes a sequence value, so gaps are normal. Deleted rows
are caught by the next row's prev_checksum instead.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from compliance_service.engine.audit_logger import (
    HASH_ALG_HMAC,
    HASH_ALG_SHA256,
    chained_checksum,
    legacy_checksum,
)

_CHAIN_RANK = {None: 0, HASH_ALG_SHA256: 1, HASH_ALG_HMAC: 2}


@dataclass
class Problem:
    id: int
    kind: str
    detail: str


@dataclass
class VerificationReport:
    rows_checked: int = 0
    legacy_rows: int = 0
    unkeyed_chained_rows: int = 0
    keyed_chained_rows: int = 0
    first_id: int | None = None
    last_id: int | None = None
    head_checksum: str | None = None
    problems: list[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "rows_checked": self.rows_checked,
            "legacy_rows": self.legacy_rows,
            "unkeyed_chained_rows": self.unkeyed_chained_rows,
            "keyed_chained_rows": self.keyed_chained_rows,
            "first_id": self.first_id,
            "last_id": self.last_id,
            "head_checksum": self.head_checksum,
            "problems": [vars(p) for p in self.problems],
        }


def verify_rows(
    rows: Iterable[dict[str, Any]], key: bytes | None
) -> VerificationReport:
    report = VerificationReport()
    prev: dict[str, Any] | None = None
    strongest = 0  # highest hash_alg rank seen so far: no downgrades after it

    for row in rows:
        row_id, alg = row["id"], row["hash_alg"]
        report.rows_checked += 1
        report.first_id = row_id if report.first_id is None else report.first_id
        report.last_id = row_id
        report.head_checksum = row["checksum"]

        if alg not in _CHAIN_RANK:
            report.problems.append(Problem(row_id, "unknown_hash_alg", repr(alg)))
            prev = row
            continue

        if _CHAIN_RANK[alg] < strongest:
            report.problems.append(
                Problem(
                    row_id,
                    "downgrade",
                    f"{alg or 'legacy'} record after a stronger chained record",
                )
            )
        strongest = max(strongest, _CHAIN_RANK[alg])

        if alg is None:
            report.legacy_rows += 1
            if row["checksum"] != legacy_checksum(row["payload"]):
                report.problems.append(
                    Problem(row_id, "checksum_mismatch", "legacy payload checksum")
                )
            prev = row
            continue

        if alg == HASH_ALG_HMAC:
            report.keyed_chained_rows += 1
            if key is None:
                report.problems.append(
                    Problem(row_id, "unverifiable", "AUDIT_HMAC_KEY is not set")
                )
                prev = row
                continue
        else:
            report.unkeyed_chained_rows += 1

        if row["checksum"] != chained_checksum(row, key):
            report.problems.append(
                Problem(row_id, "checksum_mismatch", "record fields or link altered")
            )

        if prev is None:
            if row["prev_checksum"] is not None:
                report.problems.append(
                    Problem(
                        row_id,
                        "predecessor_missing",
                        "first row links to a record that is not in the table",
                    )
                )
        elif row["prev_checksum"] != prev["checksum"]:
            report.problems.append(
                Problem(
                    row_id,
                    "broken_link",
                    f"prev_checksum does not match row {prev['id']}",
                )
            )
        prev = row

    return report
