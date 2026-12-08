from collections.abc import Iterator
from typing import Any

from compliance_service.infrastructure.db import SessionLocal
from compliance_service.models import ComplianceAuditTrail


class AuditRepository:
    def list_entries(
        self,
        client_id: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        session = SessionLocal()
        try:
            q = session.query(ComplianceAuditTrail)
            if client_id:
                q = q.filter(ComplianceAuditTrail.client_id == client_id)
            if event_type:
                q = q.filter(ComplianceAuditTrail.event_type == event_type)
            q = q.order_by(ComplianceAuditTrail.recorded_at.desc()).limit(limit)
            return [self._to_dict(e) for e in q.all()]
        finally:
            session.close()

    def iter_ascending(self, batch_size: int = 1000) -> Iterator[dict[str, Any]]:
        """Every record in id order, read in keyset-paginated batches so a
        full chain verification never holds the whole table in memory."""
        last_id = 0
        while True:
            session = SessionLocal()
            try:
                batch = (
                    session.query(ComplianceAuditTrail)
                    # Table column, same SQL: on these legacy Column() models mypy
                    # types the attribute as Never, so `.id > x` became `bool`.
                    .filter(ComplianceAuditTrail.__table__.c.id > last_id)
                    .order_by(ComplianceAuditTrail.id.asc())
                    .limit(batch_size)
                    .all()
                )
                rows = [self._to_record(e) for e in batch]
            finally:
                session.close()
            if not rows:
                return
            yield from rows
            last_id = rows[-1]["id"]

    @staticmethod
    def _to_record(e: ComplianceAuditTrail) -> dict[str, Any]:
        """Raw column values, as the verifier recomputes checksums from them."""
        return {
            "id": e.id,
            "event_type": e.event_type,
            "client_id": e.client_id,
            "entity_id": e.entity_id,
            "entity_type": e.entity_type,
            "action": e.action,
            "payload": e.payload,
            "checksum": e.checksum,
            "recorded_at": e.recorded_at,
            "prev_checksum": e.prev_checksum,
            "hash_alg": e.hash_alg,
            "source_topic": e.source_topic,
            "source_partition": e.source_partition,
            "source_offset": e.source_offset,
        }

    def _to_dict(self, e: ComplianceAuditTrail) -> dict[str, Any]:
        return {
            "id": e.id,
            "event_type": e.event_type,
            "client_id": e.client_id,
            "entity_id": e.entity_id,
            "entity_type": e.entity_type,
            "action": e.action,
            "payload": e.payload,
            "checksum": e.checksum,
            "recorded_at": e.recorded_at.isoformat() if e.recorded_at else None,
            "prev_checksum": e.prev_checksum,
            "hash_alg": e.hash_alg,
            "source_topic": e.source_topic,
            "source_partition": e.source_partition,
            "source_offset": e.source_offset,
        }
