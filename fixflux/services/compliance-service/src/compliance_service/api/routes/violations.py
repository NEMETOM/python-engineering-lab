from typing import Any

from fastapi import APIRouter, HTTPException, Query

from compliance_service.api.responses import ErrorDetail
from compliance_service.repository.violation_repository import ViolationRepository
from compliance_service.schemas.violation import (
    Severity,
    ViolationResponse,
    ViolationStatus,
    ViolationStatusUpdate,
    ViolationStatusUpdated,
)
from compliance_service.utils.logger import get_logger

router = APIRouter(prefix="/violations", tags=["violations"])
logger = get_logger(__name__)

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorDetail, "description": "No such violation"}
}


# severity/status accept any case ("high"); anything else is the standard 422.
@router.get("", response_model=list[ViolationResponse])
def list_violations(
    client_id: str | None = None,
    severity: Severity | None = None,
    status: ViolationStatus | None = None,
    rule_name: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
):
    repo = ViolationRepository()
    return repo.list_violations(
        client_id=client_id,
        severity=severity.value if severity else None,
        status=status.value if status else None,
        rule_name=rule_name,
        limit=limit,
    )


@router.get("/{violation_id}", response_model=ViolationResponse, responses=_NOT_FOUND)
def get_violation(violation_id: str):
    repo = ViolationRepository()
    violation = repo.get_by_id(violation_id)
    if not violation:
        raise HTTPException(status_code=404, detail="Violation not found")
    return violation


@router.patch(
    "/{violation_id}/status",
    response_model=ViolationStatusUpdated,
    responses=_NOT_FOUND,
)
def update_violation_status(violation_id: str, update: ViolationStatusUpdate):
    repo = ViolationRepository()
    updated = repo.update_status(violation_id, update.status.value, update.reviewed_by)
    if not updated:
        raise HTTPException(status_code=404, detail="Violation not found")
    logger.info(
        f"Violation {violation_id} status -> {update.status.value} "
        f"by {update.reviewed_by}"
    )
    return {"id": violation_id, "status": update.status}
