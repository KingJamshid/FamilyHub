"""Invitations, child accounts, device pairing, PINs and device management (BUILD_SPEC §71)."""

import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.world import Actor, World, login, register


def _token(invite_url: str) -> str:
    return parse_qs(urlparse(invite_url).query)["token"][0]


async def _invite(
    client: httpx.AsyncClient, actor: Actor, email: str, role_id: uuid.UUID
) -> httpx.Response:
    return await client.post(
        "/api/v1/invitations", json={"email": email, "role_id": str(role_id)}, headers=actor.headers
    )


async def _new_actor(client: httpx.AsyncClient, world: World, name: str) -> Actor:
    email, user_id = await register(client, name)
    return await login(client, world.app.state.settings, name, email, user_id)


async def _members(client: httpx.AsyncClient, actor: Actor) -> dict[str, dict[str, object]]:
    rows = (await client.get("/api/v1/tenants/current/members", headers=actor.headers)).json()
    return {r["display_name"]: r for r in rows}


# --- Invitations --------------------------------------------------------------------


async def test_adult_invitation_flow(world: World) -> None:
    async with world.client() as client:
        carol = await _new_actor(client, world, "carol")
        created = await _invite(client, world.alice, carol.email, world.a.roles["adult_member"])
        assert created.status_code == 201
        token = _token(created.json()["invite_url"])

        preview = await client.post(
            "/api/v1/invitations/preview", json={"token": token}, headers=carol.headers
        )
        assert preview.status_code == 200
        assert preview.json()["tenant_name"] == "Smith Family"
        assert preview.json()["invited_by"] == "Alice"

        accepted = await client.post(
            "/api/v1/invitations/accept", json={"token": token}, headers=carol.headers
        )
        assert accepted.status_code == 200
        assert accepted.json()["tenant_id"] == str(world.a.tenant_id)
        # Accepting switches carol into the family.
        tenant = await client.get("/api/v1/tenants/current", headers=carol.headers)
        assert tenant.json()["id"] == str(world.a.tenant_id)
        members = await _members(client, world.alice)
        assert members["Carol"]["role_key"] == "adult_member"
        # carol's personal vault is private: alice (owner) can't see it.
        vaults = (await client.get("/api/v1/vaults", headers=carol.headers)).json()
        mine = next(v for v in vaults if v["is_mine"])
        hidden = await client.get(f"/api/v1/vaults/{mine['id']}", headers=world.alice.headers)
        assert hidden.status_code == 404

        # Single use.
        again = await client.post(
            "/api/v1/invitations/accept", json={"token": token}, headers=carol.headers
        )
        assert again.status_code == 400


async def test_invitation_is_bound_to_the_invited_email(world: World) -> None:
    async with world.client() as client:
        carol = await _new_actor(client, world, "carol")
        created = await _invite(client, world.alice, carol.email, world.a.roles["adult_member"])
        token = _token(created.json()["invite_url"])
        for intruder in (world.frank, world.bob_c):
            for path in ("/api/v1/invitations/preview", "/api/v1/invitations/accept"):
                response = await client.post(path, json={"token": token}, headers=intruder.headers)
                assert response.status_code == 400
        # A made-up token is rejected the same way.
        fake = await client.post(
            "/api/v1/invitations/accept",
            json={"token": "x" * 43},
            headers=carol.headers,
        )
        assert fake.status_code == 400


async def test_revoked_and_expired_invitations_cannot_be_used(
    world: World, owner_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        carol = await _new_actor(client, world, "carol")
        revoked = await _invite(client, world.alice, carol.email, world.a.roles["adult_member"])
        invitation_id = revoked.json()["invitation"]["id"]
        assert (
            await client.delete(f"/api/v1/invitations/{invitation_id}", headers=world.alice.headers)
        ).status_code == 204
        response = await client.post(
            "/api/v1/invitations/accept",
            json={"token": _token(revoked.json()["invite_url"])},
            headers=carol.headers,
        )
        assert response.status_code == 400

        dave = await _new_actor(client, world, "dave")
        expiring = await _invite(client, world.alice, dave.email, world.a.roles["adult_member"])
        async with owner_engine.begin() as conn:
            await conn.execute(
                text("UPDATE access_codes SET expires_at = :t WHERE subject_id = :id"),
                {
                    "t": datetime.now(UTC) - timedelta(minutes=1),
                    "id": uuid.UUID(expiring.json()["invitation"]["id"]),
                },
            )
        response = await client.post(
            "/api/v1/invitations/accept",
            json={"token": _token(expiring.json()["invite_url"])},
            headers=dave.headers,
        )
        assert response.status_code == 400


async def test_who_may_invite(world: World, app_engine: AsyncEngine) -> None:
    from tests.integration.world import add_member, switch

    async with world.client() as client:
        adult_role, child_role = world.a.roles["adult_member"], world.a.roles["child_member"]
        # An ordinary adult and a child can't invite anyone.
        assert (await _invite(client, world.bob, "a@example.com", adult_role)).status_code == 403
        assert (await _invite(client, world.dan, "b@example.com", child_role)).status_code == 403
        # A parent/guardian can invite children but not adults.
        parent = await _new_actor(client, world, "parent")
        parent.membership_id = await add_member(app_engine, world.alice, parent, "parent_guardian")
        await switch(client, parent, parent.membership_id)
        assert (await _invite(client, parent, "c@example.com", adult_role)).status_code == 403
        assert (await _invite(client, parent, "d@example.com", child_role)).status_code == 201
        # Nobody can invite an owner unless they are an owner.
        owner_role = world.a.roles["owner"]
        assert (await _invite(client, parent, "e@example.com", owner_role)).status_code == 403
        # Invitations list is for managers only.
        assert (
            await client.get("/api/v1/invitations", headers=world.bob.headers)
        ).status_code == 403


async def test_teen_invited_as_child_gets_a_guardian(world: World) -> None:
    async with world.client() as client:
        teen = await _new_actor(client, world, "teen")
        created = await _invite(client, world.alice, teen.email, world.a.roles["child_member"])
        accepted = await client.post(
            "/api/v1/invitations/accept",
            json={"token": _token(created.json()["invite_url"])},
            headers=teen.headers,
        )
        assert accepted.status_code == 200
        membership_id = accepted.json()["membership_id"]
        guardians = (await client.get("/api/v1/guardians", headers=world.alice.headers)).json()
        assert any(
            g["child_membership_id"] == membership_id
            and g["guardian_membership_id"] == str(world.alice.membership_id)
            for g in guardians
        )
        # Alice, as guardian, can see the teen's personal vault; bob can't.
        teen_vault = next(
            v
            for v in (await client.get("/api/v1/vaults", headers=teen.headers)).json()
            if v["is_mine"]
        )
        assert (
            await client.get(f"/api/v1/vaults/{teen_vault['id']}", headers=world.alice.headers)
        ).status_code == 200
        assert (
            await client.get(f"/api/v1/vaults/{teen_vault['id']}", headers=world.bob.headers)
        ).status_code == 404


# --- Child accounts -----------------------------------------------------------------


async def test_guardian_creates_child_who_signs_in_with_username_and_pin(world: World) -> None:
    async with world.client() as client:
        created = await client.post(
            "/api/v1/children",
            json={"display_name": "Sam", "pin": "4826"},
            headers=world.alice.headers,
        )
        assert created.status_code == 201, created.text
        child = created.json()
        assert child["username"].startswith("sam")

        signin = await client.post(
            "/api/v1/auth/login", json={"identifier": child["username"], "password": "4826"}
        )
        assert signin.status_code == 200
        token = signin.json()["access_token"]
        me = (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        ).json()
        assert me["user"]["email"] is None
        assert [m["role_key"] for m in me["memberships"]] == ["child_member"]

        guardians = (await client.get("/api/v1/guardians", headers=world.alice.headers)).json()
        assert any(g["child_membership_id"] == child["membership_id"] for g in guardians)


async def test_only_permitted_adults_create_children(world: World) -> None:
    async with world.client() as client:
        for actor in (world.bob, world.dan):
            response = await client.post(
                "/api/v1/children", json={"display_name": "Nope"}, headers=actor.headers
            )
            assert response.status_code == 403


async def test_child_username_must_be_unique_and_well_formed(world: World) -> None:
    async with world.client() as client:
        first = await client.post(
            "/api/v1/children",
            json={"display_name": "Ann", "username": "annie.s"},
            headers=world.alice.headers,
        )
        assert first.status_code == 201
        dup = await client.post(
            "/api/v1/children",
            json={"display_name": "Ann 2", "username": "annie.s"},
            headers=world.frank.headers,
        )
        assert dup.status_code == 409
        bad = await client.post(
            "/api/v1/children",
            json={"display_name": "Ann 3", "username": "ann@x.com"},
            headers=world.alice.headers,
        )
        assert bad.status_code == 400


# --- Pairing ------------------------------------------------------------------------


async def _pair(app_client: httpx.AsyncClient, code: str, **extra: str) -> httpx.Response:
    return await app_client.post(
        "/api/v1/auth/pair", json={"code": code, "device_name": "Kid's tablet", **extra}
    )


async def test_pairing_signs_the_device_into_the_child_account(world: World) -> None:
    async with world.client() as client:
        code = (
            await client.post(
                f"/api/v1/children/{world.eve.membership_id}/pairing-codes",
                headers=world.alice.headers,
            )
        ).json()
        assert len(code["code"]) == 6
        assert code["pair_url"].endswith(f"/pair?code={code['code']}")

        async with world.client() as device:
            paired = await _pair(device, code["code"], pin="9137")
            assert paired.status_code == 200
            headers = {"Authorization": f"Bearer {paired.json()['access_token']}"}
            me = (await device.get("/api/v1/auth/me", headers=headers)).json()
            assert me["user"]["id"] == str(world.eve.user_id)
            assert me["active_tenant_id"] == str(world.a.tenant_id)
            # Lands straight in the family without choosing a tenant.
            assert (await device.get("/api/v1/vaults", headers=headers)).status_code == 200
            # Single use.
            assert (await _pair(device, code["code"])).status_code == 400


async def test_pin_chosen_while_pairing_works_for_username_sign_in(world: World) -> None:
    async with world.client() as client:
        child = (
            await client.post(
                "/api/v1/children", json={"display_name": "Kit"}, headers=world.alice.headers
            )
        ).json()
        code = (
            await client.post(
                f"/api/v1/children/{child['membership_id']}/pairing-codes",
                headers=world.alice.headers,
            )
        ).json()["code"]
        async with world.client() as device:
            assert (await _pair(device, code, pin="8642")).status_code == 200
        signin = await client.post(
            "/api/v1/auth/login", json={"identifier": child["username"], "password": "8642"}
        )
        assert signin.status_code == 200


async def test_new_pairing_code_replaces_the_old_one(world: World) -> None:
    async with world.client() as client:
        path = f"/api/v1/children/{world.dan.membership_id}/pairing-codes"
        first = (await client.post(path, headers=world.alice.headers)).json()["code"]
        second = (await client.post(path, headers=world.alice.headers)).json()["code"]
        async with world.client() as device:
            if first != second:
                assert (await _pair(device, first)).status_code == 400
            assert (await _pair(device, second)).status_code == 200


async def test_only_a_childs_guardian_can_issue_codes_or_manage_devices(world: World) -> None:
    async with world.client() as client:
        child = world.dan.membership_id
        for actor in (world.bob, world.eve, world.dan):
            assert (
                await client.post(f"/api/v1/children/{child}/pairing-codes", headers=actor.headers)
            ).status_code == 403
            assert (
                await client.get(f"/api/v1/children/{child}/devices", headers=actor.headers)
            ).status_code == 403
            assert (
                await client.put(
                    f"/api/v1/children/{child}/pin", json={"pin": "1111"}, headers=actor.headers
                )
            ).status_code == 403
        # Codes can't be issued for adults at all.
        adult = await client.post(
            f"/api/v1/children/{world.bob.membership_id}/pairing-codes", headers=world.alice.headers
        )
        assert adult.status_code == 404


async def test_guardian_sees_and_revokes_child_devices(world: World) -> None:
    async with world.client() as client:
        path = f"/api/v1/children/{world.dan.membership_id}/devices"
        devices = (await client.get(path, headers=world.alice.headers)).json()
        tablet = next(d for d in devices if d["device_name"] == "Dan's tablet")
        assert tablet["session_id"] == str(world.dan_device_session_id)
        revoked = await client.delete(f"{path}/{tablet['session_id']}", headers=world.alice.headers)
        assert revoked.status_code == 204
        remaining = (await client.get(path, headers=world.alice.headers)).json()
        assert all(d["session_id"] != tablet["session_id"] for d in remaining)


async def test_guardian_resets_child_pin(world: World) -> None:
    async with world.client() as client:
        created = (
            await client.post(
                "/api/v1/children",
                json={"display_name": "Max", "pin": "1357"},
                headers=world.alice.headers,
            )
        ).json()
        reset = await client.put(
            f"/api/v1/children/{created['membership_id']}/pin",
            json={"pin": "246810"},
            headers=world.alice.headers,
        )
        assert reset.status_code == 204
        old = await client.post(
            "/api/v1/auth/login", json={"identifier": created["username"], "password": "1357"}
        )
        new = await client.post(
            "/api/v1/auth/login", json={"identifier": created["username"], "password": "246810"}
        )
        assert old.status_code == 401
        assert new.status_code == 200


async def test_bad_pairing_codes_are_throttled(world: World) -> None:
    async with world.client() as device:
        for _ in range(10):
            assert (await _pair(device, "000000")).status_code == 400
        assert (await _pair(device, "000001")).status_code == 429


async def test_removed_child_cannot_pair(world: World) -> None:
    async with world.client() as client:
        code = (
            await client.post(
                f"/api/v1/children/{world.eve.membership_id}/pairing-codes",
                headers=world.alice.headers,
            )
        ).json()["code"]
        removed = await client.delete(
            f"/api/v1/tenants/current/members/{world.eve.membership_id}",
            headers=world.alice.headers,
        )
        assert removed.status_code == 204
        async with world.client() as device:
            assert (await _pair(device, code)).status_code == 400
