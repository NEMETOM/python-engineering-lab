"""Request and response models for the violation, risk and audit endpoints.

Response models mirror what the repositories return (violation_repository,
audit_repository) field for field, and are closed (extra="forbid"): a field
added to a repository dict without being declared here fails the request
instead of reaching clients undocumented. Nullability follows the database
columns: a column with only an ORM default is still nullable in Postgres.
"""

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _CaseInsensitiveEnum(str, Enum):
    """Accepts any case on input ("high" -> HIGH), documents the canonical
    values, and rejects anything else with the standard 422 body."""

    @classmethod
    def _missing_(cls, value: object) -> "_CaseInsensitiveEnum | None":
        if isinstance(value, str):
            return cls.__members__.get(value.upper())
        return None


class Severity(_CaseInsensitiveEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ViolationStatus(_CaseInsensitiveEnum):
    OPEN = "OPEN"
    REVIEWED = "REVIEWED"
    DISMISSED = "DISMISSED"
    ESCALATED = "ESCALATED"


class ViolationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    rule_name: str
    rule_category: str
    client_id: str | None
    symbol: str | None
    order_id: str | None
    severity: str
    description: str
    status: str | None
    risk_contribution: float | None = Field(allow_inf_nan=False)
    detected_at: datetime | None
    reviewed_at: datetime | None
    reviewed_by: str | None


class ViolationStatusUpdate(BaseModel):
    status: ViolationStatus
    reviewed_by: str | None = None


class ViolationStatusUpdated(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    status: ViolationStatus


class RiskScoreResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str
    risk_score: float = Field(allow_inf_nan=False)
    violation_count: int
    last_violation_at: datetime | None
    is_high_risk: bool | None
    updated_at: datetime | None


class AuditEntryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    event_type: str
    client_id: str | None
    entity_id: str | None
    entity_type: str | None
    action: str
    payload: dict[str, Any]
    checksum: str | None
    recorded_at: datetime | None
    # Hash chain and Kafka provenance (null on rows written before chaining).
    prev_checksum: str | None
    hash_alg: str | None
    source_topic: str | None
    source_partition: int | None
    source_offset: int | None
