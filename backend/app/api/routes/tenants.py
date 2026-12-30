import uuid

from fastapi import APIRouter, status

from app.api.dependencies import CurrentTenant, CurrentUser, DbSession
from app.api.schemas import (
    ChangeRoleRequest,
    CreateTenantRequest,
    MemberOut,
    MembershipOut,
    SetFamilyTimezoneRequest,
    TenantCreatedResponse,
    TenantOut,
    UpdateTenantRequest,
)
from app.tenancy import service as tenancy_service

router = APIRouter(prefix="/tenants", tags=["tenants"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_tenant(
    body: CreateTenantRequest, session: DbSession, user: CurrentUser
) -> TenantCreatedResponse:
    tenant, membership = await tenancy_service.provision_tenant(
        session,
        user,
        name=body.name,
        tenant_type=body.tenant_type,
        timezone=body.timezone,
        locale=body.locale,
    )
    return TenantCreatedResponse(
        tenant=TenantOut.model_validate(tenant), membership_id=membership.id
    )


@router.get("")
async def list_my_tenants(session: DbSession, user: CurrentUser) -> list[MembershipOut]:
    rows = await tenancy_service.list_my_memberships(session, user)
    return [MembershipOut.model_validate(r) for r in rows]


@router.get("/current")
async def get_current_tenant(session: DbSession, ctx: CurrentTenant) -> TenantOut:
    return TenantOut.model_validate(await tenancy_service.get_current_tenant(session, ctx))


@router.patch("/current")
async def update_current_tenant(
    body: UpdateTenantRequest, session: DbSession, ctx: CurrentTenant
) -> TenantOut:
    changes = body.model_dump(exclude_none=True)
    tenant = await tenancy_service.update_current_tenant(session, ctx, changes)
    return TenantOut.model_validate(tenant)


@router.put("/current/timezone")
async def set_family_timezone(
    body: SetFamilyTimezoneRequest, session: DbSession, ctx: CurrentTenant
) -> TenantOut:
    tenant = await tenancy_service.set_family_timezone(
        session, ctx, body.timezone, everyone=body.everyone
    )
    return TenantOut.model_validate(tenant)


@router.get("/current/members")
async def list_members(session: DbSession, ctx: CurrentTenant) -> list[MemberOut]:
    rows = await tenancy_service.list_members(session, ctx)
    return [
        MemberOut.model_validate(r).model_copy(
            update={"is_me": r.membership_id == ctx.membership_id}
        )
        for r in rows
    ]


@router.patch("/current/members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
async def change_member_role(
    membership_id: uuid.UUID, body: ChangeRoleRequest, session: DbSession, ctx: CurrentTenant
) -> None:
    await tenancy_service.change_member_role(session, ctx, membership_id, body.role_id)


@router.delete("/current/members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(membership_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await tenancy_service.remove_member(session, ctx, membership_id)
