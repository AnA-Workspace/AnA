"""Structured acceptance items decide whether a goal may finish."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.server.app.gate import ProjectAction, gate_project
from packages.governance.session import GateRegistry
from packages.mcp.servers import delegate
from packages.orchestrator import verification
from packages.orchestrator.acceptance import GoalIncomplete
from packages.orchestrator.project import ProjectCoordinator

TASKS = {"id": "work", "description": "작업 통합", "kind": "tasks"}
VERIFY = {"id": "check", "description": "전체 검증", "kind": "verify"}
MANUAL = {"id": "deploy", "description": "운영자 배포", "kind": "manual"}
PASSED = verification.VerificationResult(ran=True, passed=True, command="true").as_dict()


async def project(workspace_dir="."):
    coordinator = ProjectCoordinator("project", None, AsyncMock(), workspace_dir=str(workspace_dir))
    await coordinator.prepare_turn("Build A", "goal-a", False)
    return coordinator


async def add(coordinator, task_id, status="integrated", **fields):
    await coordinator.add_task(task_id, task_id, "Implement", "goal-a", [], 0,
                               workspace_id=fields.pop("workspace_id", ""), verify=fields.pop("verify", ""))
    coordinator.state["tasks"][task_id].update(status=status, **fields)


def goal(coordinator):
    return coordinator.state["goals"]["goal-a"]


def snapshot(coordinator):
    return json.loads(coordinator.context().split("\n", 1)[1])


async def update(coordinator, **arguments):
    return await coordinator.action("goal", goal_id="goal-a", **arguments)


async def refused(coordinator, **arguments):
    with pytest.raises(GoalIncomplete) as caught:
        await update(coordinator, status="done", **arguments)
    assert goal(coordinator)["status"] != "done"
    return [(entry["id"], entry["code"]) for entry in caught.value.unmet]


async def test_goal_finishes_when_every_item_is_met(tmp_path):
    coordinator = await project(tmp_path)
    await add(coordinator, "one", verify="true", verification=PASSED)
    await update(coordinator, verify="true", acceptance=[TASKS, VERIFY, MANUAL])
    assert [entry["code"] for entry in snapshot(coordinator)["acceptance"]["unmet"]] == [
        "verification_missing", "evidence_missing"]
    await update(coordinator, status="done", evidence=[{"id": "deploy", "evidence": "운영자가 health 200 확인"}])
    assert goal(coordinator)["status"] == "done"
    assert goal(coordinator)["acceptance_check"] == {"revision": 2, "total": 3, "met": 3, "unmet": []}


async def test_simple_answer_and_legacy_goal_finish_without_items():
    coordinator = await project()
    await update(coordinator, criteria="답변 완료", status="done")
    assert goal(coordinator)["status"] == "done"
    assert "acceptance" not in snapshot(coordinator)


async def test_legacy_goal_may_finish_with_cancelled_task():
    coordinator = await project()
    await add(coordinator, "one", "cancelled")
    await update(coordinator, status="done")
    assert goal(coordinator)["status"] == "done"


@pytest.mark.parametrize("status,fields,code", [
    ("cancelled", {}, "task_cancelled"),
    ("superseded", {}, "task_superseded"),
    ("integrated", {"verify": "true"}, "verification_missing"),
    ("integrated", {"verification": {"ran": True, "passed": False}}, "verification_failed"),
    ("integrated", {"verify": "true", "verification": {"ran": False, "passed": False}}, "verification_missing"),
    ("integrated", {"verify": "true", "verification": {**PASSED, "ran": False}}, "verification_missing"),
    ("integrated", {"verify": "pytest", "verification": PASSED}, "verification_missing"),
])
async def test_required_task_without_good_evidence_blocks(status, fields, code):
    coordinator = await project()
    await add(coordinator, "one", status, **fields)
    await update(coordinator, acceptance=[{**TASKS, "task_ids": ["one"]}])
    assert await refused(coordinator) == [("work", code)]


async def test_unintegrated_task_blocks_and_names_the_task():
    coordinator = await project()
    await add(coordinator, "one", "done")
    await update(coordinator, acceptance=[TASKS])
    assert await refused(coordinator) == [("", "goal_tasks_open"), ("work", "task_not_integrated")]
    assert snapshot(coordinator)["acceptance"]["unmet"][1]["task_id"] == "one"


async def test_tasks_item_needs_a_task():
    coordinator = await project()
    assert await refused(coordinator, acceptance=[TASKS]) == [("work", "no_tasks")]


async def test_resumed_task_replaces_superseded_one():
    coordinator = await project()
    await add(coordinator, "one", "error", workspace_id="branch")
    await update(coordinator, acceptance=[{**TASKS, "task_ids": ["one"]}])
    await add(coordinator, "two", workspace_id="branch")
    assert coordinator.state["tasks"]["one"]["status"] == "superseded"
    await update(coordinator, status="done")
    assert goal(coordinator)["status"] == "done"


async def test_another_goals_result_does_not_replace_a_superseded_task():
    coordinator = await project()
    await add(coordinator, "one", workspace_id="branch")
    await update(coordinator, acceptance=[{**TASKS, "task_ids": ["one"]}])
    await coordinator.prepare_turn("Build B", "goal-b", False)
    await coordinator.add_task("other", "other", "Implement", "goal-b", [], 0, workspace_id="branch")
    coordinator.state["tasks"]["other"]["status"] = "integrated"
    assert await refused(coordinator) == [("work", "task_superseded")]
    await add(coordinator, "two", workspace_id="branch")
    await update(coordinator, status="done")


async def test_task_check_matches_the_stripped_and_masked_command():
    coordinator = await project()
    coordinator.clean = lambda text: text.replace("hunter2", "***")
    await add(coordinator, "one", verify=" check hunter2\n", verification={**PASSED, "command": "check ***"})
    await update(coordinator, acceptance=[TASKS], status="done")
    assert goal(coordinator)["status"] == "done"


async def test_cancelled_task_can_be_replaced_explicitly():
    coordinator = await project()
    await add(coordinator, "one", "cancelled")
    await add(coordinator, "two")
    await update(coordinator, acceptance=[TASKS])
    assert await refused(coordinator) == [("work", "task_cancelled")]
    await update(coordinator, status="done", acceptance=[{**TASKS, "task_ids": ["two"]}])


async def test_waiting_question_blocks_even_without_items():
    coordinator = await project()
    coordinator.state["questions"]["q"] = {"id": "q", "goal_id": "goal-a", "status": "waiting"}
    assert await refused(coordinator) == [("", "question_waiting")]


async def test_failed_goal_check_blocks_and_success_is_not_reused(tmp_path):
    coordinator = await project(tmp_path)
    await update(coordinator, verify="test -e ready", acceptance=[VERIFY])
    assert await refused(coordinator) == [("", "verification_failed")]
    assert snapshot(coordinator)["acceptance"]["unmet"][0]["code"] == "verification_failed"
    (tmp_path / "ready").touch()
    await update(coordinator, status="done")
    (tmp_path / "ready").unlink()
    with pytest.raises(GoalIncomplete):
        await update(coordinator, status="done")
    assert goal(coordinator)["status"] == "active"


async def test_verify_item_needs_a_command_and_ignores_another_commands_result(tmp_path):
    coordinator = await project(tmp_path)
    assert await refused(coordinator, acceptance=[VERIFY]) == [("check", "verify_not_configured")]
    await update(coordinator, status="done", verify="true")
    await update(coordinator, status="active", verify="test -e missing")
    assert snapshot(coordinator)["acceptance"]["unmet"][0]["code"] == "verification_missing"


async def test_reading_state_never_runs_a_command(monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(verification, "verify", run)
    coordinator = await project()
    await update(coordinator, verify="true", acceptance=[VERIFY, MANUAL])
    await coordinator.action("state")
    await coordinator.action("state", goal_id="goal-a")
    # Unmet evidence is reported before spending time on the check.
    assert await refused(coordinator) == [("deploy", "evidence_missing")]
    run.assert_not_called()


@pytest.mark.parametrize("change,code", [
    (lambda c: update(c, criteria="Changed"), "definition_stale"),
    (lambda c: update(c, acceptance=[MANUAL, {**MANUAL, "id": "other"}],
                      evidence=[{"id": "other", "evidence": "seen"}]), "evidence_stale"),
    (lambda c: add(c, "late"), "evidence_stale"),
])
async def test_goal_changes_invalidate_manual_evidence(change, code):
    coordinator = await project()
    await update(coordinator, acceptance=[MANUAL], evidence=[{"id": "deploy", "evidence": "seen"}])
    assert snapshot(coordinator)["acceptance"]["unmet"] == []
    await change(coordinator)
    assert await refused(coordinator) == [("deploy", code)]
    await update(coordinator, status="done", acceptance=[MANUAL], evidence=[{"id": "deploy", "evidence": "again"}])


async def test_worker_revision_invalidates_manual_evidence():
    coordinator = await project()
    await add(coordinator, "one", "running")
    await update(coordinator, acceptance=[MANUAL], evidence=[{"id": "deploy", "evidence": "seen"}])
    await coordinator.action("control", task_id="one", operation="update", instruction="New")
    coordinator.state["tasks"]["one"]["status"] = "integrated"
    assert await refused(coordinator) == [("deploy", "evidence_stale")]


async def test_amendment_reopens_a_finished_goal():
    coordinator = await project()
    evidence = [{"id": "deploy", "evidence": "seen"}]
    await update(coordinator, acceptance=[MANUAL], evidence=evidence, status="done")
    await coordinator.prepare_turn("Change A", "amendment", False)
    await update(coordinator, amends_request=True)
    assert goal(coordinator)["status"] == "active"
    assert await refused(coordinator) == [("deploy", "definition_stale")]
    await update(coordinator, acceptance=[MANUAL], evidence=evidence, status="done")
    assert coordinator.state["goals"]["amendment"]["status"] == "done"


async def test_retrying_the_same_values_keeps_the_revision():
    coordinator = await project()
    arguments = {"criteria": "Ship", "acceptance": [MANUAL], "evidence": [{"id": "deploy", "evidence": "seen"}]}
    await update(coordinator, **arguments)
    revision = goal(coordinator)["revision"]
    await update(coordinator, status="done", criteria="Ship", acceptance=[MANUAL])
    assert goal(coordinator)["revision"] == revision


def check_with(monkeypatch, change):
    async def check(command, cwd):
        await change()
        return verification.VerificationResult(ran=True, passed=True, command=command)

    monkeypatch.setattr(verification, "verify", check)


async def revise_and_integrate(coordinator, task_id):
    task = coordinator.state["tasks"][task_id]
    task["status"] = "running"
    await coordinator.action("control", task_id=task_id, operation="update", instruction="New")
    task["status"] = "integrated"


@pytest.mark.parametrize("change", [
    lambda c: update(c, criteria="Changed meanwhile"),
    lambda c: revise_and_integrate(c, "one"),
    lambda c: add(c, "late", "running"),
    lambda c: add(c, "late"),
    lambda c: add(c, "two", workspace_id="branch"),
])
@pytest.mark.parametrize("items", [[], [VERIFY]])
async def test_changes_during_the_check_prevent_completion(monkeypatch, change, items):
    coordinator = await project()
    await add(coordinator, "one", workspace_id="branch")
    await update(coordinator, verify="true", acceptance=items)
    check_with(monkeypatch, lambda: change(coordinator))
    assert await refused(coordinator) == [("", "changed_during_check")]
    assert goal(coordinator)["status"] == "active"
    assert "verification" not in goal(coordinator)


@pytest.mark.parametrize("before", ["active", "blocked", "done"])
async def test_block_during_the_check_is_kept(monkeypatch, before):
    coordinator = await project()
    await update(coordinator, verify="true", status=before)
    goal(coordinator).pop("verification", None)
    check_with(monkeypatch, lambda: update(coordinator, status="blocked"))
    assert await refused(coordinator) == [("", "changed_during_check")]
    assert goal(coordinator)["status"] == "blocked"
    assert "verification" not in goal(coordinator)


async def test_overtaken_completion_does_not_reopen_the_finished_goal(monkeypatch):
    coordinator = await project()
    await update(coordinator, verify="true", acceptance=[VERIFY])
    nested = False

    async def finish_first():
        nonlocal nested
        if not nested:
            nested = True
            await update(coordinator, status="done")

    check_with(monkeypatch, finish_first)
    with pytest.raises(GoalIncomplete):
        await update(coordinator, status="done")
    assert goal(coordinator)["status"] == "done"
    assert goal(coordinator)["acceptance_check"]["unmet"] == []


async def test_passing_check_is_stale_after_a_new_task():
    coordinator = await project()
    await update(coordinator, verify="true", acceptance=[VERIFY], status="done")
    coordinator.state = json.loads(json.dumps(coordinator.state))
    await update(coordinator, status="active")
    assert snapshot(coordinator)["acceptance"]["unmet"] == []
    await add(coordinator, "late")
    assert snapshot(coordinator)["acceptance"]["unmet"][0]["code"] == "verification_missing"


@pytest.mark.parametrize("arguments,message", [
    ({"acceptance": [MANUAL, MANUAL]}, "중복"),
    ({"acceptance": [{**MANUAL, "id": "has space"}]}, "id는"),
    ({"acceptance": [{**MANUAL, "description": " "}]}, "설명"),
    ({"acceptance": [{**MANUAL, "kind": "shell"}]}, "kind"),
    ({"acceptance": [{**TASKS, "task_ids": ["unknown"]}]}, "이 목표의 작업"),
    ({"acceptance": [{**MANUAL, "task_ids": ["one"]}]}, "task_ids"),
    ({"acceptance": [{**MANUAL, "id": str(n)} for n in range(21)]}, "최대 20"),
    ({"acceptance": [VERIFY], "evidence": [{"id": "check", "evidence": "trust me"}]}, "manual"),
    ({"acceptance": [MANUAL], "evidence": [{"id": "deploy", "evidence": ""}]}, "근거"),
])
async def test_invalid_input_changes_nothing(arguments, message):
    coordinator = await project()
    before = json.dumps(coordinator.state)
    with pytest.raises(ValueError, match=message):
        await update(coordinator, criteria="Changed", **arguments)
    assert json.dumps(coordinator.state) == before


async def test_items_and_evidence_survive_reload():
    """Uses the real load/save SQL calls against an in-memory row."""
    saved = {}

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def execute(self, query, parameters):
            if query.startswith("INSERT"):
                saved["state"] = parameters[1]
            row = (json.loads(saved["state"]),) if saved else None
            return SimpleNamespace(fetchone=AsyncMock(return_value=row))

    pool = SimpleNamespace(connection=Connection)
    first = ProjectCoordinator("project", pool, AsyncMock(), clean=lambda text: text.replace("hunter2", "***"))
    await first.prepare_turn("Build A", "goal-a", False)
    await update(first, acceptance=[MANUAL, TASKS], evidence=[{"id": "deploy", "evidence": "token hunter2"}])
    assert await refused(first) == [("work", "no_tasks")]

    second = ProjectCoordinator("project", pool, AsyncMock())
    state = (await second.action("state", goal_id="goal-a"))["goal"]
    assert state["acceptance"][0]["evidence"]["text"] == "token ***"
    assert [entry["code"] for entry in state["acceptance_check"]["unmet"]] == ["no_tasks"]


async def test_gate_returns_machine_readable_reasons_and_tool_exposes_fields():
    coordinator = await project()
    registry = GateRegistry()
    session = registry.register("project", AsyncMock())
    session.project = coordinator
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(gate_registry=registry)))
    result = await gate_project(request, ProjectAction(
        action="goal", status="done", acceptance=[MANUAL]), session.token)
    assert result["status"] == "error" and "[deploy]" in result["error"]
    assert result["unmet"][0]["code"] == "evidence_missing"
    # An older client that omits the new fields leaves the items alone.
    await gate_project(request, ProjectAction(action="goal", status="blocked"), session.token)
    assert len(goal(coordinator)["acceptance"]) == 1

    tool = next(tool for tool in delegate.PROJECT_TOOLS if tool["name"] == "update_goal")
    assert {"acceptance", "evidence"} <= set(tool["inputSchema"]["properties"])
    assert "acceptance" not in tool["inputSchema"]["required"]


async def test_long_goal_does_not_hide_unmet_reasons():
    coordinator = await project()
    items = [{**MANUAL, "id": f"item-{n}", "description": "가" * 300} for n in range(20)]
    await update(coordinator, criteria="가" * 5000, acceptance=items)
    state = snapshot(coordinator)
    assert len(state["acceptance"]["unmet"]) == 20
    assert state["goals"][-1]["acceptance"] == {"met": 0, "total": 20}
