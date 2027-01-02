"""Linking several ChatGPT accounts to the Codex CLI, and running with one.

Everything is synthetic: a fake `codex` on a private PATH plays both the
device login and `codex exec`. No network, no real credentials, no database."""
import asyncio
import json
import logging
import os
import stat
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from apps.server.app import codex_login, graph, main, websocket, workspace_files
from apps.server.app.codex_login import CodexLogins, parse_prompt
from apps.server.app.gate import reads_only
from packages.governance import codex_accounts
from packages.governance.codex_accounts import CodexAccountError, CodexAccounts
from packages.governance.session import GateRegistry
from packages.governance.workspace import agent_state_prefixes, escaping_paths
from packages.observability.codex_usage import default_codex_home
from packages.observability.limits import UsageTracker
from packages.orchestrator.cooldown import shared as cooldowns

SECRET = "synthetic-token"

FAKE_CODEX = '''#!%s
import json, os, pathlib, subprocess, sys, time
here = pathlib.Path(__file__).parent
mode = (here / "mode").read_text() if (here / "mode").exists() else "ok"
home = pathlib.Path(os.environ["CODEX_HOME"])

if sys.argv[1:3] == ["login", "--device-auth"]:
    (here / "login.json").write_text(json.dumps({"env": dict(os.environ), "pid": os.getpid()}))
    if mode == "silent":
        time.sleep(60)
    if mode == "crash":
        print("synthetic-token leaked by a broken CLI")
        sys.exit(1)
    url = {"evil": "https://auth.openai.com.evil.test/codex/device",
           "http": "http://auth.openai.com/codex/device"}.get(mode, "https://auth.openai.com/codex/device")
    out = ("\\nWelcome to Codex [v\\x1b[90m0.180.0\\x1b[0m]\\n\\n1. Open this link in your browser\\n"
           "   \\x1b[94m" + url + "\\x1b[0m\\n\\n2. Enter this one-time code \\x1b[90m(expires in 15 minutes)\\x1b[0m\\n"
           "   \\x1b[94mABCD-")
    sys.stdout.write(out); sys.stdout.flush(); time.sleep(0.05)
    print("12345\\x1b[0m\\n", flush=True)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (here / "child.pid").write_text(str(child.pid))
    while not (here / "approve").exists():
        time.sleep(0.02)
    who = (here / "approve").read_text()
    (here / "approve").unlink()
    if who == "deny":
        print("synthetic-token denied")
        sys.exit(1)
    if who != "nothing":
        (home / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {
            "access_token": "synthetic-token-" + who, "refresh_token": "synthetic-token-r-" + who}}))
    print("Successfully logged in synthetic-token")
    sys.exit(0)

resumed = sys.argv[sys.argv.index("resume") + 1] if "resume" in sys.argv else None
auth = json.loads((home / "auth.json").read_text())
thread = resumed or "thread-" + os.urandom(4).hex()
with (here / "exec.jsonl").open("a") as log:
    log.write(json.dumps({"home": str(home), "token": auth["tokens"]["access_token"], "resumed": resumed,
                          "prompt": sys.stdin.read(), "env": sorted(os.environ)}) + "\\n")
rollout = home / "sessions" / "2027" / "01" / "02" / ("rollout-2027-01-02T00-00-00-" + thread + ".jsonl")
rollout.parent.mkdir(parents=True, exist_ok=True)
rollout.write_text(json.dumps({"rate_limits": {"primary": {"used_percent": 40.0, "window_minutes": 300}}}) + "\\n")
print(json.dumps({"type": "thread.started", "thread_id": thread}), flush=True)
while (here / "hold").exists():
    time.sleep(0.02)
if mode == "limited":
    print(json.dumps({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}))
    sys.exit(1)
if mode == "token-error":
    token = auth["tokens"]["access_token"]
    print(json.dumps({"type": "turn.failed", "error": {"message": "Synthetic failure " + token}}))
    print("Synthetic failure " + token, file=sys.stderr)
    sys.exit(1)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
''' % sys.executable


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """The fake CLI's directory; files dropped in it steer its behavior."""
    directory = tmp_path / "bin"
    directory.mkdir()
    (directory / "codex").write_text(FAKE_CODEX)
    (directory / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    for name in ("CODEX_HOME", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return directory


@pytest.fixture
def source(tmp_path):
    """The machine's own ~/.codex, logged out until a test says otherwise."""
    directory = tmp_path / "host-codex"
    directory.mkdir()
    return directory


@pytest.fixture
def store(tmp_path, source, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("ANA_STATE_DIR", str(state))
    monkeypatch.setattr(websocket, "ANA_STATE_DIR", str(state))
    monkeypatch.setattr(websocket, "CODEX_SOURCE_HOME", str(source))
    monkeypatch.setattr(codex_accounts, "_RUNS", {})
    return CodexAccounts(state)


def log_in_host(source):
    (source / "auth.json").write_text(json.dumps(
        {"tokens": {"access_token": f"{SECRET}-host", "refresh_token": f"{SECRET}-r-host"}}
    ))


def link(store, source, name):
    """Adds an account the way a finished login does."""
    home = store.staging()
    (home / "auth.json").write_text(json.dumps(
        {"tokens": {"access_token": f"{SECRET}-{name}", "refresh_token": f"{SECRET}-r-{name}"}}
    ))
    store.add(name, home, source)
    home.rmdir()
    return store._load()["accounts"][-1]["id"]


@asynccontextmanager
async def api(store, source, **options):
    app = FastAPI()
    app.include_router(codex_login.router)
    app.state.codex_logins = CodexLogins(store, source, **options)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://ana/settings/codex") as client:
        client.logins = app.state.codex_logins
        try:
            yield client
        finally:
            await app.state.codex_logins.close()


async def finished(client, login_id):
    async with asyncio.timeout(10):
        while True:
            body = (await client.post("/login/status", json={"login_id": login_id})).json()
            if body["status"] != "pending":
                await asyncio.wait({client.logins.attempts[login_id].task})
                return body
            await asyncio.sleep(0.02)


async def log_in(client, cli, name):
    started = (await client.post("/login", json={"label": name})).json()
    (cli / "approve").write_text(name)
    assert await finished(client, started["login_id"]) == {"status": "completed"}


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def runs(cli):
    path = cli / "exec.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# --- login ---------------------------------------------------------------


async def test_two_accounts_are_linked_selected_and_survive_a_restart(cli, store, source, caplog):
    caplog.set_level(logging.DEBUG)
    bodies = []
    async with api(store, source) as client:
        response = await client.post("/login", json={"label": " 개인 "})
        started = response.json()
        assert response.headers["cache-control"] == "no-store"
        assert set(started) == {"login_id", "verification_url", "user_code", "expires_in"}
        assert started["verification_url"] == "https://auth.openai.com/codex/device"
        assert started["user_code"] == "ABCD-12345"
        assert 800 < started["expires_in"] <= 900
        pending = await client.post("/login/status", json={"login_id": started["login_id"]})
        assert pending.json() == {"status": "pending"}
        (cli / "approve").write_text("one")
        assert await finished(client, started["login_id"]) == {"status": "completed"}

        # Nothing else was usable, so the first login is put to work at once.
        first = (await client.get("/accounts")).json()
        assert first["active_id"] == first["accounts"][1]["id"]
        assert [(a["label"], a["available"]) for a in first["accounts"]] == [
            ("서버 기본 로그인", False), ("개인", True)]

        await log_in(client, cli, "two")
        second = (await client.get("/accounts")).json()
        assert second["active_id"] == first["active_id"]  # never switched silently
        other = second["accounts"][2]["id"]
        switched = await client.put("/active", json={"id": other})
        assert switched.json()["active_id"] == other
        bodies += [response.text, pending.text, switched.text]

    async with api(CodexAccounts(store.state_dir), source) as client:
        restarted = (await client.get("/accounts")).json()
        assert restarted == switched.json()

    homes = [store.home(a["id"]) for a in restarted["accounts"][1:]]
    tokens = [json.loads((home / "auth.json").read_text())["tokens"]["access_token"] for home in homes]
    assert tokens == [f"{SECRET}-one", f"{SECRET}-two"]
    for path in (store.root, *homes):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    for path in (store.registry, *(home / "auth.json" for home in homes)):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list((store.root / "pending").iterdir()) == []
    assert list(source.iterdir()) == []
    for text in (*bodies, caplog.text, store.registry.read_text()):
        assert SECRET not in text
    assert "ABCD-12345" not in caplog.text


async def test_the_login_process_gets_no_server_secrets(cli, store, source, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    async with api(store, source) as client:
        await log_in(client, cli, "one")
    env = json.loads((cli / "login.json").read_text())["env"]
    assert env["HOME"] == env["CODEX_HOME"] != str(source)
    assert env["CODEX_HOME"].startswith(str(store.root / "pending"))
    assert not {"DATABASE_URL", "OPENAI_API_KEY"} & set(env)


async def test_a_working_host_login_is_not_displaced(cli, store, source):
    log_in_host(source)
    before = (source / "auth.json").read_bytes()
    async with api(store, source) as client:
        await log_in(client, cli, "one")
        body = (await client.get("/accounts")).json()
    assert body["active_id"] == "host"
    assert body["accounts"][0]["available"] is True
    assert (source / "auth.json").read_bytes() == before
    assert [p.name for p in source.iterdir()] == ["auth.json"]


@pytest.mark.parametrize("mode", ["evil", "http", "crash"])
async def test_an_untrusted_or_broken_login_is_refused_without_its_output(cli, store, source, caplog, mode):
    (cli / "mode").write_text(mode)
    async with api(store, source) as client:
        response = await client.post("/login", json={"label": "one"})
        assert response.status_code == 502
        assert set(response.json()) == {"detail"}
        assert SECRET not in response.text + caplog.text
        assert "evil" not in response.text
        assert client.logins.attempts == {}
    assert not alive(json.loads((cli / "login.json").read_text())["pid"])
    assert list((store.root / "pending").iterdir()) == []


async def test_a_cli_that_says_nothing_or_is_missing_ends_the_request(cli, store, source, monkeypatch):
    monkeypatch.setattr(codex_login, "START_TIMEOUT_SECONDS", 0.5)
    (cli / "mode").write_text("silent")
    async with api(store, source) as client:
        assert (await client.post("/login", json={"label": "one"})).status_code == 504
        assert not alive(json.loads((cli / "login.json").read_text())["pid"])
        client.logins.executable = str(cli / "absent")
        assert (await client.post("/login", json={"label": "one"})).status_code == 503


@pytest.mark.parametrize("answer", ["deny", "nothing"])
async def test_a_refused_login_adds_nothing(cli, store, source, answer):
    async with api(store, source) as client:
        started = (await client.post("/login", json={"label": "one"})).json()
        (cli / "approve").write_text(answer)
        body = await finished(client, started["login_id"])
        assert body["status"] == "failed" and body["message"]
        assert SECRET not in json.dumps(body)
        assert len((await client.get("/accounts")).json()["accounts"]) == 1


async def test_cancelling_reaps_the_cli_and_its_child(cli, store, source):
    async with api(store, source) as client:
        started = (await client.post("/login", json={"label": "one"})).json()
        async with asyncio.timeout(5):
            while not (cli / "child.pid").exists():
                await asyncio.sleep(0.01)
        cancelled = await asyncio.gather(
            *(client.delete(f"/login/{started['login_id']}") for _ in range(2)))
        assert [r.status_code for r in cancelled] == [204, 204]
        assert cancelled[0].headers["cache-control"] == "no-store"
        pids = json.loads((cli / "login.json").read_text())["pid"], int((cli / "child.pid").read_text())
        assert not any(alive(pid) for pid in pids)
        assert list((store.root / "pending").iterdir()) == []
        assert (await client.delete("/login/unknown")).status_code == 204
        assert (await client.post("/login/status", json={"login_id": "unknown"})).status_code == 404


async def test_cancelled_start_reaps_a_cli_launched_before_its_handle_returns(cli, store, source, monkeypatch):
    create = asyncio.create_subprocess_exec
    launched = asyncio.Event()
    release = asyncio.Event()
    process = None

    async def delayed_handle(*args, **kwargs):
        nonlocal process
        process = await create(*args, **kwargs)
        launched.set()
        await release.wait()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_handle)
    async with api(store, source) as client, asyncio.timeout(5):
        request = asyncio.create_task(client.post("/login", json={"label": "one"}))
        await launched.wait()
        request.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not alive(process.pid)
        assert list((store.root / "pending").iterdir()) == []


async def test_an_unanswered_code_expires(cli, store, source, monkeypatch):
    monkeypatch.setattr(codex_login, "parse_prompt", lambda text: ("ABCD-12345", 0.3) if "12345" in text else None)
    async with api(store, source) as client:
        started = (await client.post("/login", json={"label": "one"})).json()
        assert (await finished(client, started["login_id"]))["status"] == "expired"
    assert not alive(json.loads((cli / "login.json").read_text())["pid"])


async def test_simultaneous_logins_are_bounded(cli, store, source):
    async with api(store, source) as client:
        responses = await asyncio.gather(
            *(client.post("/login", json={"label": str(n)}) for n in range(5)))
        assert sorted(r.status_code for r in responses) == [200, 200, 200, 429, 429]
        started = next(r.json() for r in responses if r.status_code == 200)
        await client.delete(f"/login/{started['login_id']}")
        assert (await client.post("/login", json={"label": "again"})).status_code == 200
    # Closing the server takes the rest with it.
    assert list((store.root / "pending").iterdir()) == []


def test_logins_orphaned_by_a_crash_are_deleted_at_startup(store, source):
    orphan = store.staging()
    (orphan / "auth.json").write_text(SECRET)
    CodexLogins(store, source)
    assert not orphan.exists()


def test_restart_recovers_removal_interrupted_before_the_registry_write(store, source):
    log_in_host(source)
    account = link(store, source, "one")
    detached = store.root / "pending" / f"remove-{account}" / "home"
    detached.parent.mkdir()
    store.home(account).rename(detached)

    CodexLogins(store, source)
    assert store.usable(account)
    assert not detached.parent.exists()

    removed = store.remove(account)
    assert removed.exists()
    CodexLogins(store, source)
    assert not removed.exists()
    assert len(store.describe(source)["accounts"]) == 1


def test_the_prompt_is_only_read_once_complete():
    text = ("1. Open\r\n \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\r\n"
            "2. code \x1b[90m(expires in 10 minutes)\x1b[0m\r\n  \x1b[94mWXYZ-98765\x1b[0m\r\n")
    assert parse_prompt(text[:-2]) is None
    assert parse_prompt(text) == ("WXYZ-98765", 600)
    for url in ("https://auth.openai.com@evil.test/codex/device", "https://auth.openai.com/codex/device?x=1"):
        with pytest.raises(CodexAccountError):
            parse_prompt(text.replace("https://auth.openai.com/codex/device", url))


# --- accounts ------------------------------------------------------------


async def test_refusals_are_short_korean_sentences(store, source):
    account = link(store, source, "one")
    async with api(store, source) as client:
        assert store.active().id == account
        cases = [
            (await client.delete(f"/accounts/{account}"), 409),
            (await client.delete("/accounts/host"), 409),
            (await client.delete("/accounts/..%2F..%2Fetc"), 404),
            (await client.delete(f"/accounts/{'0' * 32}"), 404),
            (await client.put("/active", json={"id": "../../etc"}), 404),
            (await client.put("/active", json={"id": [SECRET]}), 422),
            (await client.post("/login", json={"label": "  "}), 422),
            (await client.post("/login", json={"label": "a\nb"}), 422),
        ]
        for response, status in cases[:2] + cases[3:]:
            assert response.status_code == status, response.text
            assert response.headers["cache-control"] == "no-store"
            assert any("가" <= char <= "힣" for char in response.json()["detail"])
            assert SECRET not in response.text and str(store.root) not in response.text
        assert cases[2][0].status_code == 404

        (store.home(account) / "auth.json").unlink()
        await client.put("/active", json={"id": "host"})
        assert (await client.get("/accounts")).json()["accounts"][1]["available"] is False
        assert (await client.put("/active", json={"id": account})).status_code == 409
        removed = await client.delete(f"/accounts/{account}")
        assert removed.json()["active_id"] == "host" and len(removed.json()["accounts"]) == 1
        assert not store.home(account).exists()


async def test_a_damaged_list_is_reported_and_never_overwritten(store, source, cli):
    log_in_host(source)
    link(store, source, "one")
    store.registry.write_text("{broken")
    async with api(store, source) as client:
        response = await client.get("/accounts")
        assert response.status_code == 500 and "detail" in response.json()
        assert (await client.put("/active", json={"id": "host"})).status_code == 500
    assert store.registry.read_text() == "{broken"
    # Nor does work quietly move to the host login.
    events = [e async for e in websocket.build_codex_adapter("gate").run_stream("hi")]
    assert [e.type for e in events] == ["error"]
    assert runs(cli) == []


def test_links_in_the_store_are_not_followed(store, source, tmp_path):
    account = link(store, source, "one")
    auth = store.home(account) / "auth.json"
    outside = tmp_path / "outside.json"
    auth.rename(outside)
    auth.symlink_to(outside)
    assert store.describe(source)["accounts"][1]["available"] is False

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    linked = CodexAccounts(tmp_path / "other-state")
    linked.state_dir.mkdir()
    linked.root.symlink_to(elsewhere)
    with pytest.raises(CodexAccountError):
        linked.staging()
    assert list(elsewhere.iterdir()) == []

    homes = store.root / "homes"
    moved = tmp_path / "outside-homes"
    homes.rename(moved)
    homes.symlink_to(moved)
    assert not store.usable(account)
    store.select("host")
    with pytest.raises(CodexAccountError):
        store.remove(account)
    assert (moved / account / "auth.json").is_symlink()


def test_agents_need_approval_to_read_stored_credentials(store, source, tmp_path):
    account = link(store, source, "one")
    home = store.home(account)

    def escapes(path):
        call = {"file_path": str(path)}
        assert reads_only("Read", call)
        return bool(escaping_paths(call, tmp_path / "project", extra_allowed=agent_state_prefixes()))

    assert escapes(home / "auth.json")
    assert escapes(home / "sessions" / ".." / "auth.json")
    assert escapes(store.registry)
    assert escapes(store.root / "pending" / "x" / "auth.json")
    assert escapes(home / "sessions" / "rollout-a.jsonl")
    assert not escapes(store.state_dir / "codex_home" / "sessions" / "rollout-a.jsonl")


async def test_workspace_files_hide_the_credential_store(store, source, monkeypatch):
    account = link(store, source, "one")
    checkout = store.state_dir

    async def workspace(_pool, _id):
        return SimpleNamespace(path=checkout)

    monkeypatch.setattr(workspace_files, "get_workspace", workspace)
    monkeypatch.setattr(workspace_files, "_git_changes", lambda _root: ({}, False))
    app = FastAPI()
    app.state.pool = None
    app.include_router(workspace_files.router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://ana") as client:
        listing = await client.get("/workspaces/x/files")
        assert listing.status_code == 200 and listing.json()["entries"] == []
        relative = (store.home(account) / "auth.json").relative_to(checkout)
        content = await client.get("/workspaces/x/files/content", params={"path": str(relative)})
        assert content.status_code == 404 and SECRET not in content.text


# --- execution -----------------------------------------------------------


@asynccontextmanager
async def runner_for(monkeypatch, tmp_path, tracker=None, container=None):
    async def no_secrets(_pool, _cipher):
        return []

    monkeypatch.setattr(websocket, "load_secrets", no_secrets)
    monkeypatch.setattr(websocket, "enabled_agents", lambda: ["codex"])
    monkeypatch.setattr(websocket, "build_transcript", lambda: None)
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    state = SimpleNamespace(
        gate_registry=GateRegistry(), pool=None, secret_cipher=object(), graph=None,
        tracer=None, usage_tracker=tracker, embedding_model=None,
    )
    runner = await websocket._build_runner(
        SimpleNamespace(state=state), thread_id="codex-accounts", workspace_dir=str(project),
        workspace_name="test", secret_env={"CODEX_API_KEY": "sk-other"}, registered_secrets=[],
        container_prefix=["docker", "exec", "x"] if container else None,
        container_spec=container, container_error="",
    )
    try:
        yield runner.config["configurable"]
    finally:
        await runner.close()


async def turn(configurable, session_id=None, tracker=None):
    """One lead attempt through the same functions a graph turn uses."""
    adapter = graph._resolve_adapter(configurable, "codex")
    outcome = graph._TurnOutcome(session_id=session_id)
    await graph._stream_turn(
        adapter, outcome=outcome, prompt="hi", agent="codex", session_id=session_id,
        writer=lambda _frame: None, base_cost_usd=0.0, base_tokens=0,
        rate_limit_utilization=1.0, usage_tracker=tracker,
    )
    return outcome


async def test_an_open_conversation_follows_the_selected_account(cli, store, source, monkeypatch, tmp_path):
    log_in_host(source)
    one, two = link(store, source, "one"), link(store, source, "two")
    async with runner_for(monkeypatch, tmp_path) as configurable:
        on_host = await turn(configurable)
        store.select(one)
        on_one = await turn(configurable, on_host.session_id)
        again = await turn(configurable, on_one.session_id)
        store.select(two)
        await turn(configurable, again.session_id)
        worker = configurable["worker_factory"]("codex")
        worker_run = await graph._run_worker(worker, "work", session_id=on_one.session_id)
        assert not worker_run.failed and worker_run.output == "ok"
        store.select("host")
        await turn(configurable, on_host.session_id)

    log = runs(cli)
    assert [r["token"].removeprefix(f"{SECRET}-") for r in log] == ["host", "one", "one", "two", "two", "host"]
    # A session is only resumed under the account that recorded it.
    assert [r["resumed"] for r in log] == [
        None, None, on_one.session_id, None, None, on_host.session_id]
    assert [r["home"] for r in log[1:4]] == [str(store.home(one))] * 2 + [str(store.home(two))]
    for entry in log[1:5]:
        assert "CODEX_API_KEY" not in entry["env"]
        assert {"ANA_GATE_TOKEN", "ANA_GATE_URL"} <= set(entry["env"])
    assert "CODEX_API_KEY" in log[0]["env"]  # the host setup is left as it was
    hooks = json.loads((store.home(one) / "hooks.json").read_text())
    assert hooks["hooks"]["PreToolUse"]
    assert worker.account.id == two and worker.mcp_args
    args = worker._build_args("hi", None)
    assert 'forced_login_method="chatgpt"' in args
    assert f'sqlite_home="{store.home(two)}"' in args
    assert "features.hooks=true" in args


async def test_a_switch_does_not_touch_a_running_turn_and_removal_waits(cli, store, source, monkeypatch, tmp_path):
    one, two = link(store, source, "one"), link(store, source, "two")
    (cli / "hold").touch()
    tracker = UsageTracker()
    async with api(store, source) as client, runner_for(monkeypatch, tmp_path) as configurable:
        running = asyncio.create_task(turn(configurable, tracker=tracker))
        async with asyncio.timeout(10):
            while not runs(cli):
                await asyncio.sleep(0.02)
        await client.put("/active", json={"id": two})
        refused = await client.delete(f"/accounts/{one}")
        assert refused.status_code == 409 and store.home(one).exists()
        assert graph._resolve_adapter(configurable, "codex").account.id == two

        (cli / "hold").unlink()
        assert (await running).response_text == "ok"
        # The finished run's limits are the old account's, not the new one's.
        assert "codex" not in tracker._reported
        assert (await client.delete(f"/accounts/{one}")).status_code == 200
        assert not store.home(one).exists()
    assert runs(cli)[0]["token"] == f"{SECRET}-one"


async def test_an_unusable_account_fails_instead_of_using_another(cli, store, source, monkeypatch, tmp_path):
    log_in_host(source)
    one = link(store, source, "one")
    store.select(one)
    (store.home(one) / "auth.json").unlink()
    async with runner_for(monkeypatch, tmp_path) as configurable:
        outcome = await turn(configurable)
    assert "계정" in outcome.error_text
    assert runs(cli) == []


async def test_managed_codex_errors_redact_credentials(cli, store, source, monkeypatch, tmp_path):
    link(store, source, "one")
    (cli / "mode").write_text("token-error")
    async with runner_for(monkeypatch, tmp_path) as configurable:
        adapter = graph._resolve_adapter(configurable, "codex")
        errors = [event async for event in adapter.run_stream("hi") if event.is_error]
    assert len(errors) == 2
    assert all("[REDACTED]" in event.text and SECRET not in event.text for event in errors)


def test_without_accounts_codex_runs_exactly_as_before(store, source, monkeypatch):
    log_in_host(source)
    gated = websocket.build_codex_adapter("gate", extra_env={"CODEX_API_KEY": "k"})
    assert gated.env["CODEX_HOME"] == str(store.state_dir / "codex_home")
    assert (store.state_dir / "codex_home" / "auth.json").is_symlink()
    assert gated.env["CODEX_API_KEY"] == "k"
    assert gated.can_resume("anything")
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("ANA_GOVERNANCE", "off")
    assert "CODEX_HOME" not in websocket.build_codex_adapter("gate").env
    assert not store.root.exists()


async def test_a_workspace_container_gets_the_selected_home(store, source, monkeypatch, tmp_path):
    from packages.orchestrator.containers import ContainerSpec

    log_in_host(source)
    one = link(store, source, "one")
    spec = ContainerSpec(workspace_id="demo", workspace_path=str(tmp_path), image="x")

    def homes(adapter):
        assert adapter.command_prefix[-1] == spec.name
        return [part for part in adapter.command_prefix if part.startswith("CODEX_HOME=")]

    async with runner_for(monkeypatch, tmp_path, container=spec) as configurable:
        assert homes(graph._resolve_adapter(configurable, "codex")) == [
            f"CODEX_HOME={store.state_dir / 'codex_home'}"]
        store.select(one)
        adapter = graph._resolve_adapter(configurable, "codex")
        assert homes(adapter) == [f"CODEX_HOME={store.home(one)}"]
        store.select("host")
        replaced = websocket._replacement_lead_adapters({"codex": adapter}, "gate", {}, str(tmp_path))
        assert homes(replaced["codex"]) == [f"CODEX_HOME={store.state_dir / 'codex_home'}"]


def test_usage_follows_the_selected_account(store, source):
    log_in_host(source)
    one = link(store, source, "one")
    host_home = default_codex_home()
    store.select(one)
    assert default_codex_home() == store.home(one) != host_home

    tracker = UsageTracker()
    tracker.record_reported_windows("codex", {"five_hour": {"utilization": 0.9}})
    tracker.record_reported_windows("claude", {"five_hour": {"utilization": 0.5}})
    cooldowns().trip("codex/gpt", seconds=60)
    cooldowns().trip("kimi/k3", seconds=60)
    main.codex_account_switched(tracker)
    assert set(tracker._reported) == set(UsageTracker()._reported) == {"claude"}
    assert not cooldowns().resting("codex/gpt") and cooldowns().resting("kimi/k3")


def test_the_server_exposes_the_settings_routes():
    paths = main.app.openapi()["paths"]
    assert set(paths["/settings/codex/accounts"]) == {"get"}
    assert set(paths["/settings/codex/active"]) == {"put"}
    assert set(paths["/settings/codex/accounts/{account_id}"]) == {"delete"}
    assert set(paths["/settings/codex/login"]) == set(paths["/settings/codex/login/status"]) == {"post"}
    assert set(paths["/settings/codex/login/{login_id}"]) == {"delete"}
