"""Authentication: registration, sign-in, throttling, token rotation and revocation."""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.auth.tokens import ALGORITHM, AUDIENCE, ISSUER
from tests.integration.conftest import TEST_JWT_SECRET
from tests.integration.world import PASSWORD, World, register


async def _login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    return await client.post("/api/v1/auth/login", json={"identifier": email, "password": password})


async def _with_refresh(client: httpx.AsyncClient, path: str, refresh_token: str) -> httpx.Response:
    """POST with exactly this refresh token (never whatever the client jar holds)."""
    client.cookies.clear()
    return await client.post(path, headers={"Cookie": f"jarvis_refresh={refresh_token}"})


async def test_register_and_login(client: httpx.AsyncClient) -> None:
    email, user_id = await register(client, "reg")
    response = await _login(client, email)
    assert response.status_code == 200
    token = response.json()["access_token"]
    cookie = response.cookies.get("jarvis_refresh")
    assert cookie
    set_cookie = response.headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=strict" in set_cookie
    assert "path=/api/v1/auth" in set_cookie

    me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["user"]["id"] == str(user_id)
    assert me.json()["memberships"] == []


async def test_duplicate_registration_conflicts(client: httpx.AsyncClient) -> None:
    email, _ = await register(client, "dup")
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email.upper(), "password": PASSWORD, "display_name": "Dup"},
    )
    assert response.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"email": "short@example.com", "password": "short", "display_name": "X"},
        {"email": "not-an-email", "password": PASSWORD, "display_name": "X"},
        # Server-derived fields are rejected, never silently accepted.
        {
            "email": "extra@example.com",
            "password": PASSWORD,
            "display_name": "X",
            "tenant_id": str(uuid.uuid4()),
        },
    ],
)
async def test_registration_validation(client: httpx.AsyncClient, body: dict[str, str]) -> None:
    response = await client.post("/api/v1/auth/register", json=body)
    assert response.status_code == 422


async def test_wrong_password_and_unknown_user_look_identical(client: httpx.AsyncClient) -> None:
    email, _ = await register(client, "wrongpw")
    wrong = await _login(client, email, "not the password at all")
    unknown = await _login(client, f"nobody-{uuid.uuid4().hex[:6]}@example.com")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


async def test_repeated_failures_are_throttled(client: httpx.AsyncClient) -> None:
    email, _ = await register(client, "throttle")
    for _ in range(5):
        assert (await _login(client, email, "wrong password here")).status_code == 401
    # Even the correct password is refused while throttled.
    assert (await _login(client, email)).status_code == 429


async def test_password_is_stored_as_argon2id(
    client: httpx.AsyncClient, owner_engine: AsyncEngine
) -> None:
    _, user_id = await register(client, "hash")
    async with owner_engine.connect() as conn:
        stored = (
            await conn.execute(
                text("SELECT secret_hash FROM user_credentials WHERE user_id = :u"), {"u": user_id}
            )
        ).scalar_one()
    assert stored.startswith("$argon2id$")
    assert PASSWORD not in stored


@pytest.mark.parametrize(
    "variant", ["tampered", "wrong_secret", "alg_none", "expired", "not_access"]
)
async def test_invalid_access_tokens_are_rejected(client: httpx.AsyncClient, variant: str) -> None:
    email, user_id = await register(client, "tok")
    good = (await _login(client, email)).json()["access_token"]
    claims = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
        good, TEST_JWT_SECRET, algorithms=[ALGORITHM], audience=AUDIENCE
    )
    if variant == "tampered":
        token = good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB")
    elif variant == "wrong_secret":
        token = jwt.encode(  # pyright: ignore[reportUnknownMemberType]
            claims, "some-other-secret-0123456789abcdefgh", algorithm=ALGORITHM
        )
    elif variant == "alg_none":
        # An unsigned token: the classic "alg: none" attack.
        token = jwt.encode(claims, key=None, algorithm="none")  # pyright: ignore[reportArgumentType, reportUnknownMemberType]
    elif variant == "expired":
        claims["exp"] = datetime.now(UTC) - timedelta(minutes=1)
        token = jwt.encode(  # pyright: ignore[reportUnknownMemberType]
            claims, TEST_JWT_SECRET, algorithm=ALGORITHM
        )
    else:
        claims["typ"] = "refresh"
        token = jwt.encode(  # pyright: ignore[reportUnknownMemberType]
            claims, TEST_JWT_SECRET, algorithm=ALGORITHM
        )
    assert claims["iss"] == ISSUER and claims["sub"] == str(user_id)
    response = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


async def test_missing_token_is_rejected(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    assert (await client.get("/api/v1/vaults")).status_code == 401


async def test_refresh_rotates_and_reuse_revokes_session(client: httpx.AsyncClient) -> None:
    email, _ = await register(client, "rotate")
    login = await _login(client, email)
    first_refresh = login.cookies["jarvis_refresh"]
    access = login.json()["access_token"]

    rotated = await _with_refresh(client, "/api/v1/auth/refresh", first_refresh)
    assert rotated.status_code == 200
    second_refresh = rotated.cookies["jarvis_refresh"]
    assert second_refresh != first_refresh
    new_access = rotated.json()["access_token"]
    assert (
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"})
    ).status_code == 200

    # Presenting the already-used token again looks like theft: the session dies.
    reused = await _with_refresh(client, "/api/v1/auth/refresh", first_refresh)
    assert reused.status_code == 401
    for token in (access, new_access):
        me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 401
    still_valid = await _with_refresh(client, "/api/v1/auth/refresh", second_refresh)
    assert still_valid.status_code == 401


async def test_logout_revokes_session(client: httpx.AsyncClient) -> None:
    email, _ = await register(client, "logout")
    login = await _login(client, email)
    refresh_token = login.cookies["jarvis_refresh"]
    access = login.json()["access_token"]
    response = await _with_refresh(client, "/api/v1/auth/logout", refresh_token)
    assert response.status_code == 204
    assert (
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})
    ).status_code == 401
    assert (await _with_refresh(client, "/api/v1/auth/refresh", refresh_token)).status_code == 401


async def test_secrets_never_reach_logs(
    client: httpx.AsyncClient, capsys: pytest.CaptureFixture[str]
) -> None:
    email, _ = await register(client, "logs")
    login = await _login(client, email)
    await _login(client, email, "a wrong password value")
    output = capsys.readouterr()
    combined = output.out + output.err
    assert PASSWORD not in combined
    assert "a wrong password value" not in combined
    assert login.json()["access_token"] not in combined
    assert login.cookies["jarvis_refresh"] not in combined


async def test_appearance_is_each_persons_own(world: World) -> None:
    async with world.client() as client:
        before = (await client.get("/api/v1/auth/me", headers=world.alice.headers)).json()
        dark = await client.put(
            "/api/v1/auth/me/appearance", json={"appearance": "dark"}, headers=world.alice.headers
        )
        bad = await client.put(
            "/api/v1/auth/me/appearance", json={"appearance": "neon"}, headers=world.alice.headers
        )
        alices = (await client.get("/api/v1/auth/me", headers=world.alice.headers)).json()
        bobs = (await client.get("/api/v1/auth/me", headers=world.bob.headers)).json()
    assert before["user"]["appearance"] == "system"
    assert dark.status_code == 200 and dark.json()["appearance"] == "dark"
    assert bad.status_code == 422
    assert alices["user"]["appearance"] == "dark"
    assert bobs["user"]["appearance"] == "system"  # nobody else's changes
