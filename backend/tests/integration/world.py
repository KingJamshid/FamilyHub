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
from typing import Any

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
    # Tasks: list ids by label, task ids by title, and one pending approval.
    lists: dict[str, uuid.UUID] = field(default_factory=dict[str, uuid.UUID])
    tasks: dict[str, uuid.UUID] = field(default_factory=dict[str, uuid.UUID])
    approval_id: uuid.UUID | None = None
    # Knowledge: memories by label, one family fact, alice's conversation.
    memories: dict[str, uuid.UUID] = field(default_factory=dict[str, uuid.UUID])
    fact_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    confirmation_id: uuid.UUID | None = None
    connection_id: uuid.UUID | None = None
    channel_identity_id: uuid.UUID | None = None
    push_subscription_id: uuid.UUID | None = None
    reminder_id: uuid.UUID | None = None
    mcp_server_id: uuid.UUID | None = None
    mcp_tool_id: uuid.UUID | None = None
    access_token_id: uuid.UUID | None = None
    inbox_item_id: uuid.UUID | None = None
    card_id: uuid.UUID | None = None
    # Family A's kitchen screen, signed in (its key opens only /screen/... routes).
    screen_id: uuid.UUID | None = None
    screen_key: str | None = None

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
            self.approval_id,
            self.fact_id,
            self.conversation_id,
            self.confirmation_id,
            self.connection_id,
            self.channel_identity_id,
            self.push_subscription_id,
            self.reminder_id,
            self.mcp_server_id,
            self.mcp_tool_id,
            self.access_token_id,
            self.inbox_item_id,
            self.card_id,
            self.screen_id,
            *self.memories.values(),
            *self.lists.values(),
            *self.tasks.values(),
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


async def _post(client: httpx.AsyncClient, actor: Actor, path: str, body: object) -> dict[str, Any]:
    response = await client.post(path, json=body, headers=actor.headers)
    assert response.status_code in (200, 201, 204), response.text
    return response.json() if response.content else {}


async def _lists_by_owner(client: httpx.AsyncClient, actor: Actor) -> dict[str, uuid.UUID]:
    """Visible lists keyed by owner membership id ("family" for the shared list)."""
    response = await client.get("/api/v1/task-lists", headers=actor.headers)
    keyed: dict[str, uuid.UUID] = {}
    for lst in response.json():
        key = "family" if lst["visibility"] == "family_shared" else str(lst["owner_membership_id"])
        keyed[key] = uuid.UUID(lst["id"])
    return keyed


async def _build_tasks(
    client: httpx.AsyncClient, alice: Actor, bob: Actor, dan: Actor, eve: Actor
) -> tuple[dict[str, uuid.UUID], dict[str, uuid.UUID]]:
    """Family A tasks.

    Family jobs (family_shared): "Take the bins out" (assigned to bob)
    alice's private list:        "Buy bob a present"
    bob's private list:          "Bob private errand"
    dan's list:                  "Tidy bedroom" (alice-assigned, needs review),
                                 "Dan secret plan" (dan's own)
    eve's list:                  "Eve homework" (alice-assigned)
    """
    for actor in (alice, bob):
        await _post(client, actor, "/api/v1/task-lists/defaults", {})
    tasks: dict[str, uuid.UUID] = {}
    # Assigning to a child without a list puts the task in the child's own list.
    for child, title in ((dan, "Tidy bedroom"), (eve, "Eve homework")):
        created = await _post(
            client,
            alice,
            "/api/v1/tasks",
            {"title": title, "assignee_membership_id": str(child.membership_id)},
        )
        tasks[title] = uuid.UUID(created["id"])
    for actor in (dan, eve):
        await _post(client, actor, "/api/v1/task-lists/defaults", {})

    alice_lists = await _lists_by_owner(client, alice)
    bob_lists = await _lists_by_owner(client, bob)
    lists = {
        "family": alice_lists["family"],
        "alice": alice_lists[str(alice.membership_id)],
        "bob": bob_lists[str(bob.membership_id)],
        "dan": alice_lists[str(dan.membership_id)],
        "eve": alice_lists[str(eve.membership_id)],
    }
    for actor, list_key, title, extra in (
        (alice, "family", "Take the bins out", {"assignee_membership_id": str(bob.membership_id)}),
        (alice, "alice", "Buy bob a present", {}),
        (bob, "bob", "Bob private errand", {}),
        (dan, "dan", "Dan secret plan", {}),
    ):
        created = await _post(
            client,
            actor,
            "/api/v1/tasks",
            {"list_id": str(lists[list_key]), "title": title, **extra},
        )
        tasks[title] = uuid.UUID(created["id"])
    return lists, tasks


async def _request_approval(engine: AsyncEngine, child: Actor) -> uuid.UUID:
    from app.approvals import service as approvals

    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(child.user_id, child.session_id), child.tenant_id
        )
        assert ctx is not None
        approval = await approvals.request_approval(
            session,
            ctx,
            action_type="email.send",
            payload={"to": "teacher@example.com", "subject": "Homework"},
            summary="Send an email to teacher@example.com",
        )
        return approval.id


async def _build_knowledge(
    client: httpx.AsyncClient, alice: Actor, dan: Actor
) -> tuple[dict[str, uuid.UUID], uuid.UUID, uuid.UUID]:
    """Family A knowledge (BUILD_SPEC §52 demo):

    alice private memory: "I am working on Project X"
    family memory:        "Our holiday is 18-25 July"
    dan's memory:         "Dan likes dinosaurs"  (visible to dan and his guardian alice)
    family fact:          Nissan Leaf - insurance renewal: 14 March
    alice's conversation: one exchange
    """
    memories: dict[str, uuid.UUID] = {}
    for actor, label, content, scope in (
        (alice, "alice-private", "I am working on Project X", "personal"),
        (alice, "family", "Our holiday is 18-25 July", "family"),
        (dan, "dan", "Dan likes dinosaurs", "personal"),
    ):
        created = await _post(
            client, actor, "/api/v1/memories", {"content": content, "scope": scope}
        )
        memories[label] = uuid.UUID(created["id"])
    fact = await _post(
        client,
        alice,
        "/api/v1/facts",
        {"subject": "Nissan Leaf", "attribute": "insurance renewal", "value": "14 March"},
    )
    chat = await _post(client, alice, "/api/v1/chat", {"content": "Hello Jarvis"})
    return memories, uuid.UUID(fact["id"]), uuid.UUID(chat["conversation_id"])


async def _pending_confirmation(
    engine: AsyncEngine, alice: Actor, conversation_id: uuid.UUID
) -> uuid.UUID:
    """A high-risk action waiting for alice's confirmation (for isolation tests)."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert

    from app.database.entities import ToolConfirmation
    from app.tenancy.transactions import tenant_transaction

    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(alice.user_id, alice.session_id), alice.tenant_id
        )
    assert ctx is not None
    confirmation_id = uuid.uuid4()
    async with tenant_transaction(engine, ctx) as session:
        await session.execute(
            insert(ToolConfirmation).values(
                id=confirmation_id,
                tenant_id=ctx.tenant_id,
                membership_id=ctx.membership_id,
                conversation_id=conversation_id,
                tool_name="email.send",
                arguments={"to": "gran@example.com"},
                arguments_hash="0" * 64,
                summary="Email Gran",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    return confirmation_id


ALICE_WHATSAPP = "+447700900111"


async def _alice_channels(engine: AsyncEngine, alice: Actor) -> tuple[uuid.UUID, uuid.UUID]:
    """Alice's linked WhatsApp number and a browser with notifications on."""
    from datetime import UTC, datetime, timedelta

    from app.database.entities import AuthSession, ChannelIdentity, PushSubscription
    from app.database.session import set_rls_context

    async with transaction(engine) as session:
        await set_rls_context(session, user_id=alice.user_id)
        channel_session = AuthSession(
            user_id=alice.user_id,
            active_tenant_id=alice.tenant_id,
            device_name="WhatsApp +44 •••• 0111",
            expires_at=datetime.now(UTC) + timedelta(days=180),
        )
        session.add(channel_session)
        await session.flush()
        identity = ChannelIdentity(
            user_id=alice.user_id,
            channel="whatsapp",
            address=ALICE_WHATSAPP,
            status="active",
            session_id=channel_session.id,
            verified_at=datetime.now(UTC),
        )
        subscription = PushSubscription(
            user_id=alice.user_id,
            endpoint="https://push.example.com/alice-laptop",
            p256dh="B" * 87,
            auth="A" * 22,
            device_label="Alice's laptop",
        )
        session.add_all([identity, subscription])
        await session.flush()
        return identity.id, subscription.id


async def _family_mcp(engine: AsyncEngine, alice: Actor) -> tuple[uuid.UUID, uuid.UUID]:
    """A remote MCP server Family A added, with one tool (never contacted in tests)."""
    from app.database.entities import McpServer, McpTool
    from app.tenancy.transactions import tenant_transaction

    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(alice.user_id, alice.session_id), alice.tenant_id
        )
    assert ctx is not None
    async with tenant_transaction(engine, ctx) as session:
        server = McpServer(
            tenant_id=ctx.tenant_id,
            slug="recipes",
            display_name="Smith recipes",
            kind="remote",
            url="https://mcp.example.com/recipes",
            created_by_membership_id=ctx.membership_id,
        )
        session.add(server)
        await session.flush()
        tool = McpTool(
            tenant_id=ctx.tenant_id,
            server_id=server.id,
            name="find_recipe",
            description="Find a family recipe",
            input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
        )
        session.add(tool)
        await session.flush()
        return server.id, tool.id


async def _inbox_item(engine: AsyncEngine, alice: Actor) -> uuid.UUID:
    """A suggestion in Family A's inbox (from an email that was never really read)."""
    from app.database.entities import InboxItem
    from app.tenancy.transactions import tenant_transaction

    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(alice.user_id, alice.session_id), alice.tenant_id
        )
    assert ctx is not None
    async with tenant_transaction(engine, ctx) as session:
        item = InboxItem(
            tenant_id=ctx.tenant_id,
            source="email",
            message_ref="world-email-1",
            kind="payment",
            title="Pay for the Smith school photos",
            dedupe_key="world-photos",
        )
        session.add(item)
        await session.flush()
        return item.id


async def _document_card(engine: AsyncEngine, alice: Actor, object_id: uuid.UUID) -> uuid.UUID:
    """A summary card for Family A's uploaded document (app/files/cards.py)."""
    from app.database.entities import DocumentCard
    from app.tenancy.transactions import tenant_transaction

    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(alice.user_id, alice.session_id), alice.tenant_id
        )
    assert ctx is not None
    async with tenant_transaction(engine, ctx) as session:
        card = DocumentCard(
            tenant_id=ctx.tenant_id,
            stored_object_id=object_id,
            filename="world-letter.txt",
            title="Smith home insurance",
            reference="WORLD-REF-1",
            source_sha256="0" * 64,
        )
        session.add(card)
        await session.flush()
        return card.id


async def remove_family_calendar(client: httpx.AsyncClient, world: "World") -> None:
    """Remove the world's calendar link ("Smith school"): a family has one calendar
    account, so tests connecting another calendar remove it first."""
    for c in (await client.get("/api/v1/integrations", headers=world.alice.headers)).json():
        if c["kind"] in ("ical", "caldav", "google"):
            response = await client.delete(
                f"/api/v1/integrations/{c['id']}", headers=world.alice.headers
            )
            assert response.status_code == 204, response.text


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

        lists, tasks = await _build_tasks(client, alice, bob, dan, eve)
        approval_id = await _request_approval(engine, dan)
        memories, fact_id, conversation_id = await _build_knowledge(client, alice, dan)
        confirmation_id = await _pending_confirmation(engine, alice, conversation_id)
        channel_identity_id, push_subscription_id = await _alice_channels(engine, alice)
        reminder = await _post(
            client,
            alice,
            "/api/v1/reminders",
            {"text": "Water the plants", "remind_at": "2030-01-01T09:00:00Z", "repeat": "weekly"},
        )
        reminder_id = uuid.UUID(str(reminder["id"]))
        mcp_server_id, mcp_tool_id = await _family_mcp(engine, alice)
        inbox_item_id = await _inbox_item(engine, alice)
        access_token = await _post(client, alice, "/api/v1/access-tokens", {"name": "Laptop"})
        calendar = await _post(
            client,
            alice,
            "/api/v1/integrations/ical",
            {
                "name": "Smith school",
                "url": "https://school.example.com/smith.ics",
            },
        )
        connection_id = uuid.UUID(calendar["id"])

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
        card_id = await _document_card(engine, alice, infos["a"].tenant_object_id)

        # A screen on Family A's kitchen wall, added by Alice.
        started = (await client.post("/api/v1/screens/pairings")).json()
        screen = await _post(
            client, alice, "/api/v1/screens", {"code": started["code"], "name": "Kitchen"}
        )
        claimed = await client.post(
            "/api/v1/screens/pairings/claim", json={"secret": started["secret"]}
        )
        screen_key = claimed.json()["key"]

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
        lists=lists,
        tasks=tasks,
        approval_id=approval_id,
        memories=memories,
        fact_id=fact_id,
        conversation_id=conversation_id,
        confirmation_id=confirmation_id,
        connection_id=connection_id,
        channel_identity_id=channel_identity_id,
        push_subscription_id=push_subscription_id,
        reminder_id=reminder_id,
        mcp_server_id=mcp_server_id,
        mcp_tool_id=mcp_tool_id,
        access_token_id=uuid.UUID(access_token["id"]),
        inbox_item_id=inbox_item_id,
        card_id=card_id,
        screen_id=uuid.UUID(screen["id"]),
        screen_key=screen_key,
    )
