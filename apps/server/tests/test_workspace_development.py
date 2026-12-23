"""Durable task state and GitHub review records."""
import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from apps.server.app import workspace_development as development, workspace_github
from apps.server.app.workspace_dev_store import persist_task, recent_tasks
from apps.server.app.workspace_processes import WorkspaceProcesses
from packages.governance.session import GateRegistry
from packages.orchestrator.workspaces import create_workspace, run_workspace_migrations


@pytest.mark.asyncio
async def test_task_state_survives_completion_and_reused_plan_ids(db_pool):
    await run_workspace_migrations(db_pool)
    workspace = await create_workspace(db_pool, name="review task state")
    await persist_task(db_pool, workspace.id, "prompt-one", {
        "id": "verify", "title": "Test", "status": "running",
    })
    await persist_task(db_pool, workspace.id, "prompt-one", {
        "id": "verify", "status": "done", "merge": {"status": "empty"},
    })
    await persist_task(db_pool, workspace.id, "prompt-two", {
        "id": "verify", "title": "Again", "status": "running",
    })

    records = {record["client_id"]: record for record in await recent_tasks(db_pool, workspace.id)}
    assert records["prompt-one"]["title"] == "Test"
    assert records["prompt-one"]["status"] == "done"
    assert records["prompt-one"]["merge"] == {"status": "empty"}
    assert records["prompt-two"]["status"] == "running"


@pytest.mark.asyncio
async def test_pending_inbox_clears_when_the_request_is_answered():
    registry = GateRegistry()
    ready = asyncio.Event()

    async def send(_frame):
        ready.set()

    session = registry.register("review-thread", send)
    session.workspace_name = "Review"
    waiting = asyncio.create_task(registry.request_approval(session, {"tool_name": "review"}))
    await ready.wait()
    request, = registry.pending_requests()
    assert request["thread_id"] == "review-thread"
    assert request["kind"] == "approval"
    assert registry.resolve_approval(session, request["id"], "allow")
    await waiting
    assert registry.pending_requests() == []


@pytest.mark.asyncio
async def test_github_uses_the_expected_repo_and_merge_sha(monkeypatch):
    real_client = httpx.AsyncClient

    def transport(request):
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer fixture-github-token"
        if request.method == "POST":
            assert request.url.path == "/repos/example/review/pulls"
            assert json.loads(request.content) == {
                "title": "Review", "head": "feature", "base": "main", "body": "Reviewed diff",
            }
            return httpx.Response(201, json={"number": 7})
        assert request.method == "PUT"
        assert request.url.path == "/repos/example/review/pulls/7/merge"
        assert json.loads(request.content) == {"sha": "fixture-sha"}
        return httpx.Response(200, json={"merged": True, "sha": "fixture-merge"})

    monkeypatch.setenv("ANA_GITHUB_TOKEN", "fixture-github-token")
    monkeypatch.setattr(workspace_github.httpx, "AsyncClient", lambda **kwargs: real_client(
        **kwargs, transport=httpx.MockTransport(transport),
    ))

    opened = await workspace_github.github("POST", "/repos/example/review/pulls", payload={
        "title": "Review", "head": "feature", "base": "main", "body": "Reviewed diff",
    })
    merged = await workspace_github.github(
        "PUT", f"/repos/example/review/pulls/{opened['number']}/merge",
        payload={"sha": "fixture-sha"},
    )
    assert merged["merged"]


@pytest.fixture
def dev_api(monkeypatch, tmp_path):
    """Minimal app with in-memory development state; no Postgres or Docker."""
    checkout = tmp_path / "project"
    checkout.mkdir()
    project = SimpleNamespace(id="project", path=str(checkout), parent_id=None, conversation_of=None)
    state = {"settings": {"preview": "", "issue": None, "pull": None, "commands": [
        {"name": "sleep", "command": "sleep 30", "port": None},
    ]}}

    async def get_workspace(_pool, workspace_id):
        return project if workspace_id == "project" else None

    async def read_settings(_pool, _workspace_id):
        return dict(state["settings"])

    async def update_settings(_pool, _workspace_id, patch):
        state["settings"].update(patch)
        return dict(state["settings"])

    async def empty_list(*_args, **_kwargs):
        return []

    async def no_op(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(development, "get_workspace", get_workspace)
    monkeypatch.setattr(development, "read_settings", read_settings)
    monkeypatch.setattr(development, "update_settings", update_settings)
    monkeypatch.setattr(development, "recent_activity", empty_list)
    monkeypatch.setattr(development, "recent_tasks", empty_list)
    monkeypatch.setattr(development, "record_activity", no_op)
    monkeypatch.setattr("apps.server.app.workspace_processes.record_activity", no_op)

    entry = SimpleNamespace(port=8320, password="unused")

    async def ensure(_workspace):
        return entry

    def issue_ticket(_workspace_id, _entry):
        return "one-time-token"

    @asynccontextmanager
    async def lifespan(app):
        app.state.pool = None
        app.state.workspace_processes = WorkspaceProcesses(None)
        app.state.workspace_code_servers = SimpleNamespace(ensure=ensure, issue_ticket=issue_ticket)
        try:
            yield
        finally:
            await app.state.workspace_processes.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(development.router)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, state=state)


def test_development_settings_and_process_need_no_workspace_key(dev_api, monkeypatch):
    monkeypatch.delenv("ANA_WORKSPACE_TERMINAL_TOKEN", raising=False)
    client = dev_api.client
    overview = client.get("/workspaces/project/development")
    assert overview.status_code == 200
    assert overview.json()["terminal_enabled"] is True

    commands = [{"name": "sleep", "command": "sleep 30", "port": None}]
    saved = client.patch("/workspaces/project/development", json={"commands": commands})
    assert saved.status_code == 200
    assert saved.json()["commands"] == commands

    started = client.post("/workspaces/project/development/process", json={"name": "sleep", "action": "start"})
    assert started.status_code == 200
    assert started.json()["running"] is True
    stopped = client.post("/workspaces/project/development/process", json={"name": "sleep", "action": "stop"})
    assert stopped.status_code == 200
    assert stopped.json()["running"] is False


def test_code_server_post_needs_no_workspace_key(dev_api, monkeypatch):
    monkeypatch.delenv("ANA_WORKSPACE_TERMINAL_TOKEN", raising=False)
    response = dev_api.client.post("/workspaces/project/development/code-server")
    assert response.status_code == 200
    assert response.json() == {
        "url": "http://testserver/workspaces/project/development/code-server/launch?token=one-time-token"
    }
    # A client still sending the retired header is ignored.
    stale = dev_api.client.post(
        "/workspaces/project/development/code-server",
        headers={"x-ana-workspace-key": "anything"},
        json={},
    )
    assert stale.status_code == 200


def test_terminal_websocket_starts_without_auth_message(dev_api, monkeypatch):
    monkeypatch.delenv("ANA_WORKSPACE_TERMINAL_TOKEN", raising=False)
    with dev_api.client.websocket_connect("/ws/workspace-terminal?workspace=project") as socket:
        socket.receive_bytes()
        assert ("project", "terminal") in dev_api.client.app.state.workspace_processes.items
        # Old key message and unknown frames are ignored, never close the socket.
        socket.send_json(["not-a-dict"])
        socket.send_json({"key": "stale-workspace-key"})
        socket.send_json({"type": "unknown"})
        socket.send_json({"type": "stop"})

    with dev_api.client.websocket_connect("/ws/workspace-terminal?workspace=missing") as socket:
        with pytest.raises(WebSocketDisconnect) as failure:
            socket.receive_text()
    assert failure.value.code == 1008
    assert "작업 공간" in failure.value.reason


def test_github_reads_and_actions_need_no_workspace_key(dev_api, monkeypatch):
    async def repository(_path):
        return "example/review"

    async def describe(_repo, _issue, _pull, *, authenticated):
        assert authenticated is True
        return {"repo": _repo, "issue": None, "pull": None}

    async def github_call(method, route, **kwargs):
        assert method == "POST" and route == "/repos/example/review/pulls"
        assert kwargs["payload"]["base"] == "main"
        return {"number": 7, "title": "Review", "html_url": "https://github.com/example/review/pull/7", "state": "open"}

    async def branch(_path):
        return "feature"

    monkeypatch.setattr(development.forge, "repository", repository)
    monkeypatch.setattr(development.forge, "describe", describe)
    monkeypatch.setattr(development.forge, "github", github_call)
    monkeypatch.setattr(development.worktrees, "current_branch", branch)

    assert dev_api.client.get("/workspaces/project/development/github").json() == {
        "repo": "example/review", "issue": None, "pull": None,
    }
    created = dev_api.client.post("/workspaces/project/development/github", json={
        "action": "create", "name": "Review", "base": "main", "body": "Diff",
    })
    assert created.status_code == 200
    assert created.json()["number"] == 7
    imported = dev_api.client.post("/workspaces/project/development/import", json={"mode": "pull", "source": "abc"})
    assert imported.status_code == 422
