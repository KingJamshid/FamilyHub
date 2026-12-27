import uuid
from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated, Any, cast
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.errors import PermissionDeniedError
from app.api.schemas import RequestModel
from app.audit.service import record
from app.database.entities import AuthSession, IntegrationConnection
from app.database.session import set_rls_context, transaction
from app.integrations import caldav, event_cache, family, google, mail, microsoft, oauth_apps
from app.integrations import service as integrations
from app.integrations.service import ConnectionView, InvalidIntegrationError
from app.models.services import AIServices
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext, UserContext, resolve_tenant_context
from app.tenancy.permissions import require
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext
from app.tools.calendar import ListEventsArgs, list_events, writable_calendars

router = APIRouter(tags=["integrations"])


class ConnectionOut(BaseModel):
    """Never includes credentials or feed URLs."""

    id: uuid.UUID
    kind: str
    display_name: str
    scope: str
    status: str
    last_error: str | None
    last_synced_at: datetime | None
    details: dict[str, Any]
    can_manage: bool


class AddICalRequest(RequestModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=10, max_length=2000)


class CalendarOut(BaseModel):
    text: str


def _out(view: ConnectionView) -> ConnectionOut:
    c = view.connection
    return ConnectionOut(
        id=c.id,
        kind=c.kind,
        display_name=c.display_name,
        scope="family" if c.visibility == "family_shared" else "personal",
        status=c.status,
        last_error=c.last_error,
        last_synced_at=c.last_synced_at,
        details={
            **{k: v for k, v in c.config.items() if k in ("host", "account")},
            # CalDAV calendar names (never their URLs).
            **(
                {"calendars": [str(x["name"]) for x in c.config.get("calendars", [])]}
                if c.kind == "caldav"
                else {}
            ),
        },
        can_manage=view.can_manage,
    )


def _ai(request: Request) -> AIServices:
    return request.app.state.ai


@router.get("/integrations")
async def list_connections(session: DbSession, ctx: CurrentTenant) -> list[ConnectionOut]:
    return [_out(v) for v in await integrations.list_connections(session, ctx)]


@router.post("/integrations/ical", status_code=status.HTTP_201_CREATED)
async def add_ical(
    body: AddICalRequest, request: Request, session: DbSession, ctx: CurrentTenant
) -> ConnectionOut:
    connection = await integrations.add_ical(
        session, ctx, _ai(request).secrets, name=body.name, url=body.url
    )
    return _out(ConnectionView(connection, True))


class AddCalDavRequest(RequestModel):
    name: str = Field(default="iCloud calendar", min_length=1, max_length=120)
    url: str = Field(default=caldav.ICLOUD_URL, min_length=10, max_length=500)
    username: str = Field(min_length=3, max_length=200, description="e.g. your Apple ID")
    # For iCloud: an app-specific password from account.apple.com, not the Apple ID password.
    password: str = Field(min_length=4, max_length=200)


@router.post("/integrations/caldav", status_code=status.HTTP_201_CREATED)
async def add_caldav(
    body: AddCalDavRequest, request: Request, engine: EngineDep, ctx: CurrentTenant
) -> ConnectionOut:
    """Connect a calendar Jarvis can change (iCloud, Fastmail, Nextcloud...). The password
    is checked by signing in and listing calendars before anything is stored."""
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    require(ctx, P.ADMIN_INTEGRATIONS)  # family accounts: owners and admins
    async with tenant_transaction(engine, ctx) as session:  # refused before the password is tried
        await integrations.ensure_room(session, ctx, "caldav")
    account = caldav.Account(body.url.strip(), body.username.strip(), body.password)
    calendars = await caldav.discover(account)
    async with tenant_transaction(engine, ctx) as session:
        connection = await integrations.add_account(
            session,
            ctx,
            _ai(request).secrets,
            kind="caldav",
            display_name=body.name,
            config={
                "host": urlsplit(account.url).hostname,
                "account": account.username,
                "calendars": [{"href": c.href, "name": c.name} for c in calendars],
                "default_calendar": calendars[0].href,
            },
            secret={"url": account.url, "username": account.username, "password": body.password},
        )
        return _out(ConnectionView(connection, True))


class AddImapRequest(RequestModel):
    address: EmailStr
    # An app password (Gmail, iCloud and Yahoo require one with two-step sign-in).
    password: str = Field(min_length=4, max_length=200)
    username: str | None = Field(default=None, max_length=200)
    imap_host: str | None = Field(default=None, max_length=200)
    smtp_host: str | None = Field(default=None, max_length=200)
    smtp_port: int | None = Field(default=None)


@router.post("/integrations/imap", status_code=status.HTTP_201_CREATED)
async def add_imap(
    body: AddImapRequest, request: Request, engine: EngineDep, ctx: CurrentTenant
) -> ConnectionOut:
    """Connect an email account over IMAP/SMTP. Well-known providers are filled in; the
    password is checked by signing in to both servers before anything is stored."""
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    require(ctx, P.ADMIN_INTEGRATIONS)  # family accounts: owners and admins
    async with tenant_transaction(engine, ctx) as session:  # refused before the password is tried
        await integrations.ensure_room(session, ctx, "imap")
    address = str(body.address).lower()
    preset = mail.preset_for(address)
    imap_host = body.imap_host or (preset[0] if preset else None)
    smtp_host = body.smtp_host or (preset[1] if preset else None)
    smtp_port = body.smtp_port or (preset[2] if preset else 587)
    if not imap_host or not smtp_host:
        raise InvalidIntegrationError("Enter the incoming (IMAP) and outgoing (SMTP) server names.")
    usernames = [body.username] if body.username else [address]
    if not body.username and address.endswith(("@icloud.com", "@me.com", "@mac.com")):
        usernames.append(address.split("@")[0])  # iCloud sometimes wants just the name
    account: mail.Account | None = None
    error: mail.MailError | None = None
    for username in usernames:
        candidate = mail.Account(address, username, body.password, imap_host, smtp_host, smtp_port)
        try:
            await mail.client.verify(candidate)
        except mail.MailError as exc:
            error = exc
            continue
        account = candidate
        break
    if account is None:
        raise error or mail.MailError()
    async with tenant_transaction(engine, ctx) as session:
        connection = await integrations.add_account(
            session,
            ctx,
            _ai(request).secrets,
            kind="imap",
            display_name=f"Email ({address})",
            config={"host": imap_host, "account": address},
            secret=asdict(account),
        )
        return _out(ConnectionView(connection, True))


@router.delete("/integrations/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_connection(
    connection_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> None:
    await integrations.remove(session, ctx, connection_id)


@router.get("/calendar/events", tags=["calendar"])
async def calendar_events(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
    start: date | None = None,
    days: Annotated[int, Query(ge=1, le=31)] = 7,
) -> CalendarOut:
    """The same view of the calendar that Jarvis's calendar tool sees."""
    require(ctx, P.CALENDAR_READ)
    result = await list_events(
        ToolContext(engine, ctx, settings, _ai(request).secrets),
        ListEventsArgs(start_date=start, days=days),
    )
    return CalendarOut(text=result.content)


class WritableCalendarOut(BaseModel):
    key: str
    name: str
    account: str
    is_default: bool


class SetDefaultCalendar(RequestModel):
    key: str = Field(min_length=5, max_length=700)


@router.get("/calendar/writable", tags=["calendar"])
async def writable(
    request: Request, engine: EngineDep, settings: SettingsDep, ctx: CurrentTenant
) -> list[WritableCalendarOut]:
    """The family calendars Jarvis can add events to (parents only), default first."""
    require(ctx, P.CALENDAR_READ)
    found = await writable_calendars(ToolContext(engine, ctx, settings, _ai(request).secrets))
    return [
        WritableCalendarOut(key=c.key, name=c.name, account=c.account, is_default=c.is_default)
        for c in found
    ]


@router.put("/calendar/default", tags=["calendar"])
async def set_default_calendar(
    body: SetDefaultCalendar,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    session: DbSession,
    ctx: CurrentTenant,
) -> list[WritableCalendarOut]:
    """Where new events go when nobody names a calendar."""
    require(ctx, P.CALENDAR_WRITE)
    tool_ctx = ToolContext(engine, ctx, settings, _ai(request).secrets)
    calendars = await writable_calendars(tool_ctx)
    chosen = next((c for c in calendars if c.key == body.key), None)
    if chosen is None:
        raise InvalidIntegrationError("That isn't one of the family's calendars.")
    owned = (
        await session.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.tenant_id == ctx.tenant_id,
                IntegrationConnection.visibility == "family_shared",
                IntegrationConnection.kind.in_(("caldav", "google", "microsoft")),
            )
        )
    ).scalars()
    for connection in owned:
        config = {k: v for k, v in connection.config.items() if k != "preferred"}
        if str(connection.id) == chosen.connection_id:
            config["preferred"] = True
            if chosen.key.startswith(("dav:", "google:")):
                config["default_calendar"] = chosen.key.split(":", 2)[2]
        connection.config = config
    await record(
        session,
        ctx,
        "calendar.default_changed",
        resource_type="integration_connection",
        resource_id=uuid.UUID(chosen.connection_id),
        metadata={"calendar": chosen.name},
    )
    await session.flush()
    # (Built here: the change isn't committed yet, so a fresh read wouldn't see it.)
    return [
        WritableCalendarOut(key=c.key, name=c.name, account=c.account, is_default=c is chosen)
        for c in [chosen, *(c for c in calendars if c is not chosen)]
    ]


# --- The family's accounts (one email, one calendar) ---------------------------------


class AccountChoice(BaseModel):
    id: uuid.UUID
    name: str
    kind: str


class CalendarChoice(BaseModel):
    key: str  # an iCloud calendar's address or a Google calendar's id
    name: str
    included: bool


class FamilyAccountsOut(BaseModel):
    email: AccountChoice | None
    calendar: AccountChoice | None
    # Accounts that could be the family calendar (Outlook and one calendar account).
    calendar_options: list[AccountChoice]
    # The calendar account's calendars, and which of them are the family's.
    calendars: list[CalendarChoice]
    can_manage: bool


class SetFamilyAccounts(RequestModel):
    calendar: uuid.UUID | None = None
    calendars: list[str] | None = Field(default=None, max_length=100)


def _choice(c: IntegrationConnection | None) -> AccountChoice | None:
    return None if c is None else AccountChoice(id=c.id, name=c.display_name, kind=c.kind)


def _calendars_of(c: IntegrationConnection | None) -> list[tuple[str, str]]:
    if c is None or c.kind not in ("caldav", "google"):
        return []
    field = "href" if c.kind == "caldav" else "id"
    return [
        (str(x[field]), str(x.get("name") or "Calendar"))
        for x in cast(list[dict[str, Any]], c.config.get("calendars") or [])
        if x.get(field)
    ]


async def _family_out(session: DbSession, ctx: TenantContext) -> FamilyAccountsOut:
    accounts = await family.family_accounts(session, ctx)
    rows = await family.connections(session, ctx)
    return FamilyAccountsOut(
        email=_choice(accounts.email),
        calendar=_choice(accounts.calendar),
        calendar_options=[
            AccountChoice(id=c.id, name=c.display_name, kind=c.kind)
            for c in rows
            if c.kind in family.CALENDAR_KINDS
        ],
        calendars=[
            CalendarChoice(
                key=key,
                name=name,
                included=accounts.calendars is None or key in accounts.calendars,
            )
            for key, name in _calendars_of(accounts.calendar)
        ],
        can_manage=ctx.has(P.ADMIN_INTEGRATIONS) and not ctx.is_child,
    )


@router.get("/integrations/family")
async def family_accounts(session: DbSession, ctx: CurrentTenant) -> FamilyAccountsOut:
    """Which account is the family's email and which its calendar (every member sees)."""
    return await _family_out(session, ctx)


@router.put("/integrations/family")
async def set_family_accounts(
    body: SetFamilyAccounts, session: DbSession, ctx: CurrentTenant
) -> FamilyAccountsOut:
    """Choose the family calendar account, and which of its calendars are the family's."""
    if ctx.is_child:
        raise PermissionDeniedError("Children can't change the family's accounts.")
    require(ctx, P.ADMIN_INTEGRATIONS)
    rows = await family.connections(session, ctx)
    calendar = None
    if body.calendar is not None:
        calendar = next(
            (c for c in rows if c.id == body.calendar and c.kind in family.CALENDAR_KINDS), None
        )
        if calendar is None:
            raise InvalidIntegrationError("That isn't one of the family's calendar accounts.")
    if body.calendars is not None:
        target = calendar or (await family.family_accounts(session, ctx)).calendar
        known = {key for key, _ in _calendars_of(target)}
        if not body.calendars or not set(body.calendars) <= known:
            raise InvalidIntegrationError("Choose at least one of the account's calendars.")
    await family.choose(
        session,
        ctx,
        calendar=str(calendar.id) if calendar is not None else None,
        calendars=body.calendars,
        set_calendars=body.calendars is not None,
    )
    event_cache.forget_tenant(ctx.tenant_id)  # different calendars from now on
    await record(
        session,
        ctx,
        "integrations.family_accounts_changed",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"calendar": str(body.calendar) if body.calendar else None},
    )
    return await _family_out(session, ctx)


# --- Microsoft sign-in --------------------------------------------------------------


class AvailabilityOut(BaseModel):
    microsoft: bool
    google: bool
    web_search: bool
    encryption: bool


class StartOut(BaseModel):
    authorize_url: str


@router.get("/integrations/available")
async def available(
    request: Request, settings: SettingsDep, session: DbSession, ctx: CurrentTenant
) -> AvailabilityOut:
    box = _ai(request).secrets
    return AvailabilityOut(
        microsoft=await oauth_apps.app_for(session, ctx, settings, box, "microsoft") is not None,
        google=await oauth_apps.app_for(session, ctx, settings, box, "google") is not None,
        web_search=bool(
            settings.google_search_api_key.get_secret_value() and settings.google_search_engine_id
        ),
        encryption=_ai(request).secrets.available,
    )


@router.get("/integrations/microsoft/start")
async def microsoft_start(
    request: Request, settings: SettingsDep, session: DbSession, ctx: CurrentTenant
) -> StartOut:
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    require(ctx, P.ADMIN_INTEGRATIONS)  # family accounts: owners and admins
    box = _ai(request).secrets
    app = await oauth_apps.app_for(session, ctx, settings, box, "microsoft")
    return StartOut(authorize_url=microsoft.authorization_url(settings, box, ctx, app))


async def _signin_context(engine: Any, signin: Any) -> TenantContext | None:
    """The member behind an OAuth state, if their session and membership are still live.
    A redirect carries no bearer token, so this is what authenticates the callback."""
    async with transaction(engine) as session:
        await set_rls_context(session, user_id=signin.user_id)
        live_session = (
            await session.execute(
                select(AuthSession.id).where(
                    AuthSession.id == signin.session_id,
                    AuthSession.user_id == signin.user_id,
                    AuthSession.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        ctx = (
            await resolve_tenant_context(
                session, UserContext(signin.user_id, signin.session_id), signin.tenant_id
            )
            if live_session
            else None
        )
    if ctx is None or ctx.membership_id != signin.membership_id or ctx.is_child:
        return None
    return ctx


@router.get("/integrations/microsoft/callback", include_in_schema=False)
async def microsoft_callback(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Microsoft redirects the browser here. There's no bearer token on a redirect, so the
    encrypted state identifies the member, and their session and membership are re-checked."""
    back = f"{settings.public_app_url.rstrip('/')}/integrations"
    box = _ai(request).secrets
    signin = microsoft.read_state(box, state) if state else None
    if error or not code or signin is None:
        return RedirectResponse(f"{back}?microsoft=cancelled", status_code=303)
    ctx = await _signin_context(engine, signin)
    if ctx is None:
        return RedirectResponse(f"{back}?microsoft=error", status_code=303)
    async with tenant_transaction(engine, ctx) as session:
        app = await oauth_apps.app_for(session, ctx, settings, box, "microsoft")
    if app is None:
        return RedirectResponse(f"{back}?microsoft=error", status_code=303)
    try:
        tokens = await microsoft.exchange_code(settings, app, code, signin.verifier)
        account = await microsoft.account_email(tokens["access_token"])
    except microsoft.MicrosoftError:
        return RedirectResponse(f"{back}?microsoft=error", status_code=303)
    async with tenant_transaction(engine, ctx) as session:
        await integrations.save_microsoft(session, ctx, box, account=account, tokens=tokens)
    return RedirectResponse(f"{back}?microsoft=connected", status_code=303)


# --- Google sign-in -----------------------------------------------------------------


@router.get("/integrations/google/start")
async def google_start(
    request: Request, settings: SettingsDep, session: DbSession, ctx: CurrentTenant
) -> StartOut:
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    require(ctx, P.ADMIN_INTEGRATIONS)  # family accounts: owners and admins
    box = _ai(request).secrets
    app = await oauth_apps.app_for(session, ctx, settings, box, "google")
    return StartOut(authorize_url=google.authorization_url(settings, box, ctx, app))


@router.get("/integrations/google/callback", include_in_schema=False)
async def google_callback(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Google redirects the browser here; the sealed state identifies the member."""
    back = f"{settings.public_app_url.rstrip('/')}/integrations"
    box = _ai(request).secrets
    signin = google.read_state(box, state) if state else None
    if error or not code or signin is None:
        return RedirectResponse(f"{back}?google=cancelled", status_code=303)
    ctx = await _signin_context(engine, signin)
    if ctx is None:
        return RedirectResponse(f"{back}?google=error", status_code=303)
    async with tenant_transaction(engine, ctx) as session:
        app = await oauth_apps.app_for(session, ctx, settings, box, "google")
    if app is None:
        return RedirectResponse(f"{back}?google=error", status_code=303)
    try:
        tokens = await google.exchange_code(settings, app, code, signin.verifier)
        account = await google.account_email(tokens["access_token"])
        calendars = await google.calendars(tokens["access_token"])
    except google.GoogleError:
        return RedirectResponse(f"{back}?google=error", status_code=303)
    async with tenant_transaction(engine, ctx) as session:
        await integrations.save_google(
            session, ctx, box, account=account, tokens=tokens, calendars=calendars
        )
    return RedirectResponse(f"{back}?google=connected", status_code=303)


# --- The family's own sign-in apps (Outlook, Google) --------------------------------


class SignInAppOut(BaseModel):
    provider: str
    ready: bool  # sign-in can be used (the family's app, or the server's)
    source: str | None  # "family" | "server" | None
    client_id: str | None  # the family's own (not secret); never the server's or a secret
    redirect_uri: str  # what to register with Microsoft/Google
    can_change: bool


class SetSignInApp(RequestModel):
    client_id: str = Field(min_length=8, max_length=200)
    # Leave out to keep the current secret and change only the client ID.
    client_secret: str | None = Field(default=None, min_length=8, max_length=400)


def _redirect(settings: Any, provider: str) -> str:
    return (
        microsoft.redirect_uri(settings)
        if provider == "microsoft"
        else google.redirect_uri(settings)
    )


async def _app_out(
    request: Request, settings: Any, session: Any, ctx: TenantContext, provider: str
) -> SignInAppOut:
    box = _ai(request).secrets
    app = await oauth_apps.app_for(session, ctx, settings, box, provider)
    own = await oauth_apps.family_row(session, ctx, provider)
    return SignInAppOut(
        provider=provider,
        ready=app is not None,
        source=app.source if app else None,
        client_id=own.client_id if own else None,
        redirect_uri=_redirect(settings, provider),
        can_change=ctx.has(P.ADMIN_INTEGRATIONS) and not ctx.is_child,
    )


@router.get("/integrations/apps")
async def sign_in_apps(
    request: Request, settings: SettingsDep, session: DbSession, ctx: CurrentTenant
) -> list[SignInAppOut]:
    return [await _app_out(request, settings, session, ctx, p) for p in oauth_apps.PROVIDERS]


@router.put("/integrations/apps/{provider}")
async def set_sign_in_app(
    provider: oauth_apps.Provider,
    body: SetSignInApp,
    request: Request,
    settings: SettingsDep,
    session: DbSession,
    ctx: CurrentTenant,
) -> SignInAppOut:
    """The family's own app registration (owners and admins). The secret is never shown."""
    await oauth_apps.save(
        session, ctx, _ai(request).secrets, provider, body.client_id, body.client_secret
    )
    return await _app_out(request, settings, session, ctx, provider)


@router.delete("/integrations/apps/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_sign_in_app(
    provider: oauth_apps.Provider, session: DbSession, ctx: CurrentTenant
) -> None:
    await oauth_apps.remove(session, ctx, provider)
