"""BUILD_SPEC §68.15 acceptance scenarios, walked end to end through the public API.

Starts from empty accounts (not the shared test world) so the whole family story is
exercised exactly as a real family would use it. Each numbered comment is the spec item.
"""

import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from app.approvals.service import ApprovalRequiredError
from app.auth.tokens import decode_access_token
from tests.integration.conftest import truncate_all
from tests.integration.test_approvals import EMAIL, authorise_email
from tests.integration.world import Actor, create_tenant, login, register, switch


async def _titles(c: httpx.AsyncClient, actor: Actor) -> set[str]:
    return {t["title"] for t in (await c.get("/api/v1/tasks", headers=actor.headers)).json()}


async def _lists(c: httpx.AsyncClient, actor: Actor) -> list[dict[str, Any]]:
    return (await c.get("/api/v1/task-lists", headers=actor.headers)).json()


async def _ok(response: httpx.Response, expected: int = 200) -> Any:
    assert response.status_code == expected, response.text
    return response.json() if response.content else {}


async def test_family_story(
    app: FastAPI, app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    await truncate_all(owner_engine)
    settings = app.state.settings
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        # 1. A family owner creates a family tenant.
        email, user_id = await register(c, "james")
        james = await login(c, settings, "james", email, user_id)
        await create_tenant(c, james, "James Family", "family")
        await _ok(await c.post("/api/v1/task-lists/defaults", headers=james.headers), 204)

        # 2. The owner invites another adult.
        email, user_id = await register(c, "partner")
        partner = await login(c, settings, "partner", email, user_id)
        roles = {
            r["key"]: r["id"] for r in (await c.get("/api/v1/roles", headers=james.headers)).json()
        }
        invite = await _ok(
            await c.post(
                "/api/v1/invitations",
                json={"email": partner.email, "role_id": roles["parent_guardian"]},
                headers=james.headers,
            ),
            201,
        )
        token = parse_qs(urlparse(str(invite["invite_url"])).query)["token"][0]
        accepted = await _ok(
            await c.post(
                "/api/v1/invitations/accept", json={"token": token}, headers=partner.headers
            )
        )
        partner.membership_id = uuid.UUID(str(accepted["membership_id"]))
        await _ok(await c.post("/api/v1/task-lists/defaults", headers=partner.headers), 204)

        # 3. The owner creates child accounts with guardian relationships.
        kids: dict[str, Actor] = {}
        for name in ("Lily", "Max"):
            child = await _ok(
                await c.post(
                    "/api/v1/children", json={"display_name": name}, headers=james.headers
                ),
                201,
            )
            code = await _ok(
                await c.post(
                    f"/api/v1/children/{child['membership_id']}/pairing-codes",
                    headers=james.headers,
                ),
                201,
            )
            # 4. The child signs in (by pairing their device) and sees their own dashboard.
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as device:
                paired = await _ok(
                    await device.post(
                        "/api/v1/auth/pair",
                        json={
                            "code": code["code"],
                            "device_name": f"{name}'s tablet",
                            "pin": "2468",
                        },
                    )
                )
            headers = {"Authorization": f"Bearer {paired['access_token']}"}
            me = await _ok(await c.get("/api/v1/tenants/current/me", headers=headers))
            assert me["is_child"] is True
            access = str(paired["access_token"])
            kids[name] = Actor(
                name=name.lower(),
                email="",
                user_id=uuid.UUID(str(child["user_id"])),
                session_id=decode_access_token(settings, access).session_id,
                token=access,
                tenant_id=uuid.UUID(str(me["tenant_id"])),
                membership_id=uuid.UUID(str(child["membership_id"])),
            )
            await _ok(await c.post("/api/v1/task-lists/defaults", headers=headers), 204)
        lily, max_ = kids["Lily"], kids["Max"]

        by_owner = {lst["owner_name"]: lst for lst in await _lists(c, lily)}
        lily_list = by_owner["Lily"]["id"]

        # 5. The child creates a personal task.
        own = await _ok(
            await c.post(
                "/api/v1/tasks",
                json={"list_id": lily_list, "title": "Lily's diary"},
                headers=lily.headers,
            ),
            201,
        )

        # 6. A parent assigns a task to the child.
        chore = await _ok(
            await c.post(
                "/api/v1/tasks",
                json={"title": "Feed the cat", "assignee_membership_id": str(lily.membership_id)},
                headers=james.headers,
            ),
            201,
        )
        assert chore["requires_review"] is True

        # 7. The child marks it complete.
        done = await _ok(
            await c.post(
                f"/api/v1/tasks/{chore['id']}/status",
                json={"status": "completed", "note": "Fed!"},
                headers=lily.headers,
            )
        )
        assert done["status"] == "needs_review"

        # 8. The parent sees the completion (and approves it).
        to_review = await _ok(
            await c.get(
                "/api/v1/tasks",
                params={"status": "needs_review", "assignee_id": str(lily.membership_id)},
                headers=james.headers,
            )
        )
        assert [t["title"] for t in to_review] == ["Feed the cat"]
        approved = await _ok(
            await c.post(
                f"/api/v1/tasks/{chore['id']}/review", json={"approve": True}, headers=james.headers
            )
        )
        assert approved["status"] == "completed"

        # 9. A sibling cannot see the child's private task list.
        max_titles = {
            t["title"] for t in (await c.get("/api/v1/tasks", headers=max_.headers)).json()
        }
        assert "Lily's diary" not in max_titles
        assert (
            await c.get(f"/api/v1/tasks/{own['id']}/history", headers=max_.headers)
        ).status_code == 404
        max_lists = {
            lst["id"] for lst in (await c.get("/api/v1/task-lists", headers=max_.headers)).json()
        }
        assert lily_list not in max_lists

        # 10. A child cannot read an adult's personal vault (conversations arrive in Phase 3).
        james_vault = next(
            v for v in (await c.get("/api/v1/vaults", headers=james.headers)).json() if v["is_mine"]
        )
        assert (
            await c.get(f"/api/v1/vaults/{james_vault['id']}", headers=lily.headers)
        ).status_code == 404

        # 11. A child cannot change their role or guardian relationships.
        assert (
            await c.patch(
                f"/api/v1/tenants/current/members/{lily.membership_id}",
                json={"role_id": roles["owner"]},
                headers=lily.headers,
            )
        ).status_code == 403
        guardians = (await c.get("/api/v1/guardians", headers=lily.headers)).json()
        assert guardians
        assert (
            await c.delete(f"/api/v1/guardians/{guardians[0]['id']}", headers=lily.headers)
        ).status_code == 403

        # 13. A family-shared task is visible to permitted family members.
        family_list = next(
            lst["id"] for lst in await _lists(c, james) if lst["visibility"] == "family_shared"
        )
        await _ok(
            await c.post(
                "/api/v1/tasks",
                json={"list_id": family_list, "title": "Pack for holiday"},
                headers=james.headers,
            ),
            201,
        )
        for member in (partner, lily, max_):
            titles = {
                t["title"] for t in (await c.get("/api/v1/tasks", headers=member.headers)).json()
            }
            assert "Pack for holiday" in titles, member.name

        # 14. An adult's personal task list is not visible to other adults by default.
        james_list = next(
            lst["id"]
            for lst in await _lists(c, james)
            if lst["owner_membership_id"] == str(james.membership_id)
        )
        await _ok(
            await c.post(
                "/api/v1/tasks",
                json={"list_id": james_list, "title": "Anniversary surprise"},
                headers=james.headers,
            ),
            201,
        )
        partner_titles = {
            t["title"] for t in (await c.get("/api/v1/tasks", headers=partner.headers)).json()
        }
        assert "Anniversary surprise" not in partner_titles

        # 15. A family tenant cannot access any other family's records.
        email, user_id = await register(c, "neighbour")
        neighbour = await login(c, settings, "neighbour", email, user_id)
        await create_tenant(c, neighbour, "Neighbour Family", "family")
        assert (await c.get("/api/v1/tasks", headers=neighbour.headers)).json() == []
        assert (
            await c.get(f"/api/v1/tasks/{chore['id']}/history", headers=neighbour.headers)
        ).status_code == 404

        # 16. A user in both a family and a business switches without cross-contamination.
        family_membership = partner.membership_id
        assert family_membership is not None
        await create_tenant(c, partner, "Partner Ltd", "business")
        business_tasks = (await c.get("/api/v1/tasks", headers=partner.headers)).json()
        business_members = (
            await c.get("/api/v1/tenants/current/members", headers=partner.headers)
        ).json()
        assert business_tasks == []
        assert [m["display_name"] for m in business_members] == ["Partner"]
        await switch(c, partner, family_membership)
        assert "Pack for holiday" in await _titles(c, partner)

    # 12. A child cannot send email or make a purchase without an authorised approval.
    with pytest.raises(ApprovalRequiredError):
        await authorise_email(app_engine, lily, EMAIL)
