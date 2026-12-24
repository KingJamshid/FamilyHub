import uuid

from fastapi import APIRouter, status

from app.api.dependencies import CurrentTenant, DbSession
from app.api.schemas import (
    CreateGuardianRequest,
    CreateRoleRequest,
    GuardianOut,
    PermissionOut,
    RoleOut,
    UpdateRolePermissionsRequest,
)
from app.tenancy import service as tenancy_service
from app.tenancy.service import RoleRow

router = APIRouter(tags=["roles"])


def _role_out(row: RoleRow) -> RoleOut:
    r = row.role
    return RoleOut(
        id=r.id,
        key=r.key,
        display_name=r.display_name,
        description=r.description,
        is_system=r.is_system,
        is_owner=r.is_owner,
        is_child=r.is_child,
        permissions=sorted(row.permissions),
    )


@router.get("/permissions")
async def list_permissions(session: DbSession, _ctx: CurrentTenant) -> list[PermissionOut]:
    rows = await tenancy_service.list_permission_catalogue(session)
    return [PermissionOut.model_validate(p) for p in rows]


@router.get("/roles")
async def list_roles(session: DbSession, ctx: CurrentTenant) -> list[RoleOut]:
    return [_role_out(r) for r in await tenancy_service.list_roles(session, ctx)]


@router.post("/roles", status_code=status.HTTP_201_CREATED)
async def create_role(body: CreateRoleRequest, session: DbSession, ctx: CurrentTenant) -> RoleOut:
    row = await tenancy_service.create_role(
        session,
        ctx,
        key=body.key,
        display_name=body.display_name,
        description=body.description,
        permissions=frozenset(body.permissions),
    )
    return _role_out(row)


@router.put("/roles/{role_id}/permissions")
async def update_role_permissions(
    role_id: uuid.UUID, body: UpdateRolePermissionsRequest, session: DbSession, ctx: CurrentTenant
) -> RoleOut:
    row = await tenancy_service.update_role_permissions(
        session, ctx, role_id, frozenset(body.permissions)
    )
    return _role_out(row)


@router.get("/guardians")
async def list_guardians(session: DbSession, ctx: CurrentTenant) -> list[GuardianOut]:
    rows = await tenancy_service.list_guardians(session, ctx)
    return [GuardianOut.model_validate(r) for r in rows]


@router.post("/guardians", status_code=status.HTTP_201_CREATED)
async def add_guardian(
    body: CreateGuardianRequest, session: DbSession, ctx: CurrentTenant
) -> GuardianOut:
    row = await tenancy_service.add_guardian(
        session,
        ctx,
        guardian_membership_id=body.guardian_membership_id,
        child_membership_id=body.child_membership_id,
    )
    return GuardianOut.model_validate(row)


@router.delete("/guardians/{relationship_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_guardian(
    relationship_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> None:
    await tenancy_service.remove_guardian(session, ctx, relationship_id)
