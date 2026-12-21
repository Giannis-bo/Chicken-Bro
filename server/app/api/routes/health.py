from datetime import datetime, timezone
from time import monotonic

from fastapi import APIRouter, Request, Response


router = APIRouter()


@router.get("/health")
async def liveness(request: Request) -> dict[str, str]:
    return {
        "status": "ok",
        "requestId": request.state.request_id,
    }


@router.get("/api/v2/health/readiness")
def readiness(request: Request, response: Response) -> dict[str, object]:
    # Keep this synchronous so FastAPI dispatches blocking probes off the loop.
    response.headers["Cache-Control"] = "no-store"
    sampled_at = datetime.now(timezone.utc)
    started = monotonic()
    registry = request.app.state.readiness_registry
    states = registry.check_all()
    stale = monotonic() - started > 5
    overall = registry.overall_status(states)
    return {
        "status": "partial" if stale and overall == "ready" else overall,
        "sampledAt": sampled_at.isoformat(),
        "stale": stale,
        "requestId": request.state.request_id,
        "components": {
            name: {"status": state.status, "code": state.code}
            for name, state in states.items()
        },
    }
