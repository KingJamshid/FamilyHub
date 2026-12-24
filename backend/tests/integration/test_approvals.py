"""Guardian approvals bound to one exact action (BUILD_SPEC §68.4, acceptance test 12)."""

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.approvals import service as approvals
from app.approvals.service import ApprovalInvalidError, ApprovalRequiredError
from app.database.session import transaction
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext, UserContext, resolve_tenant_context
from tests.integration.world import Actor, World

EMAIL = {"to": "teacher@example.com", "subject": "Homework", "body": "Please see attached"}


@asynccontextmanager
async def as_member(
    engine: AsyncEngine, actor: Actor
) -> AsyncGenerator[tuple[AsyncSession, TenantContext]]:
    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(actor.user_id, actor.session_id), actor.tenant_id
        )
        assert ctx is not None
        yield session, ctx


async def authorise_email(
    engine: AsyncEngine, actor: Actor, payload: dict[str, Any], approval_id: uuid.UUID | None = None
) -> None:
    async with as_member(engine, actor) as (session, ctx):
        await approvals.authorise_action(
            engine,
            session,
            ctx,
            permission=P.EMAIL_SEND,
            action_type="email.send",
            payload=payload,
            summary="Send an email to the teacher",
            approval_id=approval_id,
        )


async def _child_requests(engine: AsyncEngine, child: Actor) -> uuid.UUID:
    with pytest.raises(ApprovalRequiredError) as raised:
        await authorise_email(engine, child, EMAIL)
    return raised.value.approval_id


async def test_adult_with_permission_needs_no_approval(
    world: World, app_engine: AsyncEngine
) -> None:
    await authorise_email(app_engine, world.alice, EMAIL)


async def test_child_needs_guardian_approval_for_the_exact_action(
    world: World, app_engine: AsyncEngine
) -> None:
    approval_id = await _child_requests(app_engine, world.dan)

    async with world.client() as client:
        # Visible to the child and their guardian, not to other adults or siblings.
        for actor, visible in (
            (world.dan, True),
            (world.alice, True),
            (world.bob, False),
            (world.eve, False),
        ):
            ids = {
                a["id"]
                for a in (await client.get("/api/v1/approvals", headers=actor.headers)).json()
            }
            assert (str(approval_id) in ids) is visible, actor.name

        # Only a guardian may decide; never the child, a sibling or another adult.
        for actor in (world.dan, world.eve, world.bob):
            response = await client.post(
                f"/api/v1/approvals/{approval_id}/decision",
                json={"approve": True},
                headers=actor.headers,
            )
            assert response.status_code in (403, 404), actor.name
        approved = await client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"approve": True},
            headers=world.alice.headers,
        )
        assert approved.json()["status"] == "approved"

    # A changed action doesn't match the approval...
    with pytest.raises(ApprovalInvalidError):
        await authorise_email(
            app_engine, world.dan, {**EMAIL, "to": "someone-else@example.com"}, approval_id
        )
    # ...the exact action does, once...
    await authorise_email(app_engine, world.dan, EMAIL, approval_id)
    # ...and never again.
    with pytest.raises(ApprovalInvalidError):
        await authorise_email(app_engine, world.dan, EMAIL, approval_id)


async def test_a_claimed_approval_is_not_an_approval(world: World, app_engine: AsyncEngine) -> None:
    """A model saying "Mum said yes" can only supply an ID; unknown IDs are worthless."""
    with pytest.raises(ApprovalInvalidError):
        await authorise_email(app_engine, world.dan, EMAIL, uuid.uuid4())


async def test_another_childs_approval_cannot_be_borrowed(
    world: World, app_engine: AsyncEngine
) -> None:
    approval_id = await _child_requests(app_engine, world.dan)
    async with world.client() as client:
        await client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"approve": True},
            headers=world.alice.headers,
        )
    with pytest.raises(ApprovalInvalidError):
        await authorise_email(app_engine, world.eve, EMAIL, approval_id)


async def test_rejected_and_expired_approvals_cannot_be_used(
    world: World, app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    rejected = await _child_requests(app_engine, world.dan)
    async with world.client() as client:
        await client.post(
            f"/api/v1/approvals/{rejected}/decision",
            json={"approve": False},
            headers=world.alice.headers,
        )
    with pytest.raises(ApprovalInvalidError):
        await authorise_email(app_engine, world.dan, EMAIL, rejected)

    expired = await _child_requests(app_engine, world.dan)
    async with world.client() as client:
        await client.post(
            f"/api/v1/approvals/{expired}/decision",
            json={"approve": True},
            headers=world.alice.headers,
        )
    async with owner_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE approvals NO FORCE ROW LEVEL SECURITY"))
        await conn.execute(
            text("UPDATE approvals SET expires_at = :t WHERE id = :id"),
            {"t": datetime.now(UTC) - timedelta(minutes=1), "id": expired},
        )
        await conn.execute(text("ALTER TABLE approvals FORCE ROW LEVEL SECURITY"))
    with pytest.raises(ApprovalInvalidError):
        await authorise_email(app_engine, world.dan, EMAIL, expired)


async def test_pending_world_approval_is_decidable_once(world: World) -> None:
    async with world.client() as client:
        first = await client.post(
            f"/api/v1/approvals/{world.approval_id}/decision",
            json={"approve": True},
            headers=world.alice.headers,
        )
        second = await client.post(
            f"/api/v1/approvals/{world.approval_id}/decision",
            json={"approve": False},
            headers=world.alice.headers,
        )
    assert first.status_code == 200
    assert second.status_code == 403
