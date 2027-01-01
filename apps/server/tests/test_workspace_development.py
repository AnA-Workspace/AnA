"""Durable task state and GitHub review records."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
from starlette.datastructures import State
from starlette.websockets import WebSocketDisconnect
import yaml

from apps.server.app import workspace_development as development, workspace_files, workspace_github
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

    @asynccontextmanager
    async def lifespan(app):
        app.state.pool = None
        app.state.workspace_processes = WorkspaceProcesses(None)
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


def test_registered_preview_command_still_serves_on_its_port(dev_api):
    client = dev_api.client
    with socket.socket() as probe:
        for port in development.PREVIEW_PORTS:
            try:
                probe.bind(("0.0.0.0", port))
            except OSError:
                continue
            break
        else:
            pytest.skip("No free preview port on this machine.")
    command = f'{shlex.quote(sys.executable)} -m http.server "$PORT" --bind 127.0.0.1'
    saved = client.patch("/workspaces/project/development", json={
        "preview": f"http://localhost:{port}", "commands": [{"name": "web", "command": command, "port": port}],
    })
    assert saved.status_code == 200
    started = client.post("/workspaces/project/development/process", json={"name": "web", "action": "start"})
    assert started.status_code == 200
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        process, = client.get("/workspaces/project/development").json()["processes"]
        if process["ready"]:
            break
        time.sleep(0.05)
    assert process["ready"] and process["port"] == port
    stopped = client.post("/workspaces/project/development/process", json={"name": "web", "action": "stop"})
    assert stopped.json()["running"] is False

    # The retired editor ports never become preview ports.
    rejected = client.patch("/workspaces/project/development", json={
        "commands": [{"name": "web", "command": "true", "port": 8320}],
    })
    assert rejected.status_code == 422


@pytest.fixture
def real_app(monkeypatch, tmp_path):
    """The production app and lifespan, with only its external services replaced."""
    from apps.server.app import main

    @asynccontextmanager
    async def connection():
        yield SimpleNamespace(execute=AsyncMock())

    @asynccontextmanager
    async def checkpointer(*_args):
        yield SimpleNamespace(setup=AsyncMock())

    pool = SimpleNamespace(connection=connection, close=AsyncMock())
    monkeypatch.setattr(main, "create_pool", AsyncMock(return_value=pool))
    for name in ("run_migrations", "run_audit_migrations", "run_secret_migrations", "run_workspace_migrations",
                 "run_schedules_migrations", "ensure_self_workspace"):
        monkeypatch.setattr(main, name, AsyncMock())
    monkeypatch.setattr(main.AsyncPostgresSaver, "from_conn_string", checkpointer)
    monkeypatch.setattr(main, "EmbeddingModel", Mock(return_value=SimpleNamespace(embed_one=lambda _: None)))
    for name in ("build_graph", "SecretCipher", "UsageTracker"):
        monkeypatch.setattr(main, name, Mock())
    monkeypatch.setattr(main.Tracer, "from_env", Mock())
    monkeypatch.setattr(main, "start_discord_bridge", Mock(return_value=None))
    monkeypatch.setattr(main.scheduler, "start", Mock())
    monkeypatch.setattr(main.scheduler, "stop", AsyncMock())
    monkeypatch.setattr(main, "forget_workspace", AsyncMock(return_value=True))
    monkeypatch.setattr(main, "delete_project_branches", AsyncMock())
    monkeypatch.setattr(main, "stop_workspace", AsyncMock())

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
    project = SimpleNamespace(id="project", path=str(checkout), parent_id=None, conversation_of=None, branch=None)
    lookup = AsyncMock(side_effect=lambda _pool, name: project if name == "project" else None)
    for module in (main, development, workspace_files):
        monkeypatch.setattr(module, "get_workspace", lookup)
    monkeypatch.setattr(development, "record_activity", AsyncMock())
    state = tmp_path / "state"
    monkeypatch.setenv("ANA_STATE_DIR", str(state))
    monkeypatch.setattr(main.app, "state", State())
    return SimpleNamespace(app=main.app, state=state, checkout=checkout)


def test_retired_editor_routes_are_gone_and_git_and_files_remain(real_app):
    base = "/workspaces/project/development"
    (real_app.checkout / "note.txt").write_text("saved\n")
    with TestClient(real_app.app) as client:
        for method, path in (
            ("POST", "/code-server"), ("GET", "/code-server/launch?token=old"),
            ("POST", "/code-server/context"), ("POST", "/code-server/context/preview"),
            ("DELETE", "/code-server/context"),
        ):
            assert client.request(method, base + path).status_code == 404, (method, path)
        assert not [path for path in client.get("/openapi.json").json()["paths"] if "code-server" in path]

        assert [item["path"] for item in client.get(base + "/changes").json()["files"]] == ["note.txt"]
        staged = client.post(base + "/git", json={"action": "stage", "path": "note.txt"})
        assert staged.status_code == 200
        content = client.get("/workspaces/project/files/content", params={"path": "note.txt"})
        assert content.status_code == 200
        assert content.json()["content"] == "saved\n"
    index = subprocess.run(["git", "-C", str(real_app.checkout), "diff", "--cached", "--name-only"],
                           capture_output=True, text=True, check=True)
    assert index.stdout == "note.txt\n"


def test_saved_editor_data_survives_startup_delete_and_shutdown(real_app):
    root = real_app.state / "code-server"
    saved = {
        "settings.json": b'{"editor.tabSize": 3}',
        "extensions/extensions.json": b"[]",
        "workspaces/project/user-data/User/settings.json": b'{"workbench.colorTheme": "mine"}',
        "workspaces/project/extensions/publisher.tool/package.json": b"{}",
    }
    for name, data in saved.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    with TestClient(real_app.app) as client:
        assert client.delete("/workspaces/project").status_code == 200
    assert {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()} == saved


def test_deployment_files_drop_only_the_external_editor():
    root = Path(__file__).resolve().parents[3]
    dockerfile = (root / "apps/server/Dockerfile").read_text()
    compose = yaml.safe_load((root / "docker-compose.yml").read_text())
    for text in (dockerfile, str(compose), (root / ".env.example").read_text()):
        assert "code-server" not in text.lower() and "code_server" not in text.lower()
    for source in re.findall(r"^COPY (\S+) \S+$", dockerfile, re.M):
        assert (root / source).exists(), source
    server = compose["services"]["server"]
    assert server["ports"] == ["8100:8000", "8300-8319:8300-8319"]
    # Saved editor settings live in this volume; dropping it would lose them.
    assert "ana_state:/home/ana/.ana" in server["volumes"]
    assert "ana_state" in compose["volumes"]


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
