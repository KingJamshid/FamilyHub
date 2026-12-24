"""Server-side permission checks. The frontend and the LLM are never trusted for these."""

from app.api.errors import PermissionDeniedError
from app.tenancy.context import TenantContext


def require(ctx: TenantContext, *permissions: str) -> None:
    """Raise PERMISSION_DENIED unless the member holds every listed permission."""
    if not all(ctx.has(p) for p in permissions):
        raise PermissionDeniedError
