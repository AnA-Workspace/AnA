"""No Docker, database, Node, or real code-server required."""
import asyncio
from contextlib import asynccontextmanager
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import signal
import shutil
import socket
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from apps.server.app import workspace_code_server as editors, workspace_development as development
from apps.server.app.workspace_processes import process_env


@pytest.fixture
def fake_binary(tmp_path, monkeypatch):
    executable = tmp_path / "bin" / "code-server"
    executable.parent.mkdir()
    executable.write_text(f"#!{sys.executable}\n" + '''
import asyncio, json, os, pathlib, sys, time
pathlib.Path("capture.json").write_text(json.dumps({"args": sys.argv[1:], "env": dict(os.environ), "pid": os.getpid()}))
if pathlib.Path("fail").exists():
    sys.exit(9)
if pathlib.Path("hang").exists():
    time.sleep(60)
port = int(sys.argv[sys.argv.index("--bind-addr") + 1].rsplit(":", 1)[1])
async def accept(reader, writer):
    try:
        await reader.read()
    finally:
        writer.close()
        await writer.wait_closed()
async def main():
    server = await asyncio.start_server(accept, "0.0.0.0", port)
    async with server:
        await server.serve_forever()
asyncio.run(main())
''')
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("ANA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ANA_CODE_SERVER_MAX_INSTANCES", "2")
    monkeypatch.setenv("ANA_CODE_SERVER_IDLE_SECONDS", "30")
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    # Find a free contiguous range outside the production and preview ports.
    for start in range(45000, 60000, 4):
        held = []
        try:
            for port in range(start, start + 4):
                sock = socket.socket()
                held.append(sock)
                sock.bind(("127.0.0.1", port))
        except OSError:
            continue
        else:
            break
        finally:
            for sock in held:
                sock.close()
    else:
        pytest.fail("No free test port range")
    monkeypatch.setenv("ANA_CODE_SERVER_PORT_START", str(start))
    monkeypatch.setenv("ANA_CODE_SERVER_PORT_END", str(start + 3))
    return executable


@pytest.fixture
def workspace(tmp_path):
    def make(name="project", **extra):
        path = tmp_path / name
        path.mkdir(exist_ok=True)
        return SimpleNamespace(id=name, path=str(path), conversation_of=None, parent_id=None, **extra)
    return make


@pytest.fixture
async def runtime(fake_binary):
    now = [0.0]
    active = set()
    manager = editors.WorkspaceCodeServers(clock=lambda: now[0], connections=lambda port: port in active,
                                          startup_seconds=2, monitor_seconds=3600)
    yield SimpleNamespace(manager=manager, now=now, active=active)
    await manager.close()


def capture(workspace):
    return json.loads((Path(workspace.path) / "capture.json").read_text())


async def test_lazy_launch_shared_environment_isolated_editor_state_and_reuse(runtime, workspace):
    manager = runtime.manager
    first, second = workspace("first"), workspace("second")
    assert manager.items == {} and manager.monitor is None
    assert not (Path(first.path) / "capture.json").exists()
    a = await manager.ensure(first)
    assert await manager.ensure(first) is a
    b = await manager.ensure(second)
    assert a.port != b.port
    assert a.password != b.password
    one, two = capture(first), capture(second)
    for record, entry, checkout in ((one, a, first), (two, b, second)):
        args = record["args"]
        assert args[-1] == checkout.path
        assert args[args.index("--bind-addr") + 1] == f"0.0.0.0:{entry.port}"
        assert args[args.index("--auth") + 1] == "password"
        for flag in ("--disable-telemetry", "--disable-update-check", "--disable-workspace-trust", "--ignore-last-opened"):
            assert flag in args
        assert entry.password not in " ".join(args)
        assert record["env"]["PASSWORD"] == entry.password
        assert record["env"] == {
            **process_env(), "PASSWORD": entry.password,
            "ANA_EDITOR_CONTEXT_SOCKET": entry.context.socket_path,
            "ANA_EDITOR_CONTEXT_ROOT": checkout.path,
        }
        assert Path(entry.context.socket_path).is_socket()
        assert Path(entry.context.socket_path).parent.stat().st_mode & 0o777 == 0o700
        assert entry.password not in repr(entry)
    args_a, args_b = one["args"], two["args"]
    assert args_a[args_a.index("--extensions-dir") + 1] == str(manager.root / "workspaces/first/extensions")
    assert args_b[args_b.index("--extensions-dir") + 1] == str(manager.root / "workspaces/second/extensions")
    assert args_a[args_a.index("--user-data-dir") + 1] == str(manager.root / "workspaces/first/user-data")
    assert args_b[args_b.index("--user-data-dir") + 1] == str(manager.root / "workspaces/second/user-data")


async def test_seed_settings_once_without_overwriting_user_edits(runtime, workspace):
    manager = runtime.manager
    first = workspace("first")
    await manager.ensure(first)
    settings = manager.root / "workspaces/first/user-data/User/settings.json"
    assert json.loads(settings.read_text()) == editors.DEFAULT_SETTINGS
    settings.write_text('{"editor.fontSize": 18}')
    (manager.root / "settings.json").write_text('{"editor.fontSize": 20}')
    await manager.stop_workspace(first.id)
    await manager.ensure(first)
    await manager.ensure(workspace("second"))
    assert json.loads(settings.read_text()) == {"editor.fontSize": 18}
    assert json.loads((manager.root / "workspaces/second/user-data/User/settings.json").read_text()) == {"editor.fontSize": 20}


async def test_legacy_extensions_are_independent_and_restart_preserves_edits(runtime, workspace):
    manager = runtime.manager
    legacy = manager.root / "extensions"
    extension = legacy / "fixture.theme-1.0.0"
    extension.mkdir(parents=True)
    (extension / "package.json").write_text('{"name": "theme"}')
    (extension / "linked.json").symlink_to(extension / "package.json")
    (legacy / "linked-extension").symlink_to(extension, target_is_directory=True)
    outside = Path(workspace("external-source").path)
    (outside / "package.json").write_text('{"name": "external"}')
    (legacy / "external-link").symlink_to(outside, target_is_directory=True)
    manifest = [{"identifier": {"id": "fixture.theme"}, "version": "1.0.0",
                 "location": {"scheme": "file", "path": str(extension), "fsPath": str(extension),
                              "external": extension.as_uri()},
                 "metadata": {"isPinned": True}},
                {"identifier": {"id": "fixture.linked"}, "version": "1.0.0", "relativeLocation": "external-link",
                 "location": {"scheme": "file", "path": str(outside)}}]
    (legacy / "extensions.json").write_text(json.dumps(manifest))
    first, second = workspace("first"), workspace("second")
    # Simulate an existing workspace, including its named profile and settings.
    user = manager.root / "workspaces/first/user-data/User"
    profile = user / "profiles/custom"
    profile.mkdir(parents=True)
    settings = '{"workbench.colorTheme": "Default Light Modern", "editor.fontSize": 19}'
    (user / "settings.json").write_text(settings)
    (profile / "settings.json").write_text(settings)
    (profile / "extensions.json").write_text(json.dumps(manifest))
    await manager.ensure(first)
    await manager.ensure(second)
    a = manager.root / "workspaces/first/extensions"
    b = manager.root / "workspaces/second/extensions"
    for copy in (a, b):
        assert not any(item.is_symlink() for item in copy.rglob("*"))
        for name in ("fixture.theme-1.0.0", "linked-extension"):
            assert (copy / name / "package.json").stat().st_ino != (extension / "package.json").stat().st_ino
        record = json.loads((copy / "extensions.json").read_text())[0]
        assert record["location"]["path"] == str(copy / extension.name)
        assert record["location"]["fsPath"] == str(copy / extension.name)
        assert record["location"]["external"] == (copy / extension.name).as_uri()
        assert record["metadata"] == {"isPinned": True}
        linked = json.loads((copy / "extensions.json").read_text())[1]
        assert linked["location"]["path"] == str(copy / "external-link")
        (copy / "external-link/package.json").write_text('{"name": "local"}')
        assert (outside / "package.json").read_text() == '{"name": "external"}'
    assert json.loads((profile / "extensions.json").read_text())[0]["location"]["path"] == str(a / extension.name)
    assert (user / "settings.json").read_text() == (profile / "settings.json").read_text() == settings
    (a / extension.name / "package.json").write_text('{"name": "changed"}')
    assert (b / extension.name / "package.json").read_text() == (extension / "package.json").read_text() == '{"name": "theme"}'
    shutil.rmtree(a / extension.name)  # uninstall in A
    (a / "extensions.json").write_text("[]")
    (a / "fixture.new-1.0.0").mkdir()  # install in A
    (user / "settings.json").write_text('{"workbench.colorTheme": "Default Dark Modern"}')
    await manager.close()
    reopened = editors.WorkspaceCodeServers(startup_seconds=2, monitor_seconds=3600)
    try:
        await reopened.ensure(first)
        await reopened.ensure(second)
        assert not (a / extension.name).exists()
        assert (a / "fixture.new-1.0.0").exists()
        assert not (b / "fixture.new-1.0.0").exists()
        assert (b / extension.name).exists() and extension.exists()
        assert (a / "extensions.json").read_text() == "[]"
        assert (legacy / "extensions.json").read_text() == json.dumps(manifest)
        assert json.loads((user / "settings.json").read_text())["workbench.colorTheme"] == "Default Dark Modern"
    finally:
        await reopened.close()


def test_failed_extension_seed_is_not_published_and_can_retry(fake_binary, monkeypatch):
    manager = editors.WorkspaceCodeServers()
    legacy = manager.root / "extensions"
    legacy.mkdir(parents=True)
    (legacy / "keep").write_text("legacy")
    real_copy = shutil.copytree

    def fail(source, destination, **kwargs):
        Path(destination).mkdir()
        (Path(destination) / "keep").write_text("partial")
        raise OSError("disk full")

    monkeypatch.setattr(editors.shutil, "copytree", fail)
    with pytest.raises(OSError, match="disk full"):
        manager._directories("project")
    target = manager.root / "workspaces/project/extensions"
    assert not target.exists()
    assert not list(target.parent.glob(".extensions-*"))
    monkeypatch.setattr(editors.shutil, "copytree", real_copy)
    assert manager._directories("project")[0] == target
    assert (target / "keep").read_text() == (legacy / "keep").read_text() == "legacy"


def test_existing_empty_extensions_are_authoritative_even_when_legacy_changes(fake_binary):
    manager = editors.WorkspaceCodeServers()
    extensions, _, _ = manager._directories("project")
    legacy = manager.root / "extensions"
    legacy.mkdir()
    (legacy / "later-install").write_text("legacy")
    reopened = editors.WorkspaceCodeServers()
    assert reopened._directories("project")[0] == extensions
    assert list(extensions.iterdir()) == []


async def test_concurrent_requests_start_one_process(runtime, workspace):
    project = workspace()
    entries = await asyncio.gather(*(runtime.manager.ensure(project) for _ in range(8)))
    assert all(entry is entries[0] for entry in entries)
    assert len(runtime.manager.items) == 1
    assert capture(project)["pid"] == entries[0].process.pid


async def test_max_instances_evicts_lru_and_invalidates_tickets(runtime, workspace):
    manager = runtime.manager
    first, second, third = workspace("first"), workspace("second"), workspace("third")
    a = await manager.ensure(first)
    token = manager.issue_ticket(first.id, a)
    runtime.now[0] = 1
    b = await manager.ensure(second)
    socket_path = Path(b.context.socket_path)
    b.context.begin(second.id)
    runtime.now[0] = 2
    await manager.ensure(first)
    runtime.now[0] = 3
    c = await manager.ensure(third)
    assert a.process.returncode is None and c.process.returncode is None
    assert b.process.returncode is not None
    assert not socket_path.exists() and not b.context.pending
    assert set(manager.items) == {first.id, third.id}
    assert await manager.consume_ticket(first.id, token) is a


async def test_idle_sweep_keeps_active_connections(runtime, workspace):
    manager = runtime.manager
    entry = await manager.ensure(workspace())
    runtime.now[0] = 100
    runtime.active.add(entry.port)
    await manager.sweep()
    assert entry.process.returncode is None and entry.last_used == 100
    runtime.active.clear()
    runtime.now[0] = 129
    await manager.sweep()
    assert entry.process.returncode is None
    runtime.now[0] = 130
    await manager.sweep()
    assert entry.process.returncode is not None and manager.items == {}


async def test_periodic_monitor_stops_idle_child(fake_binary, workspace):
    manager = editors.WorkspaceCodeServers(clock=lambda: 0, connections=lambda _: False, monitor_seconds=0.01)
    try:
        entry = await manager.ensure(workspace())
        entry.last_used = -manager.idle_seconds
        async with asyncio.timeout(2):
            while manager.items:
                await asyncio.sleep(0.01)
        assert entry.process.returncode is not None
    finally:
        await manager.close()


async def test_linux_connection_detector_with_real_socket():
    accepted = asyncio.Event()
    done = asyncio.Event()

    async def connected(reader, writer):
        accepted.set()
        await reader.read()
        writer.close()
        await writer.wait_closed()
        done.set()

    server = await asyncio.start_server(connected, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        assert not editors.has_connections(port)
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        await accepted.wait()
        assert editors.has_connections(port)
        writer.close()
        await writer.wait_closed()
        await done.wait()
        assert not editors.has_connections(port)
    finally:
        server.close()
        await server.wait_closed()


def test_connection_inspection_failure_preserves_active_editor(monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(Path, "read_text", denied)
    assert editors.has_connections(8320)


async def test_shutdown_and_workspace_stop_reap_children(runtime, workspace):
    manager = runtime.manager
    a = await manager.ensure(workspace("first"))
    b = await manager.ensure(workspace("second"))
    token = manager.issue_ticket(a.workspace_id, a)
    await manager.stop_workspace(a.workspace_id)
    assert a.process.returncode is not None and b.process.returncode is None
    assert token not in manager.tickets
    await manager.close()
    assert b.process.returncode is not None
    assert not manager.items and manager.monitor.done()
    with pytest.raises(HTTPException) as failure:
        await manager.ensure(workspace("third"))
    assert failure.value.status_code == 503


async def test_workspace_stop_signals_process_group_and_reaps_leader(runtime, workspace, monkeypatch):
    project = workspace()
    entry = await runtime.manager.ensure(project)
    real_killpg = os.killpg
    signals = []

    def kill_group(pid, sig):
        signals.append((pid, sig))
        real_killpg(pid, sig)

    monkeypatch.setattr(editors.os, "killpg", kill_group)
    await runtime.manager.stop_workspace(project.id)
    assert signals == [(entry.process.pid, signal.SIGTERM), (entry.process.pid, signal.SIGKILL)]
    assert entry.process.returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(entry.process.pid, 0)


@pytest.mark.parametrize("mode", ["fail", "hang"])
async def test_failed_start_is_cleaned_up(runtime, workspace, mode):
    project = workspace()
    (Path(project.path) / mode).touch()
    runtime.manager.startup_seconds = 0.3
    with pytest.raises(HTTPException) as failure:
        await runtime.manager.ensure(project)
    assert failure.value.status_code == 503
    assert "code-server" in failure.value.detail
    assert runtime.manager.items == {} and runtime.manager.tickets == {}
    with pytest.raises(ProcessLookupError):
        os.kill(capture(project)["pid"], 0)


async def test_cancelled_start_is_cleaned_up(runtime, workspace):
    project = workspace()
    (Path(project.path) / "hang").touch()
    task = asyncio.create_task(runtime.manager.ensure(project))
    while not (Path(project.path) / "capture.json").exists():
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.manager.items == {}
    with pytest.raises(ProcessLookupError):
        os.kill(capture(project)["pid"], 0)


async def test_port_exhaustion_skips_occupied_ports(runtime, workspace):
    manager = runtime.manager
    sock = socket.socket()
    sock.bind(("127.0.0.1", manager.ports.start))
    sock.listen()
    try:
        manager.ports = range(manager.ports.start, manager.ports.start + 2)
        entry = await manager.ensure(workspace("first"))
        assert entry.port == manager.ports.start + 1
        with pytest.raises(HTTPException) as failure:
            await manager.ensure(workspace("second"))
        assert failure.value.status_code == 503
        assert "포트" in failure.value.detail
    finally:
        sock.close()


@pytest.fixture
def api(fake_binary, workspace, monkeypatch):
    projects = {name: workspace(name) for name in ("project", "branch", "conversation")}
    projects["branch"].parent_id = "project"
    projects["conversation"].conversation_of = "project"
    now = [0.0]

    async def lookup(pool, workspace_id):
        return projects.get(workspace_id)

    monkeypatch.setattr(development, "get_workspace", lookup)

    @asynccontextmanager
    async def lifespan(app):
        app.state.pool = None
        app.state.workspace_code_servers = editors.WorkspaceCodeServers(clock=lambda: now[0])
        try:
            yield
        finally:
            await app.state.workspace_code_servers.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(development.router)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, manager=app.state.workspace_code_servers, now=now,
                              projects=projects)


def post(api, project="project", **kwargs):
    return api.client.post(f"/workspaces/{project}/development/code-server", **kwargs)


def test_api_no_key_required_missing_binary_and_unknown_workspace(api, monkeypatch):
    path = "/workspaces/project/development/code-server"
    assert post(api, "unknown").status_code == 404
    monkeypatch.setattr(editors.shutil, "which", lambda *a, **kw: None)
    response = api.client.post(path)
    assert response.status_code == 503
    assert "다시 빌드" in response.json()["detail"]
    assert not api.manager.items


class Form(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.form, self.password = {}, {}
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        if tag == "form":
            self.form = dict(attrs)
        if tag == "input":
            self.password = dict(attrs)


@pytest.mark.parametrize("hostname", ["localhost", "192.168.10.7", "testserver", "[::1]"])
def test_api_launch_single_use_correct_host_form_and_headers(api, hostname):
    assert api.manager.items == {}
    response = post(api, json={})
    assert response.status_code == 200 and set(response.json()) == {"url"}
    url = response.json()["url"]
    assert url.startswith("http://testserver/workspaces/project/development/code-server/launch?token=")
    entry = api.manager.items["project"]
    assert entry.password not in url and entry.password not in response.text
    # Exercise escaping independently of the URL-safe generated password.
    entry.password = '\"><script>&\' unsafe'
    response = api.client.get(url, headers={"host": hostname + ":8100"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert '<noscript><button type="submit">' in response.text
    assert 'document.getElementById("login").submit()' in response.text
    assert entry.password not in response.text
    parsed = Form(response.text)
    assert parsed.form["method"] == "post"
    assert parsed.form["action"] == f"http://{hostname}:{entry.port}/login?to=/"
    assert parsed.password == {"type": "hidden", "name": "password", "value": entry.password}
    assert api.client.get(url).status_code == 404


def test_api_resolves_conversation_owner_and_keeps_branch_checkout(api):
    url = post(api, "conversation").json()["url"]
    assert set(api.manager.items) == {"project"}
    assert "/conversation/" in url
    assert api.client.get(url.replace("/conversation/", "/project/")).status_code == 404
    assert api.client.get(url).status_code == 404
    branch_url = post(api, "branch").json()["url"]
    assert set(api.manager.items) == {"project", "branch"}
    assert capture(api.projects["branch"])["args"][-1] == api.projects["branch"].path
    assert api.client.get(branch_url).status_code == 200


def test_api_expired_or_dead_instance_launch_fails_without_restart(api):
    url = post(api).json()["url"]
    api.now[0] = 121
    assert api.client.get(url).status_code == 410
    url = post(api).json()["url"]
    entry = api.manager.items["project"]
    os.killpg(entry.process.pid, signal.SIGKILL)
    api.client.portal.call(entry.process.wait)
    response = api.client.get(url)
    assert response.status_code == 410 and "종료" in response.json()["detail"]
    assert response.headers["cache-control"] == "no-store"
    assert api.manager.items["project"] is entry


def test_api_failed_start_does_not_issue_ticket(api):
    (Path(api.projects["project"].path) / "fail").touch()
    response = post(api)
    assert response.status_code == 503
    assert not api.manager.items and not api.manager.tickets


def test_api_launch_does_not_submit_password_when_listener_is_gone(api, monkeypatch):
    url = post(api).json()["url"]
    monkeypatch.setattr(editors, "port_ready", AsyncMock(return_value=False))
    response = api.client.get(url)
    assert response.status_code == 410 and "종료" in response.json()["detail"]
    assert "password" not in response.text


def test_real_app_lifespan_is_lazy_and_closes_editors(fake_binary, workspace, monkeypatch):
    from apps.server.app import main

    @asynccontextmanager
    async def connection():
        yield SimpleNamespace(execute=AsyncMock())

    pool = SimpleNamespace(connection=connection, close=AsyncMock())

    @asynccontextmanager
    async def checkpointer(*args):
        yield SimpleNamespace(setup=AsyncMock())

    monkeypatch.setattr(main, "create_pool", AsyncMock(return_value=pool))
    for name in ("run_migrations", "run_audit_migrations", "run_secret_migrations", "run_workspace_migrations",
                 "run_schedules_migrations", "ensure_self_workspace"):
        monkeypatch.setattr(main, name, AsyncMock())
    monkeypatch.setattr(main.AsyncPostgresSaver, "from_conn_string", checkpointer)
    monkeypatch.setattr(main, "EmbeddingModel", Mock(return_value=SimpleNamespace(embed_one=lambda _: None)))
    monkeypatch.setattr(main, "build_graph", Mock())
    monkeypatch.setattr(main, "SecretCipher", Mock())
    monkeypatch.setattr(main.Tracer, "from_env", Mock())
    monkeypatch.setattr(main, "UsageTracker", Mock())
    monkeypatch.setattr(main, "start_discord_bridge", Mock(return_value=None))
    monkeypatch.setattr(main.scheduler, "start", Mock())
    monkeypatch.setattr(main.scheduler, "stop", AsyncMock())
    project = workspace()
    monkeypatch.setattr(development, "get_workspace", AsyncMock(return_value=project))
    app = FastAPI(lifespan=main.lifespan)
    app.include_router(development.router)
    with TestClient(app) as client:
        manager = app.state.workspace_code_servers
        assert manager.items == {} and manager.monitor is None
        response = client.post("/workspaces/project/development/code-server")
        assert response.status_code == 200
        entry = manager.items[project.id]
    assert manager.closed and not manager.items and entry.process.returncode is not None
    pool.close.assert_awaited_once()


def test_workspace_delete_closes_editors_including_project_branches(api, monkeypatch):
    from apps.server.app import main

    async def lookup(pool, workspace_id):
        return api.projects.get(workspace_id)

    async def forget(*args, **kwargs):
        return True

    async def no_op(*args, **kwargs):
        pass

    async def branches(*args):
        return [api.projects["branch"]]

    monkeypatch.setattr(main, "get_workspace", lookup)
    monkeypatch.setattr(main, "forget_workspace", forget)
    monkeypatch.setattr(main, "delete_branch", no_op)
    monkeypatch.setattr(main, "delete_project_branches", no_op)
    monkeypatch.setattr(main, "list_branches", branches)
    monkeypatch.setattr(main, "stop_workspace", no_op)
    api.client.app.add_api_route("/workspaces/{workspace_id}", main.delete_workspace, methods=["DELETE"])
    post(api)
    post(api, "branch")
    entries = list(api.manager.items.values())
    assert api.client.delete("/workspaces/conversation").status_code == 200
    assert len(api.manager.items) == 2
    assert api.client.delete("/workspaces/project").status_code == 200
    assert not api.manager.items
    assert all(entry.process.returncode is not None for entry in entries)
