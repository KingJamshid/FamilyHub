"""Tenant provisioning, switching, membership management and privilege escalation."""

import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.world import (
    Actor,
    World,
    add_member,
    create_tenant,
    login,
    register,
    switch,
)


async def _members(client: httpx.AsyncClient, actor: Actor) -> list[dict[str, object]]:
    response = await client.get("/api/v1/tenants/current/members", headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _change_role(
    client: httpx.AsyncClient, actor: Actor, membership_id: uuid.UUID | None, role_id: uuid.UUID
) -> httpx.Response:
    return await client.patch(
        f"/api/v1/tenants/current/members/{membership_id}",
        json={"role_id": str(role_id)},
        headers=actor.headers,
    )


async def test_provisioning_creates_owner_roles_and_vaults(world: World) -> None:
    async with world.client() as client:
        tenant = await client.get("/api/v1/tenants/current", headers=world.alice.headers)
        assert tenant.status_code == 200
        assert tenant.json()["tenant_type"] == "family"
        members = await _members(client, world.alice)
        me = next(m for m in members if m["is_me"])
        assert me["role_key"] == "owner" and me["is_owner"] is True
        vaults = (await client.get("/api/v1/vaults", headers=world.alice.headers)).json()
        assert {v["vault_type"] for v in vaults} >= {"tenant", "personal"}
    assert set(world.a.roles) == {
        "owner",
        "parent_guardian",
        "adult_member",
        "child_member",
        "guest",
    }
    assert set(world.c.roles) == {
        "business_owner",
        "business_admin",
        "manager",
        "employee",
        "external_guest",
    }


async def test_new_user_has_no_tenant_until_selected(world: World) -> None:
    async with world.client() as client:
        email, user_id = await register(client, "lonely")
        actor = await login(client, world.app.state.settings, "lonely", email, user_id)
        response = await client.get("/api/v1/vaults", headers=actor.headers)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "TENANT_NOT_SELECTED"


async def test_cannot_switch_into_a_tenant_you_do_not_belong_to(world: World) -> None:
    async with world.client() as client:
        for membership_id in (world.alice.membership_id, uuid.uuid4()):
            response = await client.post(
                "/api/v1/auth/switch-tenant",
                json={"membership_id": str(membership_id)},
                headers=world.frank.headers,
            )
            assert response.status_code == 404
        # Frank is still in his own tenant.
        tenant = await client.get("/api/v1/tenants/current", headers=world.frank.headers)
        assert tenant.json()["id"] == str(world.b.tenant_id)


async def test_tenant_id_in_request_body_is_rejected(world: World) -> None:
    async with world.client() as client:
        response = await client.patch(
            "/api/v1/tenants/current",
            json={"name": "Renamed", "tenant_id": str(world.b.tenant_id)},
            headers=world.alice.headers,
        )
        assert response.status_code == 422


async def test_member_emails_visible_only_to_managers(world: World) -> None:
    async with world.client() as client:
        as_owner = await _members(client, world.alice)
        as_adult = await _members(client, world.bob)
    assert all(m["email"] for m in as_owner)
    others = [m for m in as_adult if not m["is_me"]]
    assert others and all(m["email"] is None for m in others)


async def test_nobody_can_change_their_own_role(world: World) -> None:
    async with world.client() as client:
        for actor, role in (
            (world.alice, "adult_member"),
            (world.dan, "owner"),
            (world.bob, "owner"),
        ):
            response = await _change_role(client, actor, actor.membership_id, world.a.roles[role])
            assert response.status_code == 403


async def test_children_and_adults_cannot_manage_roles(world: World) -> None:
    async with world.client() as client:
        for actor, target in (
            (world.dan, world.eve),
            (world.bob, world.dan),
            (world.eve, world.alice),
        ):
            response = await _change_role(
                client, actor, target.membership_id, world.a.roles["adult_member"]
            )
            assert response.status_code == 403
        roles = (await client.get("/api/v1/roles", headers=world.dan.headers)).json()
        child_role = next(r for r in roles if r["key"] == "child_member")
        response = await client.put(
            f"/api/v1/roles/{child_role['id']}/permissions",
            json={"permissions": [*child_role["permissions"], "users.manage"]},
            headers=world.dan.headers,
        )
        assert response.status_code == 403
        members = await _members(client, world.alice)
    assert (
        next(m for m in members if m["membership_id"] == str(world.dan.membership_id))["role_key"]
        == "child_member"
    )


async def test_children_cannot_manage_guardians(world: World) -> None:
    async with world.client() as client:
        remove = await client.delete(
            f"/api/v1/guardians/{world.guardian_links[0]}", headers=world.dan.headers
        )
        add = await client.post(
            "/api/v1/guardians",
            json={
                "guardian_membership_id": str(world.dan.membership_id),
                "child_membership_id": str(world.eve.membership_id),
            },
            headers=world.dan.headers,
        )
        assert remove.status_code == 403 and add.status_code == 403
        visible = (await client.get("/api/v1/guardians", headers=world.dan.headers)).json()
    # A child sees only the relationships they are part of.
    assert [g["child_membership_id"] for g in visible] == [str(world.dan.membership_id)]


async def test_guardian_rules_are_validated(world: World) -> None:
    async with world.client() as client:
        child_as_guardian = await client.post(
            "/api/v1/guardians",
            json={
                "guardian_membership_id": str(world.dan.membership_id),
                "child_membership_id": str(world.eve.membership_id),
            },
            headers=world.alice.headers,
        )
        adult_as_child = await client.post(
            "/api/v1/guardians",
            json={
                "guardian_membership_id": str(world.alice.membership_id),
                "child_membership_id": str(world.bob.membership_id),
            },
            headers=world.alice.headers,
        )
    assert child_as_guardian.status_code == adult_as_child.status_code == 400


async def test_owner_can_change_roles_and_last_owner_is_protected(world: World) -> None:
    async with world.client() as client:
        promote = await _change_role(
            client, world.alice, world.bob.membership_id, world.a.roles["parent_guardian"]
        )
        assert promote.status_code == 204
        demote_self = await _change_role(
            client, world.alice, world.alice.membership_id, world.a.roles["adult_member"]
        )
        assert demote_self.status_code == 403
        remove_self = await client.delete(
            f"/api/v1/tenants/current/members/{world.alice.membership_id}",
            headers=world.alice.headers,
        )
        assert remove_self.status_code == 403


async def test_admin_cannot_grant_owner_or_permissions_they_lack(
    world: World, app_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        email, user_id = await register(client, "admin")
        admin = await login(client, world.app.state.settings, "admin", email, user_id)
        admin.membership_id = await add_member(app_engine, world.bob_c, admin, "business_admin")
        admin.tenant_id = world.c.tenant_id
        await switch(client, admin, admin.membership_id)
        email, user_id = await register(client, "staff")
        staff = await login(client, world.app.state.settings, "staff", email, user_id)
        staff.membership_id = await add_member(app_engine, world.bob_c, staff, "employee")

        # Cannot make anyone an owner.
        to_owner = await _change_role(
            client, admin, staff.membership_id, world.c.roles["business_owner"]
        )
        assert to_owner.status_code == 403
        # Cannot demote the owner.
        owner_down = await _change_role(
            client, admin, world.bob_c.membership_id, world.c.roles["employee"]
        )
        assert owner_down.status_code == 403
        # Cannot create a role carrying permissions the admin doesn't hold (email.send).
        create = await client.post(
            "/api/v1/roles",
            json={"key": "sneaky", "display_name": "Sneaky", "permissions": ["email.send"]},
            headers=admin.headers,
        )
        assert create.status_code == 403
        # Can create a role within their own authority.
        ok = await client.post(
            "/api/v1/roles",
            json={"key": "auditor", "display_name": "Auditor", "permissions": ["admin.audit"]},
            headers=admin.headers,
        )
        assert ok.status_code == 201, ok.text


async def test_owners_can_manage_owners_but_never_themselves(
    world: World, app_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        email, user_id = await register(client, "coowner")
        co = await login(client, world.app.state.settings, "coowner", email, user_id)
        co.membership_id = await add_member(app_engine, world.alice, co, "owner")
        co.tenant_id = world.a.tenant_id
        await switch(client, co, co.membership_id)
        # With two owners, one may demote the other...
        demote = await _change_role(
            client, co, world.alice.membership_id, world.a.roles["adult_member"]
        )
        assert demote.status_code == 204
        # ...but the remaining sole owner can neither demote nor remove themselves,
        # so the tenant always keeps an owner.
        self_demote = await _change_role(
            client, co, co.membership_id, world.a.roles["adult_member"]
        )
        self_remove = await client.delete(
            f"/api/v1/tenants/current/members/{co.membership_id}", headers=co.headers
        )
        assert self_demote.status_code == self_remove.status_code == 403
        # And the demoted former owner no longer has authority over anyone.
        response = await _change_role(
            client, world.alice, co.membership_id, world.a.roles["adult_member"]
        )
        assert response.status_code == 403


async def test_removed_member_loses_access_on_next_request(world: World) -> None:
    async with world.client() as client:
        assert (await client.get("/api/v1/vaults", headers=world.bob.headers)).status_code == 200
        removed = await client.delete(
            f"/api/v1/tenants/current/members/{world.bob.membership_id}",
            headers=world.alice.headers,
        )
        assert removed.status_code == 204
        after = await client.get("/api/v1/vaults", headers=world.bob.headers)
        assert after.status_code == 403
        assert after.json()["error"]["code"] == "TENANT_NOT_SELECTED"
        # bob's other tenant is unaffected.
        assert (await client.get("/api/v1/vaults", headers=world.bob_c.headers)).status_code == 200


async def test_permission_denials_are_audited(world: World) -> None:
    async with world.client() as client:
        denied = await _change_role(
            client, world.bob, world.dan.membership_id, world.a.roles["owner"]
        )
        assert denied.status_code == 403
        events = (await client.get("/api/v1/audit", headers=world.alice.headers)).json()
        assert any(
            e["event_type"] == "permission.denied" and e["user_id"] == str(world.bob.user_id)
            for e in events
        )
        # Non-admins cannot read the audit log.
        assert (await client.get("/api/v1/audit", headers=world.bob.headers)).status_code == 403


async def test_user_in_two_tenants_switches_cleanly(world: World) -> None:
    """A single session moves between tenants; data follows the active tenant only."""
    async with world.client() as client:
        bob = world.bob
        memberships = (await client.get("/api/v1/tenants", headers=bob.headers)).json()
        assert {m["tenant_id"] for m in memberships} == {
            str(world.a.tenant_id),
            str(world.c.tenant_id),
        }
        c_membership = next(m for m in memberships if m["tenant_id"] == str(world.c.tenant_id))

        await switch(client, bob, uuid.UUID(c_membership["membership_id"]))
        vaults_c = {
            v["id"] for v in (await client.get("/api/v1/vaults", headers=bob.headers)).json()
        }
        assert str(world.c.tenant_vault_id) in vaults_c
        assert str(world.a.tenant_vault_id) not in vaults_c

        assert bob.membership_id is not None
        await switch(client, bob, bob.membership_id)
        vaults_a = {
            v["id"] for v in (await client.get("/api/v1/vaults", headers=bob.headers)).json()
        }
        assert str(world.a.tenant_vault_id) in vaults_a
        assert str(world.c.tenant_vault_id) not in vaults_a


async def test_create_second_tenant_switches_to_it(world: World) -> None:
    async with world.client() as client:
        await create_tenant(client, world.frank, "Frank Solo", "individual")
        tenant = (await client.get("/api/v1/tenants/current", headers=world.frank.headers)).json()
        assert tenant["name"] == "Frank Solo"
        assert len((await client.get("/api/v1/tenants", headers=world.frank.headers)).json()) == 2


async def test_the_family_time_zone_reaches_everyone(world: World) -> None:
    async with world.client() as client:
        child = await client.put(
            "/api/v1/tenants/current/timezone",
            json={"timezone": "Europe/London"},
            headers=world.dan.headers,
        )
        assert child.status_code == 403
        unknown = await client.put(
            "/api/v1/tenants/current/timezone",
            json={"timezone": "Mars/Olympus"},
            headers=world.alice.headers,
        )
        assert unknown.status_code in (400, 422)
        done = await client.put(
            "/api/v1/tenants/current/timezone",
            json={"timezone": "Europe/London", "everyone": True},
            headers=world.alice.headers,
        )
        assert done.status_code == 200, done.text
        assert done.json()["timezone"] == "Europe/London"
        zones = {
            actor.name: (await client.get("/api/v1/auth/me", headers=actor.headers)).json()["user"][
                "timezone"
            ]
            for actor in (world.alice, world.bob, world.dan)
        }
        # Another family is untouched.
        frank = (await client.get("/api/v1/auth/me", headers=world.frank.headers)).json()
        # Anyone can set their own.
        mine = await client.put(
            "/api/v1/auth/me/timezone", json={"timezone": "Europe/Paris"}, headers=world.bob.headers
        )
    assert zones == {"alice": "Europe/London", "bob": "Europe/London", "dan": "Europe/London"}
    assert frank["user"]["timezone"] == "UTC"
    assert mine.json()["timezone"] == "Europe/Paris"


async def test_signing_up_keeps_the_browsers_time_zone(world: World) -> None:
    async with world.client() as client:
        created = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "zoned@example.com",
                "password": "correct horse battery",
                "display_name": "Zoe",
                "timezone": "Europe/London",
            },
        )
    assert created.status_code == 201, created.text
    assert created.json()["timezone"] == "Europe/London"
