"""Limited subdelegation: the lead's opt-in, and every door that stays shut without it.

The child's model call is the read-only runtime with `run` replaced by a
coroutine the test drives, so the whole feature is exercised end to end — the
real gate, the real coordinator, the real routing ceiling, the real grant —
with no provider, no database and no second agent.
"""
import asyncio
import json
import time
from copy import deepcopy
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from pydantic import SecretStr

from apps.server.app import gate, subdelegation, websocket
from packages.adapters.base import AdapterEvent
from apps.server.tests.test_agent_profiles import LADDER, Project
from packages.mcp.servers import delegate, subdelegate
from packages.mcp.servers.repo_reader import Reader, call
from packages.governance.subagent_scope import Scope
from apps.server.tests.test_delegation import _git
from apps.server.tests.test_read_only_agents import provider, response, message, tool_call as api_tool
from packages.orchestrator.project import ProjectCoordinator
from packages.mcp.wiring import resolve_for_role
from packages.orchestrator.routing import load_routing_table
from packages.observability.limits import UsageTracker

# The worker ladder's codex rung: the only CLI the read-only child may route
# through, at the lowest tier so it is always at or below the parent.
CODEX = {"agent": "codex", "model": "model-codex", "tier": "Low"}
CHILD = {
    "title": "호출 추적",
    "prompt": "Trace who calls this function and cite the commits as evidence.",
    "profile": "researcher",
}


def _rules(tmp_path, monkeypatch):
    path = tmp_path / "routing.yaml"
    path.write_text(yaml.safe_dump({"lead": [*LADDER, CODEX]}), encoding="utf-8")
    monkeypatch.setenv("ANA_ROUTING_RULES", str(path))


async def post(project, path, body, token=None):
    """One gate call as whoever `token` names: the lead, or one worker."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=project.app), base_url="http://ana"
    ) as client:
        return await client.post(
            path, json=body, headers={"x-ana-gate-token": token or project.session.token}
        )


async def tool_call(project, token):
    response = await post(project, "/gate/tool-call", {
        "tool_name": "mcp__subdelegate__subdelegate",
        "tool_input": {"prompt": "Trace it"},
        "cli_session_id": "s1",
        "role": "worker",
    }, token)
    assert response.status_code == 200, response.text
    return response.json()


def worker_gates(project):
    """The one routed worker this harness is running, if it still exists."""
    return project.app.state.gate_registry.workers


def only_worker(project):
    gates = list(worker_gates(project).values())
    assert len(gates) == 1, gates
    return gates[0]


async def children_of(project, parent_id):
    return [task for task in project.coordinator.state["tasks"].values()
            if task.get("parent_task_id") == parent_id]


@pytest.fixture
async def sub(tmp_path, monkeypatch):
    """A real project runtime with one held worker and a controlled child run."""
    _rules(tmp_path, monkeypatch)
    # Both CLIs are configured; only Claude is *built* by this harness, so a
    # codex rung reached by failover would build a real adapter.
    monkeypatch.setattr("packages.orchestrator.routing.allowed_agents",
                        lambda: {"claude", "codex"})
    monkeypatch.setattr(gate, "load_secrets", AsyncMock(return_value=[]))
    monkeypatch.setattr(gate.audit, "record_event", AsyncMock())

    provider(monkeypatch, lambda _: pytest.fail("unexpected provider call"))
    running = Project(tmp_path, monkeypatch)
    monkeypatch.setattr(websocket, "build_codex_adapter", websocket.build_adapter)
    for builder in ("build_kimi_adapter", "build_cursor_adapter", "build_opencode_adapter", "build_ai_route_adapter"):
        monkeypatch.setattr(websocket, builder, lambda *a, **k: pytest.fail("unexpected CLI build"))
    await running.start()
    await running.coordinator.prepare_turn("Build it", "goal", False)
    # What `delegate_worker` checks before it accepts the lead's opt-in.
    running.coordinator.subdelegation.credential = SecretStr("sk-ana-test")
    yield running
    if running.hold is not None:
        running.hold.set()
    await running.runner.close()


async def held_parent(sub, **arguments):
    """A running worker the lead may or may not have opted in."""
    sub.hold = asyncio.Event()
    assigned = await sub.run_task(title="리팩터", prompt="Split the module", branch="feat/sub-parent",
                                  **arguments)
    assert assigned["status"] == "running", assigned
    await asyncio.wait_for(sub.started.wait(), 10)
    return assigned


def controlled_run(runs, started=None, release=None, cancelled=None):
    """A child run the test drives instead of a model."""
    async def run(title, prompt, **kwargs):
        runs.append({"title": title, "prompt": prompt, **kwargs})
        if started is not None:
            started.set()
        try:
            if release is not None:
                await release.wait()
        except asyncio.CancelledError:
            if cancelled is not None:
                cancelled.append(True)
            raise
        return {"status": "done", "output": "호출부는 a.py:12 이다."}
    return run


async def drain(project):
    """Wait for the child finishers this test's requests started."""
    slots = list(project.app.state.gate_registry.child_runs)
    if slots:
        await asyncio.wait_for(asyncio.gather(*slots, return_exceptions=True), 10)


async def release_parent(sub):
    if sub.hold is not None:
        sub.hold.set()
    await asyncio.gather(*list(sub.session.active_delegations), return_exceptions=True)


@pytest.fixture
def metered_sub(sub, monkeypatch):
    """Keep the real parent stream, child runtime and isolated SQLite ledger."""
    tracker = UsageTracker()
    monkeypatch.setattr(sub.app.state, "usage_tracker", tracker)
    monkeypatch.setattr(sub.coordinator.subdelegation, "usage_tracker", tracker)
    builder = websocket.build_adapter

    def build(token, **kwargs):
        adapter = builder(token, **kwargs)
        stream = adapter.run_stream
        adapter.model = kwargs.get("model")

        async def run(prompt, session_id=None):
            # The result repeats these five tokens; accounting must count once.
            yield AdapterEvent(type="usage", usage={"total_tokens": 5}, cost_usd=0.01)
            async for event in stream(prompt, session_id=session_id):
                yield event

        adapter.run_stream = run
        return adapter

    monkeypatch.setattr(websocket, "build_adapter", build)
    monkeypatch.setattr(websocket, "build_codex_adapter", build)
    return sub


async def test_parent_and_child_are_metered_once_with_server_bound_scope(metered_sub, monkeypatch):
    sub = metered_sub
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert "Use the pinned commit or a full ancestor commit id" in body["instructions"]
        if len(calls) == 1:
            return response(api_tool("list_files"))
        assert "uncommitted.txt" not in body["input"][-1]["output"]
        return response(message("Pinned findings"))

    provider(monkeypatch, handler)
    assigned = await held_parent(sub, allow_subdelegation=True)
    parent = sub.task(assigned)
    (Path(parent["workspace_path"]) / "uncommitted.txt").write_text("private draft")
    worker = only_worker(sub)
    child_id = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()["task_id"]
    await drain(sub)
    for _ in range(2):
        polled = (await post(sub, "/gate/subdelegate", {"task_id": child_id}, worker.token)).json()
        assert polled["status"] == "done" and polled["output"] == "Pinned findings"
        assert polled["read_only_head"] == parent["worker_base_commit"]
    await release_parent(sub)

    tracker = sub.app.state.usage_tracker
    runs = tracker.accounting.report()["runs"]
    assert len(runs) == 2 and len(calls) == 2
    parent_run, = [run for run in runs if run["kind"] == "worker"]
    child_run, = [run for run in runs if run["kind"] == "read_only"]
    assert (parent_run["agent"], parent_run["task_id"], parent_run["workspace_id"], parent_run["model"]) == (
        "claude", f"routed:{parent['id']}", "project", sub.calls[0]["model"],
    )
    assert (parent_run["tokens"], parent_run["usd"], parent_run["state"], parent_run["tokens_complete"]) == (5, 0.01, "done", 1)
    assert (child_run["agent"], child_run["task_id"], child_run["workspace_id"], child_run["model"]) == (
        "codex", child_id, parent["workspace_id"], CODEX["model"],
    )
    assert (child_run["tokens"], child_run["usd"], child_run["state"], child_run["tokens_complete"], child_run["usd_complete"]) == (
        36, None, "done", 1, 0,
    )
    assert len(tracker._samples["claude"]) == len(tracker._samples["codex"]) == 1


@pytest.mark.parametrize("axis", ["tokens", "usd"])
async def test_exhausted_child_budget_prevents_provider_and_reservation(metered_sub, axis):
    sub = metered_sub
    tracker = sub.app.state.usage_tracker
    tracker.accounting.record("codex", 20, 0.1, now=time.time(), event_id="prior")
    tracker.accounting.set_budget("codex", tokens=20 if axis == "tokens" else None,
                                  usd=0.1 if axis == "usd" else None)
    # The default mocked provider fails the test if it is reached.
    await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    answer = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()
    await drain(sub)
    result = (await post(sub, "/gate/subdelegate", {"task_id": answer["task_id"]}, worker.token)).json()
    assert result["status"] == "error" and "예산에 도달" in result["error"]
    codex_runs = [run for run in tracker.accounting.report()["runs"] if run["agent"] == "codex"]
    assert len(codex_runs) == 1 and codex_runs[0]["id"] == "prior"
    assert tracker.accounting.report()["agents"]["codex"]["active_runs"] == 0
    assert worker.subdelegation.valid()
    await release_parent(sub)


@pytest.mark.parametrize("usage,subtotal", [(None, None), ({"input_tokens": 7}, 7), ({"total_tokens": 18}, 18)])
async def test_parent_cancellation_releases_both_reservations_and_keeps_partial_reports(
    metered_sub, monkeypatch, usage, subtotal,
):
    sub = metered_sub
    tracker = sub.app.state.usage_tracker
    tracker.accounting.set_budget("codex", tokens=1000, usd=None)
    started, cancelled = asyncio.Event(), asyncio.Event()
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"status": "completed", "usage": usage,
                                             "output": [api_tool("list_files")]})
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    provider(monkeypatch, handler)
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    child_id = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()["task_id"]
    await asyncio.wait_for(started.wait(), 5)
    await post(sub, "/gate/project", {"action": "control", "task_id": assigned["task_id"], "operation": "cancel"})
    await asyncio.wait_for(asyncio.gather(sub.coordinator.manager.by_id[assigned["task_id"]],
                                          return_exceptions=True), 5)
    await release_parent(sub)
    await drain(sub)
    assert cancelled.is_set() and not worker.subdelegation.valid()
    assert sub.coordinator.state["tasks"][child_id]["status"] == "cancelled"
    report = tracker.accounting.report()
    assert len(report["runs"]) == 2 and calls == 2
    parent_run, = [run for run in report["runs"] if run["kind"] == "worker"]
    child_run, = [run for run in report["runs"] if run["kind"] == "read_only"]
    assert parent_run["state"] == child_run["state"] == "interrupted"
    assert parent_run["tokens"] == 5 and child_run["tokens"] == subtotal
    assert child_run["task_id"] == child_id and child_run["workspace_id"] == sub.task(assigned)["workspace_id"]
    assert child_run["tokens_complete"] == child_run["usd_complete"] == 0 and child_run["usd"] is None
    assert report["agents"]["claude"]["active_runs"] == report["agents"]["codex"]["active_runs"] == 0
    assert "부분 보고" in report["agents"]["codex"]["blocked_reason"]
    assert len(tracker._samples["codex"]) == len(tracker._samples["claude"]) == 1

    # Acknowledgment clears uncertainty, and a real subsequent child can run.
    assert tracker.accounting.acknowledge_incomplete("codex") == 1
    provider(monkeypatch, lambda _: response(message("After acknowledgment")))
    sub.started.clear()
    sub.hold = asyncio.Event()
    await sub.run_task(title="다시 조사", prompt="Retry", branch="feat/retry-parent", allow_subdelegation=True)
    await asyncio.wait_for(sub.started.wait(), 5)
    worker = only_worker(sub)
    retried = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()["task_id"]
    await drain(sub)
    result = (await post(sub, "/gate/subdelegate", {"task_id": retried}, worker.token)).json()
    assert result["status"] == "done"
    assert tracker.accounting.report()["agents"]["codex"]["active_runs"] == 0
    await release_parent(sub)


async def test_budgeted_codex_parent_refuses_same_agent_child_without_waiting(metered_sub, tmp_path, monkeypatch):
    sub = metered_sub
    path = tmp_path / "same-agent.yaml"
    path.write_text(yaml.safe_dump({"lead": [CODEX]}))
    monkeypatch.setenv("ANA_ROUTING_RULES", str(path))
    tracker = sub.app.state.usage_tracker
    tracker.accounting.set_budget("codex", tokens=1000, usd=None)
    assigned = await held_parent(sub, tier="Low", allow_subdelegation=True)
    worker = only_worker(sub)
    assert tracker.accounting.report()["agents"]["codex"]["active_runs"] == 1
    child_id = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()["task_id"]
    await drain(sub)
    result = (await post(sub, "/gate/subdelegate", {"task_id": child_id}, worker.token)).json()
    assert result["status"] == "error" and "다른 실행이 진행 중" in result["error"]
    report = tracker.accounting.report()
    assert len(report["runs"]) == 1 and report["runs"][0]["task_id"] == f"routed:{assigned['task_id']}"
    assert worker.subdelegation.valid() and sub.coordinator.manager.running == 1
    await release_parent(sub)
    report = tracker.accounting.report()
    assert report["agents"]["codex"]["active_runs"] == 0
    assert report["agents"]["codex"]["blocked_reason"] is None


async def test_without_the_opt_in_every_subdelegation_door_is_shut(sub):
    assigned = await held_parent(sub)
    worker = only_worker(sub)

    # The tool is not configured for this task at all.
    servers, skipped = resolve_for_role("worker", env={}, check_command=False)
    assert "subdelegate" not in {server.name for server in servers}
    assert "subdelegate" in {skipped_server.name for skipped_server in skipped}

    # A request is refused before anything is read or started.
    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert answer.status_code == 403

    # So is the tool call itself, even from a resumed or stale MCP config.
    decision = await tool_call(sub, worker.token)
    assert decision["decision"] == "deny"
    assert decision["rule_id"] == "subdelegation-disabled"

    # And a worker cannot opt itself in through the lead's endpoint.
    answer = await post(sub, "/gate/delegate", {
        "title": "작업", "prompt": "Do it", "branch": "feat/self-grant",
        "allow_subdelegation": True,
    }, worker.token)
    assert answer.status_code == 403

    assert not await children_of(sub, assigned["task_id"])
    await release_parent(sub)
    assert (await sub.finish(assigned))["status"] == "done"


async def test_a_worker_token_still_resolves_to_its_conversation(sub):
    """Every hook the worker's CLI makes must reach its own conversation.

    The worker holds a per-worker token so a grant can be tied to one worker;
    resolving it back to the conversation is what keeps approvals, questions
    and the scope check working exactly as they did before."""
    await held_parent(sub)
    worker = only_worker(sub)
    registry = sub.app.state.gate_registry

    assert registry.get(worker.token) is sub.session
    # Revoking one worker leaves the conversation, and its other workers, alone.
    registry.revoke_worker(worker.token)
    assert registry.get(worker.token) is None
    await release_parent(sub)


async def test_the_opt_in_grants_one_pinned_child_scoped_to_its_parent(sub, monkeypatch):
    runs, started, release = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(subdelegation.read_only, "run",
                        controlled_run(runs, started=started, release=release))

    assigned = await held_parent(sub, allow_subdelegation=True)
    parent = sub.task(assigned)
    worker = only_worker(sub)

    # Only this task's environment carries the server, and with this worker's
    # own token.
    servers, _ = resolve_for_role("worker", env={
        "ANA_GATE_TOKEN": worker.token, "ANA_SUBDELEGATION": "on",
    }, check_command=False)
    granted = next(server for server in servers if server.name == "subdelegate")
    assert granted.env["ANA_GATE_TOKEN"] == worker.token
    assert (await tool_call(sub, worker.token))["decision"] == "allow"

    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "running"
    child_id = answer.json()["task_id"]

    # The same request is the same child, not a second one.
    again = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert again.json()["task_id"] == child_id
    await asyncio.wait_for(started.wait(), 10)
    assert len(runs) == 1

    child = sub.coordinator.state["tasks"][child_id]
    assert child["parent_task_id"] == parent["id"]
    assert child["parent_workspace_id"] == parent["workspace_id"]
    assert child["goal_id"] == parent["goal_id"]
    assert (child["depth"], child["read_only"], child["tier_source"]) == (2, True, "subdelegation")

    run, = runs
    tiers = load_routing_table().tiers
    assert run["route"].agent == "codex"
    assert tiers.index(run["route"].tier) <= tiers.index(parent["tier"])
    # The read is pinned to the parent's checkout, ancestry only: no branch,
    # no shell, no reach past the commit the parent is working from.
    assert run["pinned_reader"].ancestry_only is True
    assert run["pinned_reader"].root == parent["workspace_path"]
    assert run["control"] is None
    assert run["workspace_id"] == parent["workspace_id"]
    assert run["task_id"] == child_id != parent["id"]

    release.set()
    await drain(sub)
    polled = await post(sub, "/gate/subdelegate", {"task_id": child_id}, worker.token)
    assert polled.json()["status"] == "done"
    assert "a.py:12" in polled.json()["output"]

    await release_parent(sub)


async def test_a_child_cannot_exceed_the_parents_tier_or_lineage(sub, monkeypatch):
    monkeypatch.setattr(subdelegation.read_only, "run", controlled_run([]))
    assigned = await held_parent(sub, allow_subdelegation=True)
    parent = sub.task(assigned)
    worker = only_worker(sub)

    # A tier above the parent's own, and a profile whose default is above it.
    for body in ({**CHILD, "tier": "Extra"},):
        answer = await post(sub, "/gate/subdelegate", body, worker.token)
        assert answer.json()["status"] == "error"
        assert "이하" in answer.json()["error"]
    assert not await children_of(sub, parent["id"])

    # An id that belongs to no child of this parent.
    answer = await post(sub, "/gate/subdelegate", {"task_id": "f" * 64}, worker.token)
    assert answer.json()["status"] == "error"
    assert "조사 ID" in answer.json()["error"]

    # Records another parent, or an older revision, own are not this worker's
    # to read — even though they sit in the same state document.
    goal_id = sub.coordinator.current_goal
    for task_id, lineage in (
        ("a" * 64, {"parent_task_id": "someone-else", "parent_revision": 1}),
        ("b" * 64, {"parent_task_id": parent["id"], "parent_revision": 99}),
    ):
        sub.coordinator.register_task(
            task_id, "남의 조사", "read it", goal_id, [], 0, read_only=True,
            lineage={**lineage, "parent_workspace_id": parent["workspace_id"],
                     "parent_goal_revision": 1, "depth": 2},
        )
        answer = await post(sub, "/gate/subdelegate", {"task_id": task_id}, worker.token)
        assert answer.json()["status"] == "error"
        assert "조사 ID" in answer.json()["error"]

    # Revising the parent's requirements ends its grant: every later request
    # is refused rather than answered from a run that no longer applies.
    answer = await post(sub, "/gate/project", {
        "action": "control", "task_id": parent["id"], "operation": "update",
        "instruction": "Changed requirements",
    })
    assert answer.json()["status"] == "ok"
    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert answer.status_code == 403

    await release_parent(sub)


async def test_children_are_bounded_by_total_and_by_running_slots(sub, monkeypatch):
    monkeypatch.setattr(subdelegation.read_only, "run", controlled_run([]))
    assigned = await held_parent(sub, allow_subdelegation=True)
    parent = sub.task(assigned)
    worker = only_worker(sub)
    assert (subdelegation.MAX_CHILDREN, subdelegation.MAX_ACTIVE_CHILDREN) == (2, 2)

    # Children running for other parents hold the shared slots: this worker
    # waits instead of starting a third one anywhere.
    busy = [asyncio.get_running_loop().create_future() for _ in range(2)]
    sub.app.state.gate_registry.child_runs.update(busy)
    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert answer.json()["status"] == "error"
    assert "슬롯" in answer.json()["error"]
    sub.app.state.gate_registry.child_runs.difference_update(busy)
    for future in busy:
        future.cancel()
    assert not await children_of(sub, parent["id"])

    # With the slots free the bound is the total number of children this one
    # parent may ever have, retries included.
    started = []
    for prompt in ("Trace A", "Trace B"):
        answer = await post(sub, "/gate/subdelegate", {**CHILD, "prompt": prompt}, worker.token)
        assert answer.json()["status"] == "running"
        started.append(answer.json()["task_id"])
        await drain(sub)
    answer = await post(sub, "/gate/subdelegate", {**CHILD, "prompt": "Trace C"}, worker.token)
    assert answer.json()["status"] == "error"
    assert "한도" in answer.json()["error"]
    assert [task["id"] for task in await children_of(sub, parent["id"])] == started

    await release_parent(sub)


async def test_cancelling_the_parent_cancels_and_hides_its_children(sub, monkeypatch):
    started, release, cancelled = asyncio.Event(), asyncio.Event(), []
    monkeypatch.setattr(subdelegation.read_only, "run",
                        controlled_run([], started=started, release=release, cancelled=cancelled))
    assigned = await held_parent(sub, allow_subdelegation=True)
    parent = sub.task(assigned)
    worker = only_worker(sub)

    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    child_id = answer.json()["task_id"]
    await asyncio.wait_for(started.wait(), 10)

    answer = await post(sub, "/gate/project", {
        "action": "control", "task_id": parent["id"], "operation": "cancel",
    })
    assert answer.json()["status"] == "ok"
    await drain(sub)

    # The child did not keep running after its parent was cancelled, and the
    # record it left behind says so rather than reporting a stale result.
    assert cancelled == [True]
    assert sub.coordinator.state["tasks"][child_id]["status"] == "cancelled"
    answer = await post(sub, "/gate/subdelegate", {"task_id": child_id}, worker.token)
    assert answer.status_code == 403
    decision = await tool_call(sub, worker.token) if worker.token in worker_gates(sub) else None
    if decision is not None:
        assert decision["rule_id"] == "subdelegation-disabled"

    if sub.hold is not None:
        sub.hold.set()
    await asyncio.gather(*list(sub.session.active_delegations), return_exceptions=True)


def test_the_subdelegate_server_offers_one_validated_tool():
    listed = subdelegate.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert [tool["name"] for tool in listed["result"]["tools"]] == ["subdelegate"]
    assert listed["result"]["tools"][0]["inputSchema"]["properties"]["profile"]["enum"]

    # Both refusals happen before any HTTP call: nothing may be started by a
    # request the server itself would not accept.
    for arguments in ({"title": "호출 추적", "prompt": "Trace it"},
                      {"title": "", "prompt": "", "profile": "researcher"}):
        refused = subdelegate._call(arguments)
        assert refused["isError"]
        assert "nothing was started" in refused["content"][0]["text"]

    unknown = subdelegate.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                  "params": {"name": "delegate"}})
    assert "error" in unknown


async def test_identity_is_bound_to_worker_token_and_control_is_denied(sub, monkeypatch):
    await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    registry = sub.app.state.gate_registry
    sibling = registry.register_worker(sub.session, "routed:other", "/other", Scope())
    for token in (sub.session.token, sibling.token, "unknown"):
        assert (await post(sub, "/gate/subdelegate", CHILD, token)).status_code == 403

    # A worker claiming the lead's role cannot get lead-only MCP tools or
    # create arbitrary native children. Neither can it widen its own scope.
    worker.scope = Scope(mode="read")
    for tool, data in (("mcp__delegate__run_task", {}), ("Agent", {}),
                       ("Write", {"file_path": worker.workspace + "/a.py"})):
        result = await post(sub, "/gate/tool-call", {
            "tool_name": tool, "tool_input": data, "role": "lead",
            "agent_id": "routed:other", "scope_mode": "write",
        }, worker.token)
        assert result.json()["decision"] == "deny", result.text
    for path, body in (("/gate/project", {"action": "state"}),
                       ("/gate/subagent", {"event": "SubagentStop", "agent_id": "routed:other"}),
                       ("/gate/schedules", {"name": "later", "cron": "* * * * *", "prompt": "run"}),
                       ("/gate/branches", {"name": "escape", "branch": "feat/escape"})):
        assert (await post(sub, path, body, worker.token)).status_code == 403
    registry.revoke_worker(sibling.token)
    await release_parent(sub)


@pytest.mark.parametrize("bad", [
    {"workspace_id": "elsewhere"}, {"goal_id": "elsewhere"}, {"parent_task_id": "other"},
    {"revision": 2}, {"depth": 3}, {"read_only": False}, {"tools": ["shell"]},
    {"title": "x" * 121}, {"prompt": "x" * 20_001}, {"tier": "x" * 65},
])
async def test_extra_identity_permissions_and_oversized_input_are_rejected(sub, bad):
    assigned = await held_parent(sub, allow_subdelegation=True)
    answer = await post(sub, "/gate/subdelegate", {**CHILD, **bad}, only_worker(sub).token)
    assert answer.status_code == 422
    assert not await children_of(sub, assigned["task_id"])
    await release_parent(sub)


async def test_invalid_requests_and_routes_start_nothing(sub, monkeypatch):
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    for bad in ({"title": ""}, {"prompt": " "}, {"profile": "backend"}, {"profile": "unknown"},
                {"tier": "unknown"}, {"tier": "Extra"}):
        answer = await post(sub, "/gate/subdelegate", {**CHILD, **bad}, worker.token)
        assert answer.json()["status"] == "error", answer.text
    monkeypatch.setattr("packages.orchestrator.routing.allowed_agents", lambda: {"claude"})
    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert answer.json()["status"] == "error"
    assert not await children_of(sub, assigned["task_id"])
    await release_parent(sub)


@pytest.mark.parametrize("mode", ["read_only", "no_key", "mcp_off", "gate_off", "unsupported", "no_child_route"])
async def test_unsupported_opt_in_fails_before_creating_a_branch(sub, monkeypatch, mode):
    body = {"title": "쓰기", "prompt": "Build it", "branch": "feat/unsupported", "allow_subdelegation": True}
    if mode == "read_only":
        body.update(read_only=True, profile="researcher", branch="")
    elif mode == "no_key":
        sub.coordinator.subdelegation.credential = None
    elif mode == "mcp_off":
        monkeypatch.setenv("ANA_MCP", "off")
    elif mode == "gate_off":
        monkeypatch.setenv("ANA_GOVERNANCE", "off")
    elif mode == "unsupported":
        monkeypatch.setattr("packages.orchestrator.routing.allowed_agents", lambda: {"cursor"})
    elif mode == "no_child_route":
        monkeypatch.setattr("packages.orchestrator.routing.allowed_agents", lambda: {"claude"})
    answer = await post(sub, "/gate/delegate", body)
    assert answer.json()["status"] == "error", answer.text
    assert not sub.coordinator.state["tasks"] and not sub.branches


async def test_concurrent_requests_reserve_once_and_refuse_another_active_child(sub, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    runs = []
    monkeypatch.setattr(subdelegation.read_only, "run", controlled_run(runs, started, release))
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    answers = await asyncio.gather(*(post(sub, "/gate/subdelegate", CHILD, worker.token) for _ in range(6)))
    assert len({answer.json()["task_id"] for answer in answers}) == 1
    await asyncio.wait_for(started.wait(), 5)
    assert len(runs) == len(await children_of(sub, assigned["task_id"])) == 1
    answer = await post(sub, "/gate/subdelegate", {**CHILD, "prompt": "Different"}, worker.token)
    assert answer.json()["status"] == "error"
    assert "진행 중" in answer.json()["error"]
    release.set()
    await drain(sub)
    await release_parent(sub)


async def test_rebinding_a_retry_keeps_total_count_and_does_not_reuse_stale_results(sub, monkeypatch):
    monkeypatch.setattr(subdelegation.read_only, "run", controlled_run([]))
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    first = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    await drain(sub)
    old = worker.subdelegation
    await old.close()
    # The next route/verification retry of the same parent creates a new grant.
    worker.subdelegation = subdelegation.ParentRun(
        old.service, worker, sub.task(assigned), old.tier, old.checkout, old.origin_client_id,
    )
    answer = await post(sub, "/gate/subdelegate", {"task_id": first.json()["task_id"]}, worker.token)
    assert answer.json()["status"] == "error"
    second = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert second.json()["task_id"] != first.json()["task_id"]
    await drain(sub)
    third = await post(sub, "/gate/subdelegate", {**CHILD, "prompt": "A third"}, worker.token)
    assert "한도" in third.json()["error"]
    assert len(await children_of(sub, assigned["task_id"])) == 2
    await release_parent(sub)


@pytest.mark.parametrize("stop", ["parent_done", "revision", "goal_revision", "goal_blocked", "close", "terminate", "unregister"])
async def test_parent_lifecycle_stops_the_underlying_request_and_discards_late_output(sub, monkeypatch, stop):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(request):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            # Even a provider finishing at the same time as cancellation
            # cannot turn the cancelled child's report into a success.
            return response(message("STALE RESULT"))

    provider(monkeypatch, handler)
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    child_id = answer.json()["task_id"]
    await asyncio.wait_for(started.wait(), 5)
    if stop == "parent_done":
        await release_parent(sub)
    elif stop == "revision":
        await post(sub, "/gate/project", {"action": "control", "task_id": assigned["task_id"],
                                          "operation": "update", "instruction": "Changed"})
    elif stop == "goal_revision":
        await post(sub, "/gate/project", {"action": "goal", "goal_id": "goal", "criteria": "New criteria"})
    elif stop == "goal_blocked":
        await post(sub, "/gate/project", {"action": "goal", "goal_id": "goal", "status": "blocked"})
    elif stop == "close":
        await sub.runner.close()
    elif stop == "terminate":
        adapter = next(adapter for key, adapter in sub.runner.adapters.items() if key.startswith("worker/"))
        await adapter.terminate()
    elif stop == "unregister":
        sub.app.state.gate_registry.unregister(sub.session.token)
    await drain(sub)
    assert cancelled.is_set()
    child = sub.coordinator.state["tasks"][child_id]
    assert child["status"] == "cancelled" and not child.get("output")
    assert not worker.subdelegation.valid()
    assert (await post(sub, "/gate/subdelegate", {"task_id": child_id}, worker.token)).status_code == 403
    await release_parent(sub)


@pytest.mark.parametrize("timeout", ["idle", "wall"])
async def test_watchdog_cancels_children_before_parent_failover(sub, monkeypatch, timeout):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(request):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    provider(monkeypatch, handler)
    # Enable only after the child reaches the mocked provider, making the
    # watchdog test independent of checkout speed and scheduling jitter.
    monkeypatch.setenv("ANA_SUBAGENT_IDLE_TIMEOUT_SECONDS", "1" if timeout == "idle" else "0")
    monkeypatch.setenv("ANA_SUBAGENT_TIMEOUT_SECONDS", "0" if timeout == "idle" else "0.5")
    monkeypatch.setattr(sub.session.activity, "idle_seconds", lambda key: 2 if started.is_set() else 0)
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    child = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()["task_id"]
    await asyncio.wait_for(started.wait(), 5)
    await asyncio.wait_for(cancelled.wait(), 5)
    # Stop failover as soon as the watchdog has cancelled the held first run.
    await post(sub, "/gate/project", {"action": "control", "task_id": assigned["task_id"], "operation": "cancel"})
    await drain(sub)
    assert sub.coordinator.state["tasks"][child]["status"] == "cancelled"
    assert sub.app.state.gate_registry.get(worker.token) is None
    await release_parent(sub)


async def test_child_uses_real_read_only_tool_allowlist_and_independent_slots(sub, monkeypatch):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["store"] is False
        assert {tool["name"] for tool in body["tools"]} == {"list_files", "read_file", "search", "history", "diff"}
        if len(requests) == 1:
            return response(api_tool("shell", command="touch NEVER"))
        assert "Refused: unknown tool" in body["input"][-1]["output"]
        return response(message("Safe findings"))

    provider(monkeypatch, handler)
    sub.coordinator.manager.capacity = 1
    assigned = await held_parent(sub, allow_subdelegation=True)
    assert sub.coordinator.manager.running == sub.coordinator.manager.capacity
    worker = only_worker(sub)
    child_id = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()["task_id"]
    await drain(sub)
    result = (await post(sub, "/gate/subdelegate", {"task_id": child_id}, worker.token)).json()
    assert result["status"] == "done" and result["output"] == "Safe findings"
    assert sub.coordinator.state["tasks"][child_id]["parent_task_id"] == assigned["task_id"]
    assert len(sub.branches) == 1  # Only the parent's branch exists.
    assert sub.coordinator.manager.running == 1  # No waiting on the occupied parent slot.
    await release_parent(sub)


async def test_reader_restricts_git_reads_to_the_parent_snapshot(sub):
    repo = sub.repo
    pinned = _git("rev-parse", "HEAD", cwd=repo)
    (repo / "newer.txt").write_text("A newer commit")
    _git("add", "newer.txt", cwd=repo)
    _git("commit", "-m", "newer", cwd=repo)
    newer = _git("rev-parse", "HEAD", cwd=repo)
    reader = Reader(str(repo), pinned, ancestry_only=True)
    for arguments in ({"revision": newer}, {"revision": "main"}, {"revision": "HEAD~1"}):
        assert (await call(reader, "list_files", arguments)).startswith("Refused:")
    assert "newer.txt" not in await call(reader, "list_files", {"revision": "HEAD"})
    assert "newer.txt" not in await call(reader, "list_files", {"revision": pinned})
    newer_reader = Reader(str(repo), newer, ancestry_only=True)
    assert "newer.txt" not in await call(newer_reader, "list_files", {"revision": pinned})


async def test_restart_interrupts_children_without_scheduling_them_for_recovery(sub):
    assigned = await held_parent(sub, allow_subdelegation=True)
    old_worker = only_worker(sub)
    # Capture an in-flight durable record as if the server had been killed.
    parent = sub.task(assigned)
    sub.coordinator.register_task("child", "조사", "Trace it", "goal", [], 0, read_only=True,
                                  lineage={"parent_task_id": parent["id"], "parent_revision": 1, "depth": 2})
    state = deepcopy(sub.coordinator.state)

    @asynccontextmanager
    async def connection():
        conn = AsyncMock()
        cursor = AsyncMock()
        cursor.fetchone.return_value = (state,)
        conn.execute.return_value = cursor
        yield conn

    submit = AsyncMock()
    restored = ProjectCoordinator("project", SimpleNamespace(connection=connection), submit)
    await sub.runner.close()
    await restored.load()
    assert restored.state["tasks"]["child"]["status"] == "interrupted"
    assert restored.state["tasks"][parent["id"]]["status"] == "interrupted"
    assert [call.args[2]["id"] for call in submit.await_args_list] == [parent["id"]]
    assert sub.app.state.gate_registry.get(old_worker.token) is None


def test_mcp_requires_an_explicit_boolean_opt_in():
    result = delegate._call({"title": "쓰기", "prompt": "Build", "branch": "feat/task", "allow_subdelegation": "false"})
    assert result["isError"] and "boolean" in result["content"][0]["text"]


@pytest.mark.parametrize("enabled", [False, True])
async def test_actual_worker_environment_overrides_ambient_grants(sub, monkeypatch, enabled):
    # Even a stale ambient flag cannot configure the tool for an ordinary task.
    monkeypatch.setenv("ANA_SUBDELEGATION", "on")
    builder = websocket.build_adapter
    seen = []

    def build(token, **kwargs):
        seen.append((token, kwargs))
        adapter = builder(token, **kwargs)
        adapter.system_prompt = "Base worker instructions"
        return adapter

    monkeypatch.setattr(websocket, "build_adapter", build)
    await held_parent(sub, allow_subdelegation=enabled)
    worker = only_worker(sub)
    token, options = seen[0]
    assert token == worker.token and token != sub.session.token
    assert options["extra_env"]["ANA_SUBDELEGATION"] == ("on" if enabled else "off")
    adapter = next(adapter for key, adapter in sub.runner.adapters.items() if key.startswith("worker/"))
    assert ("[SUBDELEGATION GRANT]" in adapter.system_prompt) is enabled
    await release_parent(sub)


@pytest.mark.parametrize("change", [{"read_only": True}, {"parent_task_id": "parent"}])
async def test_a_read_only_or_nested_task_cannot_gain_a_grant(sub, change):
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    grant = worker.subdelegation
    worker.subdelegation = None
    parent = {**sub.task(assigned), **change}
    grant.service.bind(worker, parent, SimpleNamespace(agent="claude", tier="Medium"), grant.checkout, "")
    assert worker.subdelegation is None
    assert (await post(sub, "/gate/subdelegate", CHILD, worker.token)).status_code == 403
    await release_parent(sub)


async def test_repeated_cancellation_drains_child_cleanup_before_parent_exits(sub, monkeypatch):
    started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def run(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()

    monkeypatch.setattr(subdelegation.read_only, "run", run)
    assigned = await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    child_id = (await post(sub, "/gate/subdelegate", CHILD, worker.token)).json()["task_id"]
    await asyncio.wait_for(started.wait(), 5)
    parent = sub.coordinator.manager.by_id[assigned["task_id"]]
    parent.cancel()
    await asyncio.wait_for(cleaning.wait(), 5)
    parent.cancel()
    await asyncio.sleep(0)
    assert not parent.done() and not worker.subdelegation.completion.done()
    release.set()
    await asyncio.wait_for(asyncio.gather(parent, return_exceptions=True), 5)
    assert worker.subdelegation.completion.done()
    assert sub.coordinator.state["tasks"][child_id]["status"] == "cancelled"
    await release_parent(sub)


async def test_real_parent_grants_share_child_capacity_and_isolate_findings(sub, monkeypatch):
    release = asyncio.Event()
    monkeypatch.setattr(subdelegation.read_only, "run", controlled_run([], release=release))
    assigned = [await held_parent(sub, allow_subdelegation=True)]
    sub.coordinator.manager.capacity = 3
    for index in (2, 3):
        sub.started.clear()
        assigned.append(await sub.run_task(title=f"부모 {index}", prompt=f"Build {index}",
                                           branch=f"feat/parent-{index}", allow_subdelegation=True))
        await asyncio.wait_for(sub.started.wait(), 5)
    tokens = {worker.agent_id.removeprefix("routed:"): worker.token for worker in worker_gates(sub).values()}
    answers = await asyncio.gather(*(post(sub, "/gate/subdelegate", CHILD, tokens[parent["task_id"]])
                                     for parent in assigned))
    assert [answer.json()["status"] for answer in answers] == ["running", "running", "error"]
    assert "슬롯" in answers[-1].json()["error"]
    child_id = answers[0].json()["task_id"]
    other = await post(sub, "/gate/subdelegate", {"task_id": child_id}, tokens[assigned[1]["task_id"]])
    assert other.json()["status"] == "error"
    release.set()
    await drain(sub)
    assert sub.coordinator.manager.running == 3
    await release_parent(sub)


async def test_opt_in_accepts_a_child_route_even_when_explorer_tier_has_none(sub, tmp_path, monkeypatch):
    path = tmp_path / "routing-medium.yaml"
    path.write_text(yaml.safe_dump({"lead": [*LADDER, {**CODEX, "tier": "Medium"}]}))
    monkeypatch.setenv("ANA_ROUTING_RULES", str(path))
    monkeypatch.setattr(subdelegation.read_only, "run", controlled_run([]))
    await held_parent(sub, allow_subdelegation=True)
    worker = only_worker(sub)
    answer = await post(sub, "/gate/subdelegate", CHILD, worker.token)
    assert answer.json()["status"] == "running"
    await drain(sub)
    await release_parent(sub)
