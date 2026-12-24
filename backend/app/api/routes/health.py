from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.diagnostics import CheckStatus, readiness_checks

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str


class ReadinessCheck(BaseModel):
    name: str
    status: CheckStatus


class ReadinessResponse(BaseModel):
    status: str
    checks: list[ReadinessCheck]


@router.get("/health")
async def health() -> HealthResponse:
    """Liveness: the process is up. Does not touch dependencies."""
    return HealthResponse(status="ok")


@router.get("/ready", response_model=ReadinessResponse)
async def ready(request: Request) -> JSONResponse:
    """Readiness: dependencies required to serve traffic are available.

    Only check names and statuses are returned; failure details stay in server logs.
    """
    results = await readiness_checks(request.app.state.engine)
    is_ready = all(r.status is not CheckStatus.FAIL for r in results if r.critical)
    body = ReadinessResponse(
        status="ready" if is_ready else "not_ready",
        checks=[ReadinessCheck(name=r.name, status=r.status) for r in results],
    )
    return JSONResponse(status_code=200 if is_ready else 503, content=body.model_dump(mode="json"))
