"""Relay transitions through the real gate/runner with local Git and fake workers.

No db_pool/provider/service fixtures. SQL persistence is checked with fake cursors.
"""
import asyncio
import copy
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from apps.server.app import delegation, websocket
from apps.server.app.workspace_dev_store import persist_task, recent_tasks
from apps.server.tests.test_agent_profiles import project  # noqa: F401 — pytest fixture
from apps.server.tests.test_read_only_agents import readonly_project, provider, response, message, REQUEST  # noqa: F401
from packages.orchestrator.project import ProjectCoordinator
from packages.orchestrator.verification import VerificationResult


def watch(project):
    frames = []

    async def receive(frame):
        frames.append(copy.deepcopy(frame))

    project.runner.attach(receive)
    project.runner.client_id = "goal"
    return frames


def cards(frames, ident):
    return [frame["task"] for frame in frames if frame.get("task", {}).get("id") == f"native:routed:{ident}"]


async def test_dependency_wait_and_branch_preparation_are_real_transitions(project):
    frames = watch(project)
    project.coordinator.manager.capacity = 1
    project.hold = asyncio.Event()
    first = await project.run_task(title="First", prompt="First", branch="feat/first")
    await asyncio.wait_for(project.started.wait(), 2)
    second = await project.run_task(title="Second", prompt="Second", branch="feat/second", needs=[first["task_id"]])
    third = await project.run_task(title="Third", prompt="Third", branch="feat/third")
    await asyncio.sleep(0)
    waiting = cards(frames, second["task_id"])[-1]
    assert waiting["status"] == "queued"
    assert waiting["progress"]["phase"] == "dependency_wait"
    assert not waiting.get("workspace_id")
    assert len(project.branches) == 1
    capacity_wait = cards(frames, third["task_id"])[-1]
    assert capacity_wait["progress"]["phase"] == "queued" and not capacity_wait.get("workspace_id")
    project.hold.set()
    await project.finish(first)
    assert project.task(second)["status"] == "done"
    phases = [card["progress"]["phase"] for card in cards(frames, second["task_id"])]
    assert phases.index("dependency_wait") < phases.index("preparing") < phases.index("running") < phases.index("ready")
    assert "queued" in phases[phases.index("dependency_wait") + 1:]
    replay = project.runner.attach(AsyncMock())
    assert cards(replay, second["task_id"])[-1]["progress"]["phase"] == "ready"


async def test_verification_and_retry_do_not_publish_early_completion(project, monkeypatch):
    frames = watch(project)
    checking, release = asyncio.Event(), asyncio.Event()
    attempts = 0

    async def verify(command, cwd):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            checking.set()
            await release.wait()
            return VerificationResult(True, False, command=command, output="synthetic failure")
        return VerificationResult(True, True, command=command)

    monkeypatch.setattr(delegation.verification, "verify", verify)
    assigned = await project.run_task(title="Checked", prompt="Implement", branch="feat/checked", verify="mock-check")
    await asyncio.wait_for(checking.wait(), 2)
    ident = assigned["task_id"]
    assert cards(frames, ident)[-1]["progress"]["phase"] == "verifying"
    assert all(card["status"] != "done" for card in cards(frames, ident))
    # A second lead turn must not prune a CLI-finished card while checks run.
    await project.runner._run_turn("Independent question", "claude", False)
    assert f"routed:{ident}" in project.session.native_agents
    release.set()
    task = await project.finish(assigned)
    assert task["status"] == "done" and task["verification"]["passed"]
    updates = cards(frames, ident)
    assert any(card["progress"]["phase"] == "running" and card["progress"]["attempt"] == 2 for card in updates)
    assert updates[-1]["progress"]["phase"] == "ready"
    sequences = [card["progress"]["sequence"] for card in updates]
    assert sequences == sorted(sequences)
    stored = websocket.persist_task.call_args_list
    assert any(call.args[3].get("progress", {}).get("phase") == "verifying" for call in stored)
    assert any(call.args[3].get("progress", {}).get("attempt") == 2 for call in stored)


async def test_question_revision_cancel_and_late_progress(project):
    frames = watch(project)
    project.hold = asyncio.Event()
    assigned = await project.run_task(title="Waiting", prompt="Implement", branch="feat/waiting")
    await asyncio.wait_for(project.started.wait(), 2)
    ident = assigned["task_id"]
    pending = asyncio.create_task(project.coordinator.ask(f"routed:{ident}", [{"question": "Which interface?"}]))
    while not project.coordinator.state["questions"]:
        await asyncio.sleep(0)
    assert cards(frames, ident)[-1]["progress"]["phase"] == "awaiting_input"
    question = next(iter(project.coordinator.state["questions"].values()))
    await project.coordinator.action("answer", question_id=question["id"], answers=["Existing interface"])
    await pending
    assert cards(frames, ident)[-1]["progress"]["phase"] == "running"
    await project.coordinator.action("control", task_id=ident, operation="update", instruction="Revised requirement")
    assert cards(frames, ident)[-1]["revision"] == 2
    sequence = project.task(assigned)["progress"]["sequence"]
    await project.coordinator.task_changed(ident, "verifying", revision=1)
    assert project.task(assigned)["progress"]["sequence"] == sequence
    async with asyncio.timeout(2):
        while len(project.calls) < 2:
            await asyncio.sleep(0)
    await project.coordinator.action("control", task_id=ident, operation="cancel")
    await asyncio.gather(*list(project.session.active_delegations), return_exceptions=True)
    assert cards(frames, ident)[-1]["status"] == "cancelled"
    # The fake adapter may finish after its supervisor has been cancelled.
    # Even that late output must retain the coordinator's terminal status.
    project.hold.set()
    leaf_workers = [task for task in asyncio.all_tasks() if task.get_coro().__qualname__ == "_run_worker"]
    await asyncio.gather(*leaf_workers, return_exceptions=True)
    await project.coordinator.task_changed(ident, "running", revision=2)
    assert project.task(assigned)["progress"]["phase"] == "cancelled"


def fake_pool(*rows):
    pool = MagicMock()
    execute = AsyncMock(side_effect=[SimpleNamespace(fetchall=AsyncMock(return_value=value)) for value in rows])
    pool.connection.return_value.__aenter__.return_value.execute = execute
    return pool, execute


async def test_recent_tasks_preserves_reused_plan_ids_by_prompt():
    stamp = datetime(2026, 12, 30, tzinfo=timezone.utc)
    rows = [
        ("prompt-two", {"id": "verify", "title": "Again", "status": "running"}, stamp, "project"),
        ("prompt-one", {"id": "verify", "title": "Test", "status": "done",
                        "merge": {"status": "empty"}}, stamp, "project"),
    ]
    pool, _ = fake_pool(rows, [])

    result = await recent_tasks(pool, "project")

    assert result == [
        {**state, "client_id": client, "thread_id": thread, "updated_at": updated.isoformat()}
        for client, state, updated, thread in rows
    ]


async def test_durable_overlay_restores_input_revision_and_branchless_integration():
    stamp = datetime(2026, 12, 30, tzinfo=timezone.utc)
    rows = [
        ("origin", {"id": "native:routed:one", "status": "running", "title": "Review"}, stamp, "project"),
        ("earlier", {"id": "native:routed:one", "status": "queued", "title": "Review"}, stamp, "project"),
    ]
    state = {"tasks": {"one": {
        "id": "one", "title": "Review", "status": "integrated", "read_only": True, "revision": 2,
        "progress": {"phase": "integrated", "sequence": 8, "attempt": 1}, "prompt": "private prompt", "output": "private output",
    }, "queued": {"id": "queued", "title": "Queued", "status": "waiting", "revision": 1}}}
    pool, _ = fake_pool(rows, [("project", state)])
    result = await recent_tasks(pool, "project")
    review, = [task for task in result if task["id"] == "native:routed:one"]
    assert review["read_only"] and review["status"] == "integrated" and review["revision"] == 2
    assert review["client_id"] == "origin" and review["progress"]["sequence"] == 8
    assert "private" not in json.dumps(result)
    assert any(task["status"] == "waiting" for task in result)


async def test_progress_persistence_allowlist_excludes_transcript():
    pool = MagicMock()
    execute = AsyncMock()
    pool.connection.return_value.__aenter__.return_value.execute = execute
    await persist_task(pool, "project", "origin", {
        "id": "native:routed:one", "status": "running", "revision": 3, "read_only": True,
        "progress": {"phase": "verifying", "sequence": 9, "attempt": 2}, "output": "private output", "prompt": "private prompt",
    })
    payload = execute.call_args.args[1][-1].obj
    assert payload["progress"] == {"phase": "verifying", "sequence": 9, "attempt": 2}
    assert payload["revision"] == 3 and payload["read_only"]
    assert "output" not in payload and "prompt" not in payload


async def test_read_only_progress_finishes_without_integration_wait(readonly_project, monkeypatch):
    project = readonly_project
    frames = watch(project)
    provider(monkeypatch, lambda request: response(message("Mock investigation complete")))
    assigned = await project.run_task(**REQUEST)
    await project.finish(assigned)
    updates = cards(frames, assigned["task_id"])
    assert any(card["progress"]["phase"] == "running" for card in updates)
    assert updates[-1]["progress"]["phase"] == "integrated"
    assert updates[-1]["read_only"] and not updates[-1].get("workspace_id")
    assert not any(card["progress"]["phase"] in ("ready", "verifying", "preparing_integration") for card in updates)


async def test_restart_marks_saved_execution_interrupted_without_resetting_sequence():
    state = {"tasks": {"one": {"id": "one", "goal_id": "goal", "status": "running", "revision": 2,
                                "progress": {"phase": "verifying", "sequence": 6, "attempt": 2}}}}
    pool = MagicMock()
    execute = AsyncMock(return_value=SimpleNamespace(fetchone=AsyncMock(return_value=(state,))))
    pool.connection.return_value.__aenter__.return_value.execute = execute
    coordinator = ProjectCoordinator("project", pool, AsyncMock())
    await coordinator.load()
    task = coordinator.state["tasks"]["one"]
    assert task["status"] == "interrupted"
    assert task["progress"] == {"phase": "interrupted", "sequence": 7, "attempt": 2}
