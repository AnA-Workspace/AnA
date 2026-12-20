"""The branch-management MCP contract, and the gate scoping behind it."""
import io
import json
import subprocess
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from apps.server.app import gate, workspace_merge
from apps.server.app.main import app
from packages.governance.session import GateRegistry
from packages.governance.subagent_scope import Scope
from packages.mcp.servers import branch as branch_mcp
from packages.mcp.servers.branch import CREATE, DELETE, LIST, MERGE, RENAME, handle
from packages.orchestrator import branch_store, branches
from packages.orchestrator.branch_store import create_branch
from packages.orchestrator.workspaces import create_conversation, create_workspace, run_workspace_migrations


def _git(*args, cwd) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-b", "main", cwd=path)
    _git("config", "user.email", "test@localhost", cwd=path)
    _git("config", "user.name", "test", cwd=path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-m", "base", cwd=path)
    return path


# --- the MCP contract, with no server behind it -----------------------------


def test_lists_the_five_branch_tools():
    response = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = [tool["name"] for tool in response["result"]["tools"]]
    assert names == [LIST, CREATE, RENAME, MERGE, DELETE]


def test_create_without_a_valid_branch_fails_before_any_http_call():
    for branch in ("", "feat/work", "Feat/X", "feat/로그인"):
        response = handle({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": CREATE, "arguments": {"name": "인증", "branch": branch}},
        })
        assert response["result"]["isError"] is True
        assert "nothing was created" in response["result"]["content"][0]["text"]


def test_create_without_a_name_fails_before_any_http_call():
    response = handle({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": CREATE, "arguments": {"name": "  "}},
    })
    assert response["result"]["isError"] is True


def test_merge_without_an_id_fails_before_any_http_call():
    response = handle({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": MERGE, "arguments": {}},
    })
    assert response["result"]["isError"] is True


def test_an_unknown_tool_is_a_protocol_error():
    response = handle({
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "drop_everything", "arguments": {}},
    })
    assert response["error"]["code"] == -32602


def test_a_conflict_tells_the_agent_the_markers_are_in_its_own_checkout(monkeypatch):
    """The one result the agent has to act on rather than report."""
    from packages.mcp.servers import branch

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(
        branch.urllib.request, "urlopen",
        lambda *a, **k: Response(json.dumps({
            "status": "conflict", "detail": "CONFLICT (content)", "paths": ["a.txt"],
        }).encode()),
    )

    result = branch._call_tool(MERGE, {"id": "proj--auth"})

    text = result["content"][0]["text"]
    assert result["isError"] is False
    assert "a.txt" in text
    assert "conflict" in text.lower()


def test_a_dirty_project_result_names_the_retry(monkeypatch):
    from packages.mcp.servers import branch

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(
        branch.urllib.request, "urlopen",
        lambda *a, **k: Response(json.dumps({
            "status": "dirty", "detail": " M a.txt", "paths": [],
        }).encode()),
    )

    result = branch._call_tool(MERGE, {"id": "proj--auth"})

    assert "commit_project" in result["content"][0]["text"]


# --- the gate endpoints, where the scoping lives ---------------------------


@pytest.mark.asyncio
async def test_merge_gate_preserves_permissions_and_records_integration(tmp_path, monkeypatch):
    # Use a temporary Git repository and real merge logic; stub only workspace
    # lookup and the persistence boundary so this test does not need Postgres.
    folder = _repo(tmp_path / "proj")
    checkout = await branches.create(str(folder), "worker", branch_name="fix/worker")
    worker_path = Path(checkout.path)
    (worker_path / "change.txt").write_text("worker changes", encoding="utf-8")
    _git("add", "change.txt", cwd=worker_path)
    _git("commit", "-m", "worker", cwd=worker_path)
    marker = worker_path / ".ana" / "delegation-running.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{}', encoding="utf-8")

    project = SimpleNamespace(id="project", path=str(folder), parent_id=None, conversation_of=None)
    branch = SimpleNamespace(id="task-branch", name="worker", parent_id=project.id, path=checkout.path,
                             branch=checkout.branch, base_branch=checkout.base_branch, checkout_ownership="branch")
    other = SimpleNamespace(id="other-branch", parent_id="other-project")
    workspaces = {row.id: row for row in (project, branch, other)}

    async def get_workspace(_pool, ident):
        return workspaces.get(ident)

    monkeypatch.setattr(gate, "get_workspace", get_workspace)
    monkeypatch.setattr(workspace_merge, "get_workspace", get_workspace)
    monkeypatch.setattr(branch_store, "get_workspace", get_workspace)
    monkeypatch.setattr(gate, "load_secrets", AsyncMock(return_value=[]))
    monkeypatch.setattr(gate.audit, "record_event", AsyncMock())
    monkeypatch.setenv("ANA_MCP_REGISTRY", str(Path(__file__).resolve().parents[3] / "config/mcp.yaml"))

    api = FastAPI()
    api.include_router(gate.router)
    api.state.pool = None
    api.state.runners = {}
    api.state.secret_cipher = None
    registry = api.state.gate_registry = GateRegistry()
    lead = registry.register(project.id, AsyncMock(), role="lead")
    worker = registry.register(project.id, AsyncMock(), role="worker")
    expired = registry.register(project.id, AsyncMock(), role="lead")
    registry.unregister(expired.token)
    verify = "git status --porcelain"
    task = {"workspace_id": branch.id, "status": "done", "goal_id": "goal", "verify": verify}
    # A reloaded JSONB document may enumerate the current record before an
    # older, superseded assignment for the same workspace.
    old_task = {**task, "status": "superseded"}
    lead.project = SimpleNamespace(
        state={"tasks": {"current": task, "old": old_task}, "goals": {"goal": {"verify": verify}}},
        load=AsyncMock(), save=AsyncMock(),
    )

    with TestClient(api) as client:
        def urlopen(request, *, timeout):
            response = client.request(request.method, request.full_url,
                                      headers=dict(request.header_items()), content=request.data)
            if response.is_error:
                raise urllib.error.HTTPError(request.full_url, response.status_code,
                                             response.reason_phrase, None, io.BytesIO(response.content))
            return io.BytesIO(response.content)

        monkeypatch.setattr(branch_mcp.urllib.request, "urlopen", urlopen)
        monkeypatch.setenv("ANA_GATE_URL", str(client.base_url))

        def merge(session, branch_id=branch.id):
            return client.post(f"/gate/branches/{branch_id}/merge", headers={"x-ana-gate-token": session.token})

        def hook(session, role, **extra):
            response = client.post("/gate/tool-call", headers={"x-ana-gate-token": session.token}, json={
                "tool_name": "mcp__branch__merge_branch", "tool_input": {"id": branch.id}, "role": role, **extra,
            })
            assert response.status_code == 200
            return response.json()

        assert client.post("/gate/subagent", headers={"x-ana-gate-token": lead.token}, json={
            "event": "SubagentStop", "agent_id": "synthetic-worker",
        }).status_code == 200
        assert hook(lead, "worker", agent_id="synthetic-worker")["rule_id"] == "mcp-scope"
        assert merge(worker).status_code == 403
        assert merge(expired).status_code == 403
        monkeypatch.delenv("ANA_GATE_TOKEN", raising=False)
        missing = branch_mcp._call_tool(MERGE, {"id": branch.id})
        assert missing["isError"]
        assert "refused (403)" in missing["content"][0]["text"]
        assert "unknown gate token" in missing["content"][0]["text"]
        assert merge(lead, other.id).status_code == 404
        lead.lead_scope = Scope(mode="read")
        assert hook(lead, "lead")["rule_id"] == "subagent-scope"
        assert merge(lead).status_code == 403
        lead.lead_scope = Scope(paths=("docs",))
        assert merge(lead).status_code == 403
        assert not (folder / "change.txt").exists()
        lead.project.save.assert_not_awaited()

        lead.lead_scope = None
        assert hook(lead, "lead")["decision"] == "allow"
        assert merge(lead).status_code == 409
        lead.project.save.assert_not_awaited()
        marker.write_text('{"result": {"status": "done"}}', encoding="utf-8")
        (folder / "unfinished.txt").write_text("uncommitted user work", encoding="utf-8")
        assert merge(lead).json()["status"] == "dirty"
        assert task["status"] == "done" and task["integration_error"]
        assert not (folder / "change.txt").exists()
        parent_head = _git("rev-parse", "HEAD", cwd=folder)
        response = client.post(f"/gate/branches/{branch.id}/merge",
                               headers={"x-ana-gate-token": lead.token}, json={"commit_project": True})
        assert response.json()["status"] == "dirty"
        assert _git("rev-parse", "HEAD", cwd=folder) == parent_head
        assert (folder / "unfinished.txt").read_text() == "uncommitted user work"
        (folder / "unfinished.txt").unlink()

        monkeypatch.setenv("ANA_GATE_TOKEN", lead.token)
        result = branch_mcp._call_tool(MERGE, {"id": branch.id, "retire": False})
        assert not result["isError"] and result["content"][0]["text"] == "Merged into the project. Branch retained."
        assert worker_path.is_dir()
        assert (folder / "change.txt").read_text(encoding="utf-8") == "worker changes"
        assert task["status"] == "integrated" and "integration_error" not in task
        assert old_task["status"] == "superseded"
        assert lead.project.save.await_count == 3


@pytest_asyncio.fixture
async def workspace_pool(db_pool):
    await run_workspace_migrations(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM workspaces")
    return db_pool


@pytest.fixture
def client(workspace_pool, postgres_dsn, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", postgres_dsn)
    monkeypatch.setenv("ANA_WORKSPACE_ROOT", str(tmp_path / "ws"))
    with TestClient(app) as test_client:
        yield test_client


def _token_for(client, thread_id: str) -> str:
    """A gate session for `thread_id`, the way a running turn would have one.
    The registry mints the token, so the caller is handed it back."""

    async def send(_message: dict) -> None:
        return None

    session = client.app.state.gate_registry.register(thread_id, send, role="lead")
    return session.token


def test_the_gate_lists_the_callers_own_project_and_branches(client, tmp_path, workspace_pool):
    import asyncio

    folder = _repo(tmp_path / "proj")

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        branch = await create_branch(workspace_pool, project_id=project.id, name="auth")
        return project.id, branch.id

    project_id, branch_id = asyncio.run(setup())
    token = _token_for(client, project_id)

    body = client.get("/gate/branches", headers={"x-ana-gate-token": token}).json()

    assert body["project"]["id"] == project_id
    assert [b["id"] for b in body["branches"]] == [branch_id]


def test_a_branchs_own_agent_sees_its_sibling_branches(client, tmp_path, workspace_pool):
    """Called from inside a branch, the project is the parent — otherwise a
    branch agent could see nothing at all, including itself."""
    import asyncio

    folder = _repo(tmp_path / "proj")

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        one = await create_branch(workspace_pool, project_id=project.id, name="auth")
        two = await create_branch(workspace_pool, project_id=project.id, name="pay")
        return project.id, one.id, two.id

    project_id, one, two = asyncio.run(setup())
    token = _token_for(client, one)

    body = client.get("/gate/branches", headers={"x-ana-gate-token": token}).json()

    assert body["project"]["id"] == project_id
    assert sorted(b["id"] for b in body["branches"]) == sorted([one, two])


def test_the_gate_refuses_an_unknown_token(client):
    assert client.get("/gate/branches", headers={"x-ana-gate-token": "nope"}).status_code == 403


def test_an_agent_cannot_touch_another_projects_branch(client, tmp_path, workspace_pool):
    """The whole point of the scoping: a 404, not a 403 — the agent has no
    business learning that an id it cannot reach exists."""
    import asyncio

    mine = _repo(tmp_path / "mine")
    theirs = _repo(tmp_path / "theirs")

    async def setup():
        a = await create_workspace(workspace_pool, name="mine", path=str(mine))
        b = await create_workspace(workspace_pool, name="theirs", path=str(theirs))
        stranger = await create_branch(workspace_pool, project_id=b.id, name="secret")
        return a.id, stranger.id

    my_project, stranger = asyncio.run(setup())
    headers = {"x-ana-gate-token": _token_for(client, my_project)}

    assert client.post(f"/gate/branches/{stranger}/merge", headers=headers).status_code == 404
    assert client.delete(f"/gate/branches/{stranger}", headers=headers).status_code == 404
    assert client.patch(
        f"/gate/branches/{stranger}", json={"name": "x"}, headers=headers
    ).status_code == 404


def test_an_agent_creates_merges_and_deletes_in_its_own_project(client, tmp_path, workspace_pool):
    import asyncio

    folder = _repo(tmp_path / "proj")

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        return project.id

    project_id = asyncio.run(setup())
    headers = {"x-ana-gate-token": _token_for(client, project_id)}

    created = client.post("/gate/branches", json={"name": "auth", "branch": "feat/auth"}, headers=headers).json()
    assert created["parent_id"] == project_id

    renamed = client.patch(
        f"/gate/branches/{created['id']}", json={"name": "인증"}, headers=headers
    ).json()
    assert renamed["name"] == "인증"

    (Path(created["path"]) / "b.txt").write_text("new\n", encoding="utf-8")
    merged = client.post(f"/gate/branches/{created['id']}/merge", headers=headers, json={"retire": False}).json()
    assert merged["status"] == "merged"
    assert merged["retired"] is False
    assert Path(created["path"]).is_dir()
    assert (folder / "b.txt").read_text(encoding="utf-8") == "new\n"

    assert client.delete(f"/gate/branches/{created['id']}", headers=headers).status_code == 200


def test_lead_defaults_to_retirement_for_an_untracked_main_branch(client, tmp_path, workspace_pool):
    import asyncio
    from packages.orchestrator.branch_store import prepare_delegated_branch

    folder = _repo(tmp_path / "proj")

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
        (Path(branch.path) / "change.txt").write_text("worker changes", encoding="utf-8")
        assert (await prepare_delegated_branch(workspace_pool, branch.id, "worker")).status == "ready"
        return project, branch

    project, branch = asyncio.run(setup())
    route = f"/gate/branches/{branch.id}/merge"
    headers = {"x-ana-gate-token": _token_for(client, project.id)}
    marker = Path(branch.path) / ".ana" / "delegation-running.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")

    assert client.post(route, json={"retire": True}, headers=headers).status_code == 409
    assert not (folder / "change.txt").exists()
    marker.unlink()

    merged = client.post(route, headers=headers).json()
    assert merged["status"] == "merged"
    assert merged["retired"] is True
    assert (folder / "change.txt").read_text(encoding="utf-8") == "worker changes"
    assert not Path(branch.path).exists()


@pytest.mark.parametrize("entry", ["settings", "development"])
def test_browser_merge_persists_retirement_without_an_open_lead(client, tmp_path, workspace_pool, entry):
    import asyncio

    from packages.memory.db import EMBEDDING_DIMENSIONS

    folder = _repo(tmp_path / "proj")

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        conversation = await create_conversation(workspace_pool, project, "lead", "auto", "")
        branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
        state = {"goals": {"goal": {}}, "tasks": {"work": {
            "workspace_id": branch.id, "status": "running", "goal_id": "goal",
            "verify": "test -f change.txt", "integration_error": "old failure",
        }}}
        async with workspace_pool.connection() as conn:
            await conn.execute("INSERT INTO project_orchestration (thread_id, state) VALUES (%s, %s)",
                               (conversation.id, Jsonb(state)))
            await conn.execute(
                "INSERT INTO workspace_task_state (thread_id, client_id, task_id, state) VALUES (%s, %s, %s, %s)",
                (conversation.id, "turn", "native:routed:work", Jsonb({"workspace_id": branch.id, "status": "done"})),
            )
            await conn.execute(
                "INSERT INTO turns (thread_id, prompt, response, embedding) VALUES (%s, %s, %s, %s)",
                (branch.id, "worker prompt", "worker answer", str([0.0] * EMBEDDING_DIMENSIONS)),
            )
        return project, conversation, branch

    project, conversation, branch = asyncio.run(setup())
    path = Path(branch.path)
    (path / "change.txt").write_text("worker change", encoding="utf-8")
    _git("add", "change.txt", cwd=path)
    _git("commit", "-m", "worker", cwd=path)
    route = f"/workspaces/{branch.id}"

    def merge():
        if entry == "settings":
            return client.post(f"{route}/merge").json()
        return client.post(f"{route}/development/git", json={"action": "merge"}).json()

    assert merge()["status"] == "active"
    assert not (folder / "change.txt").exists()

    async def complete_task(verify):
        async with workspace_pool.connection() as conn:
            await conn.execute(
                "UPDATE project_orchestration SET state = jsonb_set(jsonb_set(state, '{tasks,work,status}', '\"done\"'), "
                "'{tasks,work,verify}', %s) WHERE thread_id = %s", (Jsonb(verify), conversation.id),
            )

    asyncio.run(complete_task("git diff --exit-code HEAD HEAD^"))
    rejected = merge()
    assert rejected["status"] == "failed" and "통합 검증 실패" in rejected["detail"]
    assert path.is_dir() and not (folder / "change.txt").exists()

    asyncio.run(complete_task("git status --porcelain"))
    # Unknown ignored data must survive even when Git integration succeeds.
    private = path / ".ana/private.txt"
    private.parent.mkdir(exist_ok=True)
    private.write_text("keep me", encoding="utf-8")
    kept = merge()
    assert kept["status"] == "merged" and not kept["retired"] and kept["retirement_error"]
    assert private.read_text(encoding="utf-8") == "keep me"
    private.unlink()

    retired = merge()
    assert retired["status"] == "empty" and retired["retired"] and not retired["retirement_error"]
    assert not path.exists()
    assert not _git("branch", "--list", branch.branch, cwd=folder)
    assert all(row["id"] != branch.id for row in client.get("/workspaces").json()["workspaces"])

    async def check_state():
        async with workspace_pool.connection() as conn:
            task, = await (await conn.execute(
                "SELECT state->'tasks'->'work' FROM project_orchestration WHERE thread_id = %s", (conversation.id,),
            )).fetchone()
            assert task["status"] == "integrated" and task["retired"] is True
            assert "integration_error" not in task
            card, = await (await conn.execute(
                "SELECT state->'merge' FROM workspace_task_state WHERE thread_id = %s", (conversation.id,),
            )).fetchone()
            assert card == {"status": "merged", "retired": True}
            history = await (await conn.execute(
                "SELECT thread_id, meta->>'delegated_branch' FROM turns WHERE response = 'worker answer'",
            )).fetchone()
            assert history == (project.id, branch.id)

    asyncio.run(check_state())


@pytest.mark.parametrize("target", ["main", "develop"])
def test_owned_branches_retire_by_default_only_on_main(client, tmp_path, workspace_pool, target):
    import asyncio

    folder = _repo(tmp_path / "proj")
    if target != "main":
        _git("switch", "-c", target, cwd=folder)

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        return await create_branch(workspace_pool, project_id=project.id, name="worker")

    branch = asyncio.run(setup())
    path = Path(branch.path)
    (path / "change.txt").write_text("worker change", encoding="utf-8")
    merged = client.post(f"/workspaces/{branch.id}/merge").json()
    assert merged["status"] == "merged" and merged["retired"] == (target == "main")
    assert path.exists() == (target != "main")
    assert (folder / "change.txt").read_text(encoding="utf-8") == "worker change"


@pytest.mark.parametrize("already_integrated", [False, True])
def test_lead_defaults_to_retirement_for_tracked_workers(client, tmp_path, workspace_pool, already_integrated):
    import asyncio

    from packages.memory.db import EMBEDDING_DIMENSIONS
    from packages.orchestrator.workspaces import get_workspace

    folder = _repo(tmp_path / "proj")

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
        async with workspace_pool.connection() as conn:
            await conn.execute(
                "INSERT INTO turns (thread_id, prompt, response, embedding) VALUES (%s, %s, %s, %s)",
                (branch.id, "worker prompt", "worker answer", str([0.0] * EMBEDDING_DIMENSIONS)),
            )
        return project, branch

    project, branch = asyncio.run(setup())
    path = Path(branch.path)
    (path / "change.txt").write_text("worker change", encoding="utf-8")
    _git("add", "change.txt", cwd=path)
    _git("commit", "-m", "worker", cwd=path)
    if already_integrated:
        _git("merge", "--ff-only", branch.branch, cwd=folder)
    marker = path / ".ana" / "delegation-running.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"result": {"status": "done"}}', encoding="utf-8")

    # Exercise default retirement with ignored build artifacts in the checkout.
    cache = path / "apps/web/node_modules/pkg/index.js"
    cache.parent.mkdir(parents=True)
    cache.write_text("generated", encoding="utf-8")
    exclude = Path(_git("rev-parse", "--git-path", "info/exclude", cwd=path))
    if not exclude.is_absolute():
        exclude = path / exclude
    with exclude.open("a") as stream:
        stream.write("\nnode_modules/\n")

    token = _token_for(client, project.id)
    task = {
        "workspace_id": branch.id, "status": "integrated" if already_integrated else "done",
        "goal_id": "goal", "verify": "git status --porcelain",
    }
    client.app.state.gate_registry.get(token).project = SimpleNamespace(
        state={"tasks": {"worker": task}, "goals": {"goal": {}}}, load=AsyncMock(), save=AsyncMock(),
    )
    route = f"/gate/branches/{branch.id}/merge"
    headers = {"x-ana-gate-token": token}

    if already_integrated:
        before = _git("rev-parse", "HEAD", cwd=folder)
        _git("commit", "--allow-empty", "-m", "new work after integration", cwd=path)
        refused = client.post(route, headers=headers).json()
        assert refused["status"] == "failed" and refused["retired"] is False
        assert refused["retirement_error"]
        assert _git("rev-parse", "HEAD", cwd=folder) == before
        assert path.is_dir()
        # Advance the base independently; the cleanup retry must now succeed.
        _git("merge", "--ff-only", branch.branch, cwd=folder)

    merged = client.post(route, headers=headers).json()
    assert merged["status"] == ("empty" if already_integrated else "merged")
    assert merged["retired"] is True
    assert task["status"] == "integrated" and "integration_error" not in task
    assert task["retired"] is True
    assert not path.exists()
    assert not _git("branch", "--list", branch.branch, cwd=folder)
    assert (folder / "change.txt").read_text(encoding="utf-8") == "worker change"

    async def assert_history():
        assert await get_workspace(workspace_pool, branch.id) is None
        async with workspace_pool.connection() as conn:
            row = await (await conn.execute(
                "SELECT thread_id, meta->>'delegated_branch' FROM turns WHERE response = 'worker answer'"
            )).fetchone()
        assert row == (project.id, branch.id)

    asyncio.run(assert_history())

    # Reusing the ID must not apply an old task's cleanup-only restriction.
    manual = client.post("/gate/branches", json={"name": "worker", "branch": branch.branch}, headers=headers).json()
    assert manual["id"] == branch.id
    (Path(manual["path"]) / "new.txt").write_text("new work", encoding="utf-8")
    merged = client.post(route, headers=headers).json()
    assert merged["status"] == "merged" and merged["retired"] is True
    assert (folder / "new.txt").read_text(encoding="utf-8") == "new work"


def test_the_gate_reports_a_refused_delete_rather_than_forcing_it(client, tmp_path, workspace_pool):
    import asyncio

    folder = _repo(tmp_path / "proj")

    async def setup():
        project = await create_workspace(workspace_pool, name="proj", path=str(folder))
        branch = await create_branch(workspace_pool, project_id=project.id, name="auth")
        return project.id, branch

    project_id, branch = asyncio.run(setup())
    (Path(branch.path) / "b.txt").write_text("new\n", encoding="utf-8")
    _git("add", "-A", cwd=Path(branch.path))
    _git("commit", "-m", "work", cwd=Path(branch.path))
    headers = {"x-ana-gate-token": _token_for(client, project_id)}

    refused = client.delete(f"/gate/branches/{branch.id}", headers=headers)

    assert refused.status_code == 409 and refused.json()["detail"]
    assert Path(branch.path).exists()
