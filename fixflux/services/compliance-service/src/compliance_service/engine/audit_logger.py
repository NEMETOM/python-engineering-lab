"""Hash-chained writer for the compliance audit trail.

Each record's checksum covers every column except `id` and `checksum` itself,
including `prev_checksum`, the checksum of the row written before it. Editing
any field of a row, deleting a row or reordering rows breaks either that row's
checksum or the next row's link; `compliance_service.verify_audit` checks both.

With `AUDIT_HMAC_KEY` set the checksum is an HMAC-SHA256, so someone with only
database access cannot recompute a valid chain after editing it. The key lives
in fixflux/.env on the same host as Postgres: anyone with host access has both.
Without the key the checksum is a plain SHA-256 chain, which detects accidental
change and edits made without recomputing the chain, nothing more.

Rows written before chaining existed have `hash_alg` NULL and a checksum of the
payload alone (see `legacy_checksum`).

Writes fail closed: any error is counted, logged and re-raised, so the consumer
can retry instead of processing an event that left no audit record.
"""

import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from compliance_service.infrastructure.db import SessionLocal
from compliance_service.models import ComplianceAuditTrail
from compliance_service.utils.logger import get_logger
from shared.observability.metrics import audit_write_failures

logger = get_logger(__name__)

HASH_ALG_HMAC = "hmac-sha256-chain-v1"
HASH_ALG_SHA256 = "sha256-chain-v1"

# Every column a chained checksum covers, in a fixed order. Changing this list
# changes every future checksum: add a new hash_alg version instead.
CHAINED_FIELDS = (
    "event_type",
    "client_id",
    "entity_id",
    "entity_type",
    "action",
    "payload",
    "recorded_at",
    "source_topic",
    "source_partition",
    "source_offset",
    "prev_checksum",
    "hash_alg",
)

# pg_advisory_xact_lock key serialising chain appends across both consumer
# threads and any other process. Arbitrary, but must never change.
CHAIN_LOCK_KEY = 7_316_052_001

_LAST_CHECKSUM_SQL = text(
    "SELECT checksum FROM compliance_audit_trail ORDER BY id DESC LIMIT 1"
)


@dataclass(frozen=True)
class KafkaSource:
    """Where an audited event was read from, so a record can be matched to
    the exact Kafka message (and duplicates from redelivery spotted)."""

    topic: str
    partition: int
    offset: int


def hmac_key() -> bytes | None:
    key = os.getenv("AUDIT_HMAC_KEY", "")
    return key.encode() if key else None


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def normalize_payload(payload: dict[str, Any]) -> Any:
    """The payload exactly as Postgres's JSON column will store and return it,
    so the hash at write time matches a recompute from the stored row."""
    return json.loads(_canonical(payload))


def utc_iso(value: datetime) -> str:
    """Postgres may return timestamptz in another zone; hash the UTC instant."""
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def legacy_checksum(payload: Any) -> str:
    """Checksum of rows written before chaining: SHA-256 of the payload only."""
    return hashlib.sha256(_canonical(payload).encode()).hexdigest()


def chained_checksum(fields: dict[str, Any], key: bytes | None) -> str:
    """Checksum of a chained record. `fields` must hold every CHAINED_FIELDS
    entry; `recorded_at` may be a datetime or an already-normalised string."""
    record = {name: fields[name] for name in CHAINED_FIELDS}
    if isinstance(record["recorded_at"], datetime):
        record["recorded_at"] = utc_iso(record["recorded_at"])
    data = _canonical(record).encode()
    if fields["hash_alg"] == HASH_ALG_HMAC:
        if key is None:
            raise ValueError(f"{HASH_ALG_HMAC} record needs AUDIT_HMAC_KEY")
        return hmac.new(key, data, hashlib.sha256).hexdigest()
    if fields["hash_alg"] == HASH_ALG_SHA256:
        return hashlib.sha256(data).hexdigest()
    raise ValueError(f"unknown hash_alg {fields['hash_alg']!r}")


class AuditLogger:
    """Appends hash-chained records to the compliance audit trail."""

    def __init__(self, key: bytes | None = None) -> None:
        self._key = key if key is not None else hmac_key()
        self._hash_alg = HASH_ALG_HMAC if self._key else HASH_ALG_SHA256
        if not self._key:
            logger.warning(
                "AUDIT_HMAC_KEY is not set: audit trail checksums are an "
                "unkeyed SHA-256 chain, recomputable by anyone with DB write access"
            )

    def log(
        self,
        event_type: str,
        action: str,
        payload: dict[str, Any],
        client_id: str | None = None,
        entity_id: str | None = None,
        entity_type: str | None = None,
        source: KafkaSource | None = None,
    ) -> None:
        session = SessionLocal()
        try:
            # Held until commit: no other writer can read the same chain head.
            session.execute(
                text("SELECT pg_advisory_xact_lock(:k)"), {"k": CHAIN_LOCK_KEY}
            )
            fields: dict[str, Any] = {
                "event_type": event_type,
                "client_id": client_id,
                "entity_id": entity_id,
                "entity_type": entity_type,
                "action": action,
                "payload": normalize_payload(payload),
                "recorded_at": datetime.now(UTC),
                "source_topic": source.topic if source else None,
                "source_partition": source.partition if source else None,
                "source_offset": source.offset if source else None,
                "prev_checksum": session.execute(_LAST_CHECKSUM_SQL).scalar(),
                "hash_alg": self._hash_alg,
            }
            checksum = chained_checksum(fields, self._key)
            session.add(ComplianceAuditTrail(**fields, checksum=checksum))
            session.commit()
        except Exception:
            session.rollback()
            audit_write_failures.inc()
            logger.exception(
                f"audit_write_failed | event_type={event_type} action={action}"
                f" client={client_id}"
            )
            raise
        finally:
            session.close()
