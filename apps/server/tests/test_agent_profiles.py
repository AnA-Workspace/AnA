"""Specialist worker profiles, from the lead's tool call to the worker's prompt."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import yaml
from fastapi import FastAPI

from apps.server.app import websocket
from apps.server.app.delegation import run_routed_task
from apps.server.app.gate import router as gate_router
from apps.server.app.runners import RunnerRegistry
from apps.server.tests.test_delegation import FakeUsage, FakeWorker, _git, _repo
from apps.server.tests.test_runners import FakeGraph, RESULT, TEXT
from packages.governance.session import GateRegistry
from packages.governance.subagent_scope import Scope
from packages.mcp.servers import delegate
from packages.orchestrator import settings
from packages.orchestrator.profiles import PROFILES, parse_profile, profile_prompt
from packages.orchestrator.routing import ModelLadder, load_routing_table
from packages.skills.loader import load_library

TIERS = {
    "architect": "Extra", "explorer": "Low", "researcher": "Medium", "frontend": "High",
    "backend": "High", "debugger": "High", "reviewer": "Extra", "tester": "Medium",
    "integrator": "High",
}
LADDER = [
    {"agent": "claude", "model": f"model-{tier.lower()}", "tier": tier}
    for tier in ("Extra", "High", "Medium", "Low")
]


def _write_rules(tmp_path, monkeypatch, **extra):
    path = tmp_path / "routing.yaml"
    path.write_text(yaml.safe_dump({"lead": LADDER, **extra}))
    monkeypatch.setenv("ANA_ROUTING_RULES", str(path))
    return path


def test_the_nine_profiles_have_their_tier_and_complete_instructions():
    assert {name: profile.tier for name, profile in PROFILES.items()} == TIERS
    offered = {skill.name for skill in load_library().for_role("worker")}
    for name, profile in PROFILES.items():
        text = profile_prompt(name)
        assert profile.instructions in text and profile.checks in text
        assert "grants no extra permission" in text
        assert profile.skills and set(profile.skills) <= offered


def test_profile_input_is_validated():
    assert parse_profile(None) == parse_profile(" ") == ""
    assert parse_profile(" Backend ") == "backend"
    for bad in ("wizard", 3, ["backend"]):
        with pytest.raises(ValueError, match="프로필"):
            parse_profile(bad)


def test_tier_order_is_explicit_then_profile_then_lead(tmp_path, monkeypatch):
    _write_rules(tmp_path, monkeypatch)
    table = load_routing_table()
    for name, tier in TIERS.items():
        assert table.delegation_tier(parent_tier="High", profile=name) == (tier, "profile")
    assert table.delegation_tier(parent_tier="High", override="Low", profile="reviewer") == ("Low", "explicit")
    assert table.delegation_tier(parent_tier="High") == ("Medium", "default")
    tier, routes = table.delegation_routes(parent_tier="High", override="", usage=None, profile="architect")
    assert (tier, routes[0].model) == ("Extra", "model-extra")
    with pytest.raises(ValueError, match="Missing"):
        table.delegation_routes(parent_tier="High", override="Missing", usage=None, profile="backend")


def test_profile_tiers_are_configurable_and_survive_the_routing_form(tmp_path, monkeypatch):
    _write_rules(tmp_path, monkeypatch, profiles={"explorer": "Medium", "tester": "Low"})
    assert load_routing_table().profile_tier("explorer") == "Medium"

    form = settings.read_routing_structured()
    settings.write_routing_structured({"lead": form["lead"], "tiers": form["tiers"], "profiles": None})
    assert load_routing_table().profiles == {"explorer": "Medium", "tester": "Low"}

    # Removing a tier in the form drops only the override that named it.
    lead = [rung for rung in form["lead"] if rung["tier"] != "Low"]
    settings.write_routing_structured({"lead": lead, "tiers": ["Medium", "High", "Extra"]})
    table = ModelLadder.from_yaml(settings.routing_path())
    assert table.profiles == {"explorer": "Medium"}


@pytest.mark.parametrize("profiles", [{"wizard": "Low"}, {"explorer": "Huge"}, ["explorer"]])
def test_invalid_profile_configuration_is_rejected(tmp_path, monkeypatch, profiles):
    path = _write_rules(tmp_path, monkeypatch, profiles=profiles)
    with pytest.raises(ValueError):
        ModelLadder.from_yaml(path)


def test_a_profile_without_a_usable_tier_routes_like_an_unprofiled_task(tmp_path, monkeypatch):
    path = tmp_path / "routing.yaml"
    path.write_text(yaml.safe_dump({"lead": [{"agent": "claude", "tier": "Deep"},
                                             {"agent": "codex", "tier": "Quick"}],
                                    "tiers": ["Quick", "Deep"]}))
    table = ModelLadder.from_yaml(path)
    assert table.delegation_tier(parent_tier="Deep", profile="backend") == ("Quick", "default")

    # Low exists here, but no CLI is assigned to it.
    path.write_text(yaml.safe_dump({"lead": LADDER[:3]}))
    table = ModelLadder.from_yaml(path)
    plain = table.delegation_routes(parent_tier="High", override="", usage=None)
    assert table.delegation_routes(parent_tier="High", override="", usage=None, profile="explorer") == plain
    assert plain[1]


def test_the_lead_is_told_how_to_choose_and_workers_are_not(tmp_path, monkeypatch):
    _write_rules(tmp_path, monkeypatch, profiles={"explorer": "Medium"})
    lead = settings.system_prompt_for("codex", "lead")
    assert "- backend (High):" in lead and "- explorer (Medium):" in lead
    assert "explicit `tier` always wins" in lead
    assert "- backend (High):" not in settings.system_prompt_for("codex", "worker")
    schema = delegate.TOOL["inputSchema"]
    assert schema["properties"]["profile"]["enum"] == list(PROFILES)
    assert schema["required"] == []


async def test_a_failed_check_is_retried_in_the_same_role(tmp_path, monkeypatch):
    _write_rules(tmp_path, monkeypatch)
    calls = []

    class Worker(FakeWorker):
        async def run_stream(self, prompt, session_id=None):
            calls.append((self.model, prompt))
            if len(calls) == 2:
                (tmp_path / "ready").touch()
            async for event in super().run_stream(prompt, session_id):
                yield event

    def factory(agent, model, effort, scope, cwd):
        worker = Worker("done")
        worker.model = model
        return worker

    result = await run_routed_task(
        "검사", "Write tests", worker_factory=factory, workspace_dir=str(tmp_path),
        usage_tracker=FakeUsage(), native_agents={}, send=AsyncMock(),
        parent_tier="Extra", profile="tester", verify="test -f ready",
    )
    assert result["status"] == "done"
    assert [model for model, _ in calls] == ["model-medium"] * 2
    assert all(prompt.count("[WORKER PROFILE: Tester]") == 1 for _, prompt in calls)
    assert "[CHECK FAILED]" in calls[1][1]


class Project:
    """A real project runtime behind the real gate, with a fake CLI and no database."""

    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.repo = _repo(tmp_path / "repo")
        self.branches = {}
        self.calls = []
        self.hold = None
        self.started = asyncio.Event()
        self.runner = None
        project = self

        async def create_branch(pool, *, branch, **kwargs):
            path = tmp_path / branch.replace("/", "-")
            _git("worktree", "add", "-b", branch, str(path), cwd=project.repo)
            created = SimpleNamespace(id=path.name, branch=branch, path=str(path), parent_id="project",
                                      conversation_of=None, compare_ref=_git("rev-parse", "HEAD", cwd=path))
            project.branches[created.id] = created
            return created

        async def get_workspace(pool, workspace_id):
            return project.branches.get(workspace_id)

        async def prepare(pool, branch_id, title, **kwargs):
            head = _git("rev-parse", "HEAD", cwd=project.branches[branch_id].path)
            return SimpleNamespace(status="empty", detail="", paths=(), commit=head)

        def adapter(token, **kwargs):
            class Worker(FakeWorker):
                async def run_stream(self, prompt, session_id=None):
                    project.calls.append({"prompt": prompt, "model": kwargs.get("model"),
                                          "scope": kwargs.get("scope"), "role": kwargs.get("role")})
                    project.started.set()
                    if project.hold is not None:
                        await project.hold.wait()
                    async for event in super().run_stream(prompt, session_id):
                        yield event
            return Worker("완료")

        monkeypatch.setattr("packages.orchestrator.branch_store.create_branch", create_branch)
        monkeypatch.setattr("packages.orchestrator.branch_store.prepare_delegated_branch", prepare)
        monkeypatch.setattr("packages.memory.rag.store_turn", AsyncMock())
        monkeypatch.setattr(websocket, "get_workspace", get_workspace)
        monkeypatch.setattr(websocket, "enabled_agents", lambda: ["claude"])
        monkeypatch.setattr(websocket, "build_adapter", adapter)
        monkeypatch.setattr(websocket, "build_transcript", lambda: None)
        monkeypatch.setattr(websocket, "load_secrets", AsyncMock(return_value=[]))
        monkeypatch.setattr(websocket, "persist_task", AsyncMock())

    async def start(self):
        app = FastAPI()
        app.include_router(gate_router)
        app.state.pool = None
        app.state.gate_registry = GateRegistry()
        app.state.runners = RunnerRegistry()
        app.state.graph = FakeGraph([TEXT, RESULT])
        app.state.secret_cipher = app.state.tracer = None
        app.state.usage_tracker = FakeUsage()
        app.state.embedding_model = Mock()
        self.app = app
        # The runner is not registered, so completion events never start a lead turn.
        self.runner = await websocket._build_runner(
            app, thread_id="project", workspace_dir=str(self.repo), workspace_name="Project",
            secret_env={}, registered_secrets=[], container_prefix=None, container_spec=None,
            container_error="",
        )
        self.session = self.runner.gate_session
        self.session.current_tier = "High"
        self.coordinator = self.session.project

    async def restart(self):
        state = json.dumps(self.coordinator.state, sort_keys=True)
        await self.runner.close()
        await self.start()
        self.coordinator.state = json.loads(state)
        self.coordinator.loaded = True
        self.coordinator.current_goal = "goal"

    async def post(self, path, body):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://ana") as client:
            response = await client.post(path, json=body, headers={"x-ana-gate-token": self.session.token})
        assert response.status_code == 200, response.text
        return response.json()

    async def run_task(self, **arguments):
        """The body the MCP tool sends, delivered to the gate."""
        sent = []

        def urlopen(request, **kwargs):
            sent.append(json.loads(request.data))
            return io.BytesIO(b'{"status":"running","task_id":"sent"}')

        with self.monkeypatch.context() as patch:
            patch.setattr(delegate.urllib.request, "urlopen", urlopen)
            answer = delegate._call(arguments)
        assert not answer["isError"], answer
        return await self.post("/gate/delegate", sent[0])

    async def finish(self, assigned):
        assert assigned["status"] == "running", assigned
        await asyncio.wait_for(asyncio.gather(*list(self.session.active_delegations)), 10)
        return self.task(assigned)

    def task(self, assigned):
        return self.coordinator.state["tasks"][assigned["task_id"]]


@pytest.fixture
async def project(tmp_path, monkeypatch):
    _write_rules(tmp_path, monkeypatch)
    running = Project(tmp_path, monkeypatch)
    await running.start()
    await running.coordinator.prepare_turn("Build it", "goal", False)
    yield running
    await running.runner.close()


async def test_profile_reaches_the_worker_and_project_state(project):
    assigned = await project.run_task(title="설계", prompt="Design it", branch="docs/design-it", profile="architect")
    task = await project.finish(assigned)
    call, = project.calls
    assert call["model"] == "model-extra"
    assert call["prompt"].startswith("[WORKER PROFILE: Architect]")
    assert "[YOUR TASK]\nDesign it" in call["prompt"]
    # Focus only: the same scope and role as every other delegated worker.
    assert call["scope"] == Scope() and call["role"] == "worker"
    assert task["status"] == "done"
    assert (task["profile"], task["tier"], task["tier_source"]) == ("architect", "Extra", "profile")
    assert task["route"] == {"agent": "claude", "model": "model-extra", "tier": "Extra"}
    assert task["prompt"] == "Design it"
    state = await project.post("/gate/project", {"action": "state"})
    assert '"profile": "architect"' in state["context"] and '"tier": "Extra"' in state["context"]
    card = project.session.native_agents[f"routed:{task['id']}"]
    assert (card["profile"], card["tier"]) == ("architect", "Extra")


async def test_a_task_without_a_profile_is_dispatched_as_before(project):
    task = await project.finish(await project.run_task(title="작업", prompt="Do it", branch="feat/do-it"))
    assert project.calls[0]["model"] == "model-medium"
    assert "[WORKER PROFILE" not in project.calls[0]["prompt"]
    assert "profile" not in task
    assert (task["tier"], task["tier_source"]) == ("Medium", "default")


async def test_an_explicit_tier_beats_the_profile(project):
    task = await project.finish(await project.run_task(
        title="검토", prompt="Review it", branch="chore/review-it", profile="reviewer", tier="Low"))
    assert project.calls[0]["model"] == "model-low"
    assert "[WORKER PROFILE: Reviewer]" in project.calls[0]["prompt"]
    assert (task["tier"], task["tier_source"]) == ("Low", "explicit")


async def test_invalid_input_starts_nothing(project):
    refused = delegate._call({"title": "작업", "prompt": "Do it", "branch": "feat/do-it", "profile": "wizard"})
    assert refused["isError"] and "nothing was started" in refused["content"][0]["text"]
    body = {"title": "작업", "prompt": "Do it", "branch": "feat/do-it"}
    for bad in ({"profile": "wizard"}, {"profile": "backend", "tier": "Huge"},
                {"profile": "explorer", "branch": ""}):
        assert (await project.post("/gate/delegate", {**body, **bad}))["status"] == "error"
    assert not project.coordinator.state["tasks"] and not project.calls and not project.branches


async def test_replacing_the_requirements_keeps_role_and_tier(project):
    project.hold = asyncio.Event()
    assigned = await project.run_task(title="서버", prompt="Original", branch="feat/server-work", profile="backend")
    await asyncio.wait_for(project.started.wait(), 10)
    answer = await project.post("/gate/project", {"action": "control", "task_id": assigned["task_id"],
                                                  "operation": "update", "instruction": "Changed API"})
    assert answer["status"] == "ok"
    project.hold.set()
    task = await project.finish(assigned)
    assert (task["revision"], task["prompt"], task["status"]) == (2, "Changed API", "done")
    assert (task["profile"], task["tier"]) == ("backend", "High")
    revised = project.calls[-1]
    assert len(project.calls) == 2 and revised["model"] == "model-high"
    assert revised["prompt"].startswith("[WORKER PROFILE: Backend]")
    assert "[REVISED REQUIREMENTS v2]\nChanged API" in revised["prompt"]


async def test_resume_after_restart_keeps_the_role_until_it_is_replaced(project):
    first = await project.finish(await project.run_task(
        title="버그", prompt="Fix it", branch="fix/the-bug", profile="debugger", tier="Extra"))
    workspace_id = first["workspace_id"]
    for prompt in ("Continue", "Continue more"):
        await project.restart()
        task = await project.finish(await project.run_task(title="재개", prompt=prompt, workspace_id=workspace_id))
        assert (task["profile"], task["tier"], task["tier_source"]) == ("debugger", "Extra", "explicit")
        assert "[WORKER PROFILE: Debugger]" in project.calls[-1]["prompt"]

    # A new role brings its own tier rather than the old role's explicit one.
    task = await project.finish(await project.run_task(
        title="검사", prompt="Test it", workspace_id=workspace_id, profile="tester"))
    assert (task["profile"], task["tier"], task["tier_source"]) == ("tester", "Medium", "profile")
    task = await project.finish(await project.run_task(title="재개", prompt="Once more", workspace_id=workspace_id))
    assert (task["profile"], task["tier"]) == ("tester", "Medium")


async def test_resume_ignores_an_inherited_tier_that_was_removed(project, tmp_path, monkeypatch):
    first = await project.finish(await project.run_task(
        title="조사", prompt="Look", branch="docs/look-around", profile="researcher", tier="Low"))
    _write_rules(tmp_path, monkeypatch, tiers=["Medium", "High", "Extra"], lead=LADDER[:3])
    task = await project.finish(await project.run_task(
        title="재개", prompt="Look again", workspace_id=first["workspace_id"]))
    assert (task["profile"], task["tier"], task["tier_source"]) == ("researcher", "Medium", "profile")
