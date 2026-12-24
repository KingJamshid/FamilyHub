"""Who can see which task lists and tasks (read-only world)."""

import pytest

from tests.integration.world import Actor, World

ACTORS = ("alice", "bob", "dan", "eve", "frank", "bob_c")

ALL_A_TASKS = {
    "Take the bins out",
    "Buy bob a present",
    "Bob private errand",
    "Tidy bedroom",
    "Dan secret plan",
    "Eve homework",
}

# Family jobs are shared; personal lists are private; children's lists are visible to
# the child and their guardian (alice) only. Siblings never see each other's lists, and
# the owner never sees another adult's private list.
EXPECTED_TASKS: dict[str, set[str]] = {
    "alice": {
        "Take the bins out",
        "Buy bob a present",
        "Tidy bedroom",
        "Dan secret plan",
        "Eve homework",
    },
    "bob": {"Take the bins out", "Bob private errand"},
    "dan": {"Take the bins out", "Tidy bedroom", "Dan secret plan"},
    "eve": {"Take the bins out", "Eve homework"},
    "frank": set(),
    "bob_c": set(),
}
EXPECTED_LISTS: dict[str, set[str]] = {
    "alice": {"family", "alice", "dan", "eve"},
    "bob": {"family", "bob"},
    "dan": {"family", "dan"},
    "eve": {"family", "eve"},
    "frank": set(),
    "bob_c": set(),
}


def _actor(world: World, name: str) -> Actor:
    return getattr(world, name)


@pytest.mark.parametrize("actor_name", ACTORS)
async def test_task_list_visibility(world_ro: World, actor_name: str) -> None:
    actor = _actor(world_ro, actor_name)
    async with world_ro.client() as client:
        response = await client.get("/api/v1/task-lists", headers=actor.headers)
    visible = {lst["id"] for lst in response.json()}
    expected = {str(world_ro.lists[k]) for k in EXPECTED_LISTS[actor_name]}
    assert visible & {str(v) for v in world_ro.lists.values()} == expected


@pytest.mark.parametrize("actor_name", ACTORS)
async def test_task_visibility(world_ro: World, actor_name: str) -> None:
    actor = _actor(world_ro, actor_name)
    async with world_ro.client() as client:
        listed = (await client.get("/api/v1/tasks", headers=actor.headers)).json()
        titles = {t["title"] for t in listed} & ALL_A_TASKS
        assert titles == EXPECTED_TASKS[actor_name]
        # Direct access to an invisible task (or its history) is NOT_FOUND.
        for title in ALL_A_TASKS - EXPECTED_TASKS[actor_name]:
            task_id = world_ro.tasks[title]
            history = await client.get(f"/api/v1/tasks/{task_id}/history", headers=actor.headers)
            assert history.status_code == 404, (actor_name, title)


async def test_guardian_can_filter_by_child(world_ro: World) -> None:
    async with world_ro.client() as client:
        response = await client.get(
            "/api/v1/tasks",
            params={"assignee_id": str(world_ro.dan.membership_id)},
            headers=world_ro.alice.headers,
        )
    assert {t["title"] for t in response.json()} == {"Tidy bedroom"}


async def test_parent_assigned_task_abilities(world_ro: World) -> None:
    async with world_ro.client() as client:
        as_dan = (await client.get("/api/v1/tasks", headers=world_ro.dan.headers)).json()
        as_alice = (await client.get("/api/v1/tasks", headers=world_ro.alice.headers)).json()
    tidy_dan = next(t for t in as_dan if t["title"] == "Tidy bedroom")
    tidy_alice = next(t for t in as_alice if t["title"] == "Tidy bedroom")
    assert tidy_dan["source"] == "parent_assignment"
    assert tidy_dan["requires_review"] is True
    # The child can progress it but not rewrite or review it...
    assert (tidy_dan["can_edit"], tidy_dan["can_change_status"], tidy_dan["can_review"]) == (
        False,
        True,
        False,
    )
    # ...and the assigning guardian can do all three.
    assert (tidy_alice["can_edit"], tidy_alice["can_review"]) == (True, True)
    secret = next(t for t in as_dan if t["title"] == "Dan secret plan")
    assert secret["can_edit"] is True
