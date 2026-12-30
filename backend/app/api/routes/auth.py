from fastapi import APIRouter, Request, Response, status
from sqlalchemy import select

from app.api.dependencies import (
    CurrentUser,
    DbSession,
    EngineDep,
    SettingsDep,
    request_id,
)
from app.api.errors import AuthenticationError
from app.api.schemas import (
    LoginRequest,
    MembershipOut,
    MeResponse,
    RegisterRequest,
    SetAppearanceRequest,
    SetTimezoneRequest,
    SwitchTenantRequest,
    TokenResponse,
    UserOut,
)
from app.auth import service as auth_service
from app.config.settings import Settings
from app.database.entities import User
from app.tenancy import service as tenancy_service
from app.tenancy.service import validate_timezone

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "jarvis_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth"


def set_refresh_cookie(response: Response, settings: Settings, token: str) -> None:
    # httpOnly: unreadable by page scripts. SameSite=Strict + path scoping: only sent
    # to the auth endpoints, never on cross-site requests.
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=settings.refresh_token_ttl_seconds,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
    )


def token_response(settings: Settings, access_token: str) -> TokenResponse:
    return TokenResponse(access_token=access_token, expires_in=settings.access_token_ttl_seconds)


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, request: Request, engine: EngineDep) -> UserOut:
    user = await auth_service.register(
        engine,
        email=str(body.email),
        password=body.password,
        display_name=body.display_name,
        request_id=request_id(request),
        timezone=body.timezone,
    )
    return UserOut.model_validate(user)


@router.post("/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    engine: EngineDep,
    settings: SettingsDep,
) -> TokenResponse:
    issued = await auth_service.login(
        engine,
        settings,
        identifier=body.identifier,
        password=body.password,
        client_ip=request.client.host if request.client else None,
        request_id=request_id(request),
    )
    set_refresh_cookie(response, settings, issued.refresh_token)
    return token_response(settings, issued.access_token)


@router.post("/refresh")
async def refresh(
    request: Request, response: Response, engine: EngineDep, settings: SettingsDep
) -> TokenResponse:
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise AuthenticationError
    issued = await auth_service.refresh(
        engine, settings, refresh_token=token, request_id=request_id(request)
    )
    set_refresh_cookie(response, settings, issued.refresh_token)
    return token_response(settings, issued.access_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, engine: EngineDep, settings: SettingsDep) -> Response:
    token = request.cookies.get(REFRESH_COOKIE)
    if token:
        await auth_service.logout(engine, refresh_token=token, request_id=request_id(request))
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(
        REFRESH_COOKIE,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
    )
    return response


@router.get("/me")
async def me(session: DbSession, user: CurrentUser) -> MeResponse:
    account = (await session.execute(select(User).where(User.id == user.user_id))).scalar_one()
    memberships = await tenancy_service.list_my_memberships(session, user)
    active = user.active_tenant_id
    return MeResponse(
        user=_user_out(account),
        memberships=[MembershipOut.model_validate(m) for m in memberships],
        # Only report an active tenant the user still belongs to.
        active_tenant_id=active if any(m.tenant_id == active for m in memberships) else None,
    )


def _user_out(account: User) -> UserOut:
    choice = (account.settings or {}).get("appearance")
    out = UserOut.model_validate(account)
    if choice in ("system", "light", "dark"):
        out = out.model_copy(update={"appearance": choice})
    return out


@router.put("/me/appearance")
async def set_appearance(
    body: SetAppearanceRequest, session: DbSession, user: CurrentUser
) -> UserOut:
    """Light, dark or follow the device: the person's own choice, on every device."""
    account = (await session.execute(select(User).where(User.id == user.user_id))).scalar_one()
    account.settings = {**(account.settings or {}), "appearance": body.appearance}
    await session.flush()
    return _user_out(account)


@router.put("/me/timezone")
async def set_timezone(body: SetTimezoneRequest, session: DbSession, user: CurrentUser) -> UserOut:
    """The person's own time zone (their reminders and how times are shown to them)."""
    validate_timezone(body.timezone)
    account = (await session.execute(select(User).where(User.id == user.user_id))).scalar_one()
    account.timezone = body.timezone
    await session.flush()
    return _user_out(account)


@router.post("/switch-tenant", status_code=status.HTTP_204_NO_CONTENT)
async def switch_tenant(body: SwitchTenantRequest, session: DbSession, user: CurrentUser) -> None:
    await auth_service.switch_tenant(session, user, body.membership_id)
