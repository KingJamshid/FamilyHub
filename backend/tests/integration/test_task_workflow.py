"""Task lifecycle: completion, review, transitions, assignment rules and recurrence."""

from datetime import UTC, datetime

import httpx

from tests.integration.world import Actor, World


async def _status(
    client: httpx.AsyncClient, actor: Actor, task_id: object, status: str, note: str | None = None
) -> httpx.Response:
    body: dict[str, str] = {"status": status}
    if note:
        body["note"] = note
    return await client.post(f"/api/v1/tasks/{task_id}/status", json=body, headers=actor.headers)


async def _review(
    client: httpx.AsyncClient, actor: Actor, task_id: object, approve: bool
) -> httpx.Response:
    return await client.post(
        f"/api/v1/tasks/{task_id}/review", json={"approve": approve}, headers=actor.headers
    )


async def test_child_completes_and_parent_approves(world: World) -> None:
    tidy = world.tasks["Tidy bedroom"]
    async with world.client() as client:
        started = await _status(client, world.dan, tidy, "in_progress")
        assert started.json()["status"] == "in_progress"
        done = await _status(client, world.dan, tidy, "completed", note="All tidy!")
        # Needs a parent's review, but the completion time is recorded for them.
        assert done.json()["status"] == "needs_review"
        assert done.json()["completed_at"] is not None

        # The child can't approve their own work.
        assert (await _review(client, world.dan, tidy, True)).status_code == 403

        approved = await _review(client, world.alice, tidy, True)
        assert approved.status_code == 200
        assert approved.json()["status"] == "completed"
        assert approved.json()["reviewed_at"] is not None

        history = (
            await client.get(f"/api/v1/tasks/{tidy}/history", headers=world.alice.headers)
        ).json()
    kinds = [(h["event_type"], h["member_name"]) for h in history]
    assert ("reviewed", "Alice") in kinds
    assert any(h["note"] == "All tidy!" and h["member_name"] == "Dan" for h in history)


async def test_parent_can_send_work_back(world: World) -> None:
    tidy = world.tasks["Tidy bedroom"]
    async with world.client() as client:
        await _status(client, world.dan, tidy, "completed")
        sent_back = await _review(client, world.alice, tidy, False)
    assert sent_back.json()["status"] == "in_progress"
    assert sent_back.json()["completed_at"] is None


async def test_child_cannot_rewrite_or_cancel_assigned_task(world: World) -> None:
    tidy = world.tasks["Tidy bedroom"]
    async with world.client() as client:
        edit = await client.patch(
            f"/api/v1/tasks/{tidy}", json={"title": "Do nothing"}, headers=world.dan.headers
        )
        cancel = await _status(client, world.dan, tidy, "cancelled")
        # But the parent can.
        parent_cancel = await _status(client, world.alice, tidy, "cancelled")
    assert edit.status_code == 403
    assert cancel.status_code == 403
    assert parent_cancel.status_code == 200


async def test_child_task_creation_rules(world: World) -> None:
    async with world.client() as client:
        own = await client.post(
            "/api/v1/tasks",
            json={"list_id": str(world.lists["dan"]), "title": "Practise piano"},
            headers=world.dan.headers,
        )
        assert own.status_code == 201
        # Children can't add to the family list, assign to siblings, or touch a sibling's list.
        family = await client.post(
            "/api/v1/tasks",
            json={"list_id": str(world.lists["family"]), "title": "Family thing"},
            headers=world.dan.headers,
        )
        assign = await client.post(
            "/api/v1/tasks",
            json={
                "list_id": str(world.lists["dan"]),
                "title": "Eve does my chores",
                "assignee_membership_id": str(world.eve.membership_id),
            },
            headers=world.dan.headers,
        )
        sibling = await client.post(
            "/api/v1/tasks",
            json={"list_id": str(world.lists["eve"]), "title": "Into eve's list"},
            headers=world.dan.headers,
        )
    assert family.status_code == 403
    assert assign.status_code == 403
    assert sibling.status_code == 404


async def test_adults_private_lists_stay_private(world: World) -> None:
    async with world.client() as client:
        for actor, list_key in ((world.bob, "alice"), (world.alice, "bob")):
            response = await client.post(
                "/api/v1/tasks",
                json={"list_id": str(world.lists[list_key]), "title": "Snoop"},
                headers=actor.headers,
            )
            assert response.status_code == 404
        present = world.tasks["Buy bob a present"]
        assert (await _status(client, world.bob, present, "completed")).status_code == 404


async def test_invalid_transitions_are_refused(world: World) -> None:
    errand = world.tasks["Bob private errand"]
    async with world.client() as client:
        assert (await _status(client, world.bob, errand, "completed")).status_code == 200
        assert (await _status(client, world.bob, errand, "waiting")).status_code == 409
        # Review isn't a manual status.
        bad = await client.post(
            f"/api/v1/tasks/{errand}/status",
            json={"status": "needs_review"},
            headers=world.bob.headers,
        )
        assert bad.status_code == 422


async def test_assignee_can_complete_family_task(world: World) -> None:
    bins = world.tasks["Take the bins out"]
    async with world.client() as client:
        done = await _status(client, world.bob, bins, "completed")
    # Adult-to-adult assignment doesn't require review by default.
    assert done.json()["status"] == "completed"


async def test_recurring_task_spawns_next_occurrence(world: World) -> None:
    due = datetime(2026, 3, 28, 9, 0, tzinfo=UTC)  # a Saturday, before the clocks change
    async with world.client() as client:
        # Recurrence follows the family's local time zone.
        tz = await client.patch(
            "/api/v1/tenants/current",
            json={"timezone": "Europe/London"},
            headers=world.alice.headers,
        )
        assert tz.status_code == 200
        created = await client.post(
            "/api/v1/tasks",
            json={
                "title": "Water the plants",
                "assignee_membership_id": str(world.dan.membership_id),
                "due_at": due.isoformat(),
                "recurrence_rule": "FREQ=WEEKLY;BYDAY=SA",
                "requires_review": False,
            },
            headers=world.alice.headers,
        )
        assert created.status_code == 201, created.text
        task_id = created.json()["id"]
        assert (await _status(client, world.dan, task_id, "completed")).status_code == 200
        # Re-completing after a reopen must not create a duplicate.
        assert (await _status(client, world.alice, task_id, "in_progress")).status_code == 200
        assert (await _status(client, world.alice, task_id, "completed")).status_code == 200
        tasks = (await client.get("/api/v1/tasks", headers=world.dan.headers)).json()
    nexts = [t for t in tasks if t["title"] == "Water the plants" and t["status"] == "not_started"]
    assert len(nexts) == 1
    # 09:00 local is 08:00 UTC once British Summer Time starts.
    assert nexts[0]["due_at"].startswith("2026-04-04T08:00:00")
    assert nexts[0]["source"] == "recurring_rule"


async def test_bad_recurrence_rule_is_rejected(world: World) -> None:
    async with world.client() as client:
        response = await client.post(
            "/api/v1/tasks",
            json={
                "list_id": str(world.lists["alice"]),
                "title": "Spam",
                "due_at": "2026-03-28T09:00:00Z",
                "recurrence_rule": "FREQ=MINUTELY",
            },
            headers=world.alice.headers,
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_RECURRENCE"


async def test_guardian_creates_extra_list_for_child(world: World) -> None:
    async with world.client() as client:
        created = await client.post(
            "/api/v1/task-lists",
            json={
                "name": "Homework",
                "category": "personal",
                "for_child_membership_id": str(world.eve.membership_id),
            },
            headers=world.alice.headers,
        )
        assert created.status_code == 201
        list_id = created.json()["id"]
        eve_lists = {
            lst["id"]
            for lst in (await client.get("/api/v1/task-lists", headers=world.eve.headers)).json()
        }
        dan_lists = {
            lst["id"]
            for lst in (await client.get("/api/v1/task-lists", headers=world.dan.headers)).json()
        }
        # Bob isn't eve's guardian.
        denied = await client.post(
            "/api/v1/task-lists",
            json={
                "name": "Bob's list for eve",
                "category": "personal",
                "for_child_membership_id": str(world.eve.membership_id),
            },
            headers=world.bob.headers,
        )
    assert list_id in eve_lists
    assert list_id not in dan_lists
    assert denied.status_code == 403


async def test_a_task_for_several_people(world: World) -> None:
    """One shared task: in each person's list, any of them can finish it, and only its
    people (and a guardian of a child on it) see it outside the list's own readers."""
    dan, bob = str(world.dan.membership_id), str(world.bob.membership_id)
    async with world.client() as client:
        created = await client.post(
            "/api/v1/tasks",
            # Alice's private list: Bob sees it only as its second person.
            json={
                "list_id": str(world.lists["alice"]),
                "title": "Pack for the trip",
                "assignee_membership_ids": [dan, bob],
            },
            headers=world.alice.headers,
        )
        assert created.status_code == 201, created.text
        task = created.json()
        assert [p["name"] for p in task["assignees"]] == ["Dan", "Bob"]
        assert task["assignee_membership_id"] == dan  # the main person

        for actor, member in ((world.bob, bob), (world.dan, dan)):
            mine = await client.get(
                "/api/v1/tasks", params={"assignee_id": member}, headers=actor.headers
            )
            assert task["id"] in {t["id"] for t in mine.json()}
        # Eve isn't on it and it isn't in a list she can read.
        assert (await _status(client, world.eve, task["id"], "in_progress")).status_code == 404

        # Changing who it's for: Dan comes off it and can no longer see it.
        edited = await client.patch(
            f"/api/v1/tasks/{task['id']}",
            json={"assignee_membership_ids": [bob], "recurrence_rule": None},
            headers=world.alice.headers,
        )
        assert [p["name"] for p in edited.json()["assignees"]] == ["Bob"]
        assert (await _status(client, world.dan, task["id"], "in_progress")).status_code == 404

        done = await _status(client, world.bob, task["id"], "completed")
    assert done.status_code == 200
    assert done.json()["status"] in ("completed", "needs_review")
