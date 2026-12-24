import uuid

from fastapi import APIRouter, Request, Response, status

from app.api.dependencies import (
    CurrentTenant,
    CurrentUser,
    DbSession,
    EngineDep,
    SettingsDep,
    request_id,
)
from app.api.routes.auth import set_refresh_cookie, token_response
from app.api.schemas import (
    AcceptedInvitationResponse,
    ChildOut,
    CreateChildRequest,
    CreateInvitationRequest,
    DeviceOut,
    InvitationCreatedResponse,
    InvitationOut,
    InvitationPreviewOut,
    InvitationTokenRequest,
    PairDeviceRequest,
    PairingCodeOut,
    SetPinRequest,
    TokenResponse,
)
from app.tenancy import onboarding

router = APIRouter(tags=["onboarding"])


# --- Invitations --------------------------------------------------------------------


@router.post("/invitations", status_code=status.HTTP_201_CREATED)
async def create_invitation(
    body: CreateInvitationRequest, session: DbSession, ctx: CurrentTenant, settings: SettingsDep
) -> InvitationCreatedResponse:
    invitation, url = await onboarding.create_invitation(
        session, ctx, settings, email=str(body.email), role_id=body.role_id
    )
    return InvitationCreatedResponse(
        invitation=InvitationOut.model_validate(invitation), invite_url=url
    )


@router.get("/invitations")
async def list_invitations(session: DbSession, ctx: CurrentTenant) -> list[InvitationOut]:
    rows = await onboarding.list_invitations(session, ctx)
    return [InvitationOut.model_validate(r) for r in rows]


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invitation(
    invitation_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> None:
    await onboarding.revoke_invitation(session, ctx, invitation_id)


@router.post("/invitations/preview")
async def preview_invitation(
    body: InvitationTokenRequest, session: DbSession, user: CurrentUser, settings: SettingsDep
) -> InvitationPreviewOut:
    preview = await onboarding.preview_invitation(session, settings, user, body.token)
    return InvitationPreviewOut.model_validate(preview)


@router.post("/invitations/accept")
async def accept_invitation(
    body: InvitationTokenRequest, session: DbSession, user: CurrentUser, settings: SettingsDep
) -> AcceptedInvitationResponse:
    membership = await onboarding.accept_invitation(session, settings, user, body.token)
    return AcceptedInvitationResponse(membership_id=membership.id, tenant_id=membership.tenant_id)


# --- Children -----------------------------------------------------------------------


@router.post("/children", status_code=status.HTTP_201_CREATED)
async def create_child(
    body: CreateChildRequest, session: DbSession, ctx: CurrentTenant
) -> ChildOut:
    child = await onboarding.create_child(
        session, ctx, display_name=body.display_name, username=body.username, pin=body.pin
    )
    return ChildOut.model_validate(child)


@router.post("/children/{membership_id}/pairing-codes", status_code=status.HTTP_201_CREATED)
async def issue_pairing_code(
    membership_id: uuid.UUID, session: DbSession, ctx: CurrentTenant, settings: SettingsDep
) -> PairingCodeOut:
    code, expires_at = await onboarding.issue_pairing_code(session, ctx, settings, membership_id)
    return PairingCodeOut(
        code=code, pair_url=f"{settings.public_app_url}/pair?code={code}", expires_at=expires_at
    )


@router.get("/children/{membership_id}/devices")
async def list_devices(
    membership_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> list[DeviceOut]:
    rows = await onboarding.list_child_devices(session, ctx, membership_id)
    return [DeviceOut.model_validate(d) for d in rows]


@router.delete(
    "/children/{membership_id}/devices/{session_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def revoke_device(
    membership_id: uuid.UUID, session_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> None:
    await onboarding.revoke_child_device(session, ctx, membership_id, session_id)


@router.put("/children/{membership_id}/pin", status_code=status.HTTP_204_NO_CONTENT)
async def set_pin(
    membership_id: uuid.UUID, body: SetPinRequest, session: DbSession, ctx: CurrentTenant
) -> None:
    await onboarding.set_child_pin(session, ctx, membership_id, body.pin)


# --- Device pairing (unauthenticated: the code is the credential) -------------------


@router.post("/auth/pair", tags=["auth"])
async def pair_device(
    body: PairDeviceRequest,
    request: Request,
    response: Response,
    engine: EngineDep,
    settings: SettingsDep,
) -> TokenResponse:
    issued = await onboarding.pair_device(
        engine,
        settings,
        code=body.code,
        device_name=body.device_name,
        pin=body.pin,
        client_ip=request.client.host if request.client else None,
        request_id=request_id(request),
    )
    set_refresh_cookie(response, settings, issued.refresh_token)
    return token_response(settings, issued.access_token)
