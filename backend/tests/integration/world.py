"""A realistic multi-tenant world built through the real API (plus service calls for
member creation, whose invitation flow arrives in Phase 2).

    Family A  "Smith Family"   alice (owner, guardian of dan and eve)
                               bob   (adult_member)
                               dan   (child_member)
                               eve   (child_member)
    Family B  "Jones Family"   frank (owner)
    Business C "Acme Ltd"      bob   (business_owner)   <- bob belongs to A and C

Every member's personal vault, and each tenant-wide vault, holds one uploaded file whose
content names its owner, so tests can prove exactly which bytes are reachable.
"""

import uuid
from dataclasses import dataclass, field

import httpx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.auth.tokens import decode_access_token
from app.config.settings import Settings
from app.database.entities import Role
from app.database.session import transaction
from app.tenancy import service as tenancy_service
from app.tenancy.context import UserContext, resolve_tenant_context

PASSWORD = "correct horse battery staple"


@dataclass
class Actor:
    name: str
    email: str
    user_id: uuid.UUID
    session_id: uuid.UUID
    token: str
    tenant_id: uuid.UUID | None = None
    membership_id: uuid.UUID | None = None

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class TenantInfo:
    tenant_id: uuid.UUID
    name: str
    tenant_vault_id: uuid.UUID
    tenant_object_id: uuid.UUID
    roles: dict[str, uuid.UUID] = field(default_factory=dict[str, uuid.UUID])


@dataclass
class World:
    app: FastAPI
    a: TenantInfo
    b: TenantInfo
    c: TenantInfo
    alice: Actor
    bob: Actor  # active tenant: Family A
    bob_c: Actor  # same user, second session, active tenant: Business C
    dan: Actor
    eve: Actor
    frank: Actor
    personal_vaults: dict[str, uuid.UUID] = field(default_factory=dict[str, uuid.UUID])
    personal_objects: dict[str, uuid.UUID] = field(default_factory=dict[str, uuid.UUID])
    guardian_links: list[uuid.UUID] = field(default_factory=list[uuid.UUID])
    pending_invitation_id: uuid.UUID | None = None
    dan_device_session_id: uuid.UUID | None = None

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        )

    def a_ids(self) -> set[str]:
        """Every identifier belonging to Family A (for leak detection)."""
        ids = {
            self.a.tenant_id,
            self.a.tenant_vault_id,
            self.a.tenant_object_id,
            *self.a.roles.values(),
            *self.guardian_links,
            self.pending_invitation_id,
            self.dan_device_session_id,
        }
        for actor in (self.alice, self.dan, self.eve):
            ids |= {actor.user_id, actor.membership_id}
        ids.add(self.bob.membership_id)
        for name in ("alice", "bob", "dan", "eve"):
            ids |= {self.personal_vaults[name], self.personal_objects[name]}
        return {str(i) for i in ids if i is not None}


async def register(client: httpx.AsyncClient, name: str) -> tuple[str, uuid.UUID]:
    email = f"{name}.{uuid.uuid4().hex[:8]}@example.com"
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": PASSWORD, "display_name": name.title()},
    )
    assert response.status_code == 201, response.text
    return email, uuid.UUID(response.json()["id"])


async def login(
    client: httpx.AsyncClient, settings: Settings, name: str, email: str, user_id: uuid.UUID
) -> Actor:
    response = await client.post(
        "/api/v1/auth/login", json={"identifier": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    token = response.json()["access_token"]
    claims = decode_access_token(settings, token)
    return Actor(name, email, user_id, claims.session_id, token)


async def create_tenant(
    client: httpx.AsyncClient, actor: Actor, name: str, tenant_type: str
) -> uuid.UUID:
    response = await client.post(
        "/api/v1/tenants",
        json={"name": name, "tenant_type": tenant_type},
        headers=actor.headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    actor.tenant_id = uuid.UUID(body["tenant"]["id"])
    actor.membership_id = uuid.UUID(body["membership_id"])
    return actor.tenant_id


async def switch(client: httpx.AsyncClient, actor: Actor, membership_id: uuid.UUID) -> None:
    response = await client.post(
        "/api/v1/auth/switch-tenant",
        json={"membership_id": str(membership_id)},
        headers=actor.headers,
    )
    assert response.status_code == 204, response.text


async def add_member(engine: AsyncEngine, owner: Actor, member: Actor, role_key: str) -> uuid.UUID:
    """Add `member` to the owner's active tenant (stand-in for Phase 2 invitations)."""
    assert owner.tenant_id is not None
    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(owner.user_id, owner.session_id), owner.tenant_id
        )
        assert ctx is not None
        role_id = (
            await session.execute(
                select(Role.id).where(Role.tenant_id == owner.tenant_id, Role.key == role_key)
            )
        ).scalar_one()
        membership = await tenancy_service.add_member(
            session, ctx, user_id=member.user_id, role_id=role_id
        )
        return membership.id


async def upload(
    client: httpx.AsyncClient, actor: Actor, vault_id: uuid.UUID, content: str
) -> uuid.UUID:
    response = await client.post(
        f"/api/v1/vaults/{vault_id}/objects",
        files={"file": (f"{content}.txt", content.encode(), "text/plain")},
        headers=actor.headers,
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


async def vaults_of(client: httpx.AsyncClient, actor: Actor) -> list[dict[str, object]]:
    response = await client.get("/api/v1/vaults", headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _vault_id(
    vaults: list[dict[str, object]], *, vault_type: str, mine: bool | None = None
) -> uuid.UUID:
    for v in vaults:
        if v["vault_type"] == vault_type and (mine is None or v["is_mine"] == mine):
            return uuid.UUID(str(v["id"]))
    raise AssertionError(f"no {vault_type} vault (mine={mine}) in {vaults}")


async def _role_id(client: httpx.AsyncClient, actor: Actor, key: str) -> uuid.UUID:
    return (await _roles(client, actor))[key]


async def _roles(client: httpx.AsyncClient, actor: Actor) -> dict[str, uuid.UUID]:
    response = await client.get("/api/v1/roles", headers=actor.headers)
    assert response.status_code == 200, response.text
    return {r["key"]: uuid.UUID(r["id"]) for r in response.json()}


async def build_world(app: FastAPI, engine: AsyncEngine) -> World:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        accounts = {
            name: await register(client, name) for name in ("alice", "bob", "dan", "eve", "frank")
        }
        settings: Settings = app.state.settings
        actors = {name: await login(client, settings, name, *accounts[name]) for name in accounts}
        alice, bob, dan, eve, frank = (actors[n] for n in ("alice", "bob", "dan", "eve", "frank"))
        bob_c = await login(client, settings, "bob_c", *accounts["bob"])

        # Family A
        await create_tenant(client, alice, "Smith Family", "family")
        for member, role in ((bob, "adult_member"), (dan, "child_member"), (eve, "child_member")):
            member.membership_id = await add_member(engine, alice, member, role)
            member.tenant_id = alice.tenant_id
            await switch(client, member, member.membership_id)
        links: list[uuid.UUID] = []
        for child in (dan, eve):
            response = await client.post(
                "/api/v1/guardians",
                json={
                    "guardian_membership_id": str(alice.membership_id),
                    "child_membership_id": str(child.membership_id),
                },
                headers=alice.headers,
            )
            assert response.status_code == 201, response.text
            links.append(uuid.UUID(response.json()["id"]))

        # A pending adult invitation, and a device paired to dan's account.
        invite = await client.post(
            "/api/v1/invitations",
            json={
                "email": "pending@example.com",
                "role_id": str(await _role_id(client, alice, "adult_member")),
            },
            headers=alice.headers,
        )
        assert invite.status_code == 201, invite.text
        pending_invitation_id = uuid.UUID(invite.json()["invitation"]["id"])
        code = await client.post(
            f"/api/v1/children/{dan.membership_id}/pairing-codes", headers=alice.headers
        )
        assert code.status_code == 201, code.text
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as device:
            paired = await device.post(
                "/api/v1/auth/pair",
                json={"code": code.json()["code"], "device_name": "Dan's tablet"},
            )
        assert paired.status_code == 200, paired.text
        dan_device_session_id = decode_access_token(
            settings, paired.json()["access_token"]
        ).session_id

        # Family B and Business C
        await create_tenant(client, frank, "Jones Family", "family")
        await create_tenant(client, bob_c, "Acme Ltd", "business")

        personal_vaults: dict[str, uuid.UUID] = {}
        personal_objects: dict[str, uuid.UUID] = {}
        for actor in (alice, bob, dan, eve, frank, bob_c):
            vault_id = _vault_id(await vaults_of(client, actor), vault_type="personal", mine=True)
            personal_vaults[actor.name] = vault_id
            personal_objects[actor.name] = await upload(
                client, actor, vault_id, f"{actor.name}-private"
            )

        infos: dict[str, TenantInfo] = {}
        for key, owner, name in (
            ("a", alice, "Smith Family"),
            ("b", frank, "Jones Family"),
            ("c", bob_c, "Acme Ltd"),
        ):
            assert owner.tenant_id is not None
            tenant_vault = _vault_id(await vaults_of(client, owner), vault_type="tenant")
            infos[key] = TenantInfo(
                tenant_id=owner.tenant_id,
                name=name,
                tenant_vault_id=tenant_vault,
                tenant_object_id=await upload(client, owner, tenant_vault, f"{key}-shared"),
                roles=await _roles(client, owner),
            )

    return World(
        app=app,
        a=infos["a"],
        b=infos["b"],
        c=infos["c"],
        alice=alice,
        bob=bob,
        bob_c=bob_c,
        dan=dan,
        eve=eve,
        frank=frank,
        personal_vaults=personal_vaults,
        personal_objects=personal_objects,
        guardian_links=links,
        pending_invitation_id=pending_invitation_id,
        dan_device_session_id=dan_device_session_id,
    )
