from fastapi import APIRouter

from compliance_service.api.responses import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health():
    return {"status": "ok", "service": "compliance-service"}
