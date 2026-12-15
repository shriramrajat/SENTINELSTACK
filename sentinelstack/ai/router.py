from fastapi import APIRouter, HTTPException, status
from sentinelstack.ai.service import ai_service, AIUnavailableError

router = APIRouter(prefix="/ai", tags=["AI Insights"])

@router.get("/insight")
async def get_insight(minutes: int = 15):
    try:
        return await ai_service.analyze_recent_traffic(minutes)
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )
