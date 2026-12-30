"""Real temporary Git worktrees and a mocked chat/API. No external services."""

import asyncio
import json
import os
import sqlite3
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from starlette.websockets import WebSocketDisconnect

from apps.server.app import message_checkpoints as checkpoints, websocket
from apps.server.app.runners import RunnerRegistry, TurnRunner
from apps.server.app.workspace_processes import WorkspaceProcesses
from packages.governance.session import GateRegistry
from packages.orchestrator.workspaces import Workspace


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / ".gitignore").write_text("ignored.txt\n")
    (root / "file.txt").write_text("committed\n")
    (root / "nested").mkdir()
    (root / "nested/removed.txt").write_text("remember me\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")
    return checkpoints.Scope("project", "chat", root), checkpoints.MessageCheckpoints(tmp_path / "private")


def record(scope, store, change, secrets=()):
    turn = uuid4().hex
    store.capture_before(scope, turn, secrets)
    change()
    store.capture_after(scope, turn, secrets)
    return turn


def test_dirty_staged_new_and_deleted_files_survive_restart(checkout):
    scope, store = checkout
    root = scope.root
    (root / "file.txt").write_text("staged\n")
    git(root, "add", "file.txt")
    (root / "file.txt").write_text("user dirty baseline\n")
    (root / "existing untracked.txt").write_text("keep my dirty file\n")
    (root / "ignored.txt").write_text("private ignored content\n")
    (root / ".env.local").write_text("private env content\n")
    index = (root / ".git/index").read_bytes()

    def edit():
        (root / "file.txt").write_text("agent edit\n")
        (root / "file.txt").chmod(0o755)
        (root / "nested/removed.txt").unlink()
        (root / "nested").rmdir()
        (root / "new file.txt").write_text("new file\n")
        (root / "existing untracked.txt").unlink()
        (root / "ignored.txt").write_text("updated ignored content\n")

    turn = record(scope, store, edit)
    store = checkpoints.MessageCheckpoints(store.directory)
    preview = store.preview(scope, turn)
    assert preview["status"] == "ready"
    assert {x["path"]: x["action"] for x in preview["changes"]} == {
        "file.txt": "modify", "nested/removed.txt": "create", "new file.txt": "delete",
        "existing untracked.txt": "create",
    }
    assert "+user dirty baseline" in preview["changes"][1]["diff"]
    assert "private" not in store.directory.joinpath("messages.sqlite3").read_bytes().decode(errors="ignore")
    assert store.directory.stat().st_mode & 0o777 == 0o700
    assert (store.directory / "messages.sqlite3").stat().st_mode & 0o777 == 0o600

    assert store.restore(scope, turn) == 4
    assert (root / "file.txt").read_text() == "user dirty baseline\n"
    assert not (root / "file.txt").stat().st_mode & 0o111
    assert (root / "nested/removed.txt").read_text() == "remember me\n"
    assert not (root / "new file.txt").exists()
    assert (root / "existing untracked.txt").read_text() == "keep my dirty file\n"
    assert (root / "ignored.txt").read_text() == "updated ignored content\n"
    assert (root / ".git/index").read_bytes() == index
    assert not list(root.rglob(".ana-restore-*"))
    assert store.preview(scope, turn)["status"] == "restored"
    with pytest.raises(checkpoints.CheckpointError):
        store.restore(scope, turn)


@pytest.mark.parametrize("source", ["root", "nested", "ignored directory", "info", "core.excludesFile", "xdg"])
def test_ignore_rule_changes_cannot_expose_existing_files_to_restore(checkout, tmp_path, monkeypatch, source):
    scope, store = checkout
    root = scope.root
    path = root / "ignored.txt"
    rules = root / ".gitignore"
    pattern = "ignored.txt\n"
    if source == "nested":
        path = root / "nested/private.txt"
        rules = root / "nested/.gitignore"
        pattern = "private.txt\n"
    elif source == "ignored directory":
        path = root / "opaque/deep/private.txt"
        path.parent.mkdir(parents=True)
        pattern = "opaque/\n"
    elif source == "info":
        path = root / "local.txt"
        rules = root / ".git/info/exclude"
        pattern = "local.txt\n"
    elif source == "core.excludesFile":
        path = root / "global.txt"
        rules = tmp_path / "global-excludes"
        pattern = "global.txt\n"
        git(root, "config", "core.excludesFile", str(rules))
    elif source == "xdg":
        path = root / "global.txt"
        rules = tmp_path / "config/git/ignore"
        rules.parent.mkdir(parents=True)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(rules.parent.parent))
        monkeypatch.setenv("HOME", str(tmp_path))
        pattern = "global.txt\n"
    rules.write_text(pattern)
    path.write_text("formerly ignored private payload\n")
    assert git(root, "check-ignore", "--", str(path)).strip()
    read = checkpoints._read

    def no_ignored_content(fd, name, *args, exclude=False):
        assert name != path.name or exclude
        return read(fd, name, *args, exclude=exclude)

    monkeypatch.setattr(checkpoints, "_read", no_ignored_content)

    def edit():
        rules.write_text("")
        (root / "file.txt").write_text("agent edit\n")

    turn = record(scope, store, edit)
    assert store.preview(scope, turn)["status"] == "unavailable"
    assert b"formerly ignored private payload" not in (store.directory / "messages.sqlite3").read_bytes()
    with pytest.raises(checkpoints.CheckpointError):
        store.restore(scope, turn)
    assert path.read_text() == "formerly ignored private payload\n"
    assert (root / "file.txt").read_text() == "agent edit\n"


def test_new_paths_restore_without_traversing_ignored_trees(checkout, monkeypatch):
    scope, store = checkout
    root = scope.root
    (root / ".gitignore").write_text("opaque/\n")
    opaque = root / "opaque"
    opaque.mkdir()
    for i in range(20):
        (opaque / str(i)).touch()
    monkeypatch.setattr(checkpoints, "MAX_DIRECTORY_ENTRIES", 10)
    new_dir = root / "new/deep"
    new_files = [root / "nested/new.txt", new_dir / "new.txt"]

    def edit():
        new_dir.mkdir(parents=True)
        for path in new_files:
            path.write_text("new content\n")

    turn = record(scope, store, edit)
    assert store.preview(scope, turn)["status"] == "ready"
    assert store.restore(scope, turn) == 2
    assert all(not path.exists() for path in new_files)
    assert len(list(opaque.iterdir())) == 20


@pytest.mark.parametrize("pending", [True, False])
def test_legacy_checkpoints_cannot_restore_deletions_without_absence_proof(checkout, pending):
    scope, store = checkout
    turn = uuid4().hex
    store.capture_before(scope, turn, ())
    path = scope.root / "new.txt"
    path.write_text("must stay\n")
    if not pending:
        store.capture_after(scope, turn, ())
    with sqlite3.connect(store.directory / "messages.sqlite3") as conn:
        if pending:
            baseline = json.loads(conn.execute("SELECT baseline FROM checkpoints").fetchone()[0])
            del baseline["inventory"]
            conn.execute("UPDATE checkpoints SET baseline=?", (json.dumps(baseline),))
        else:
            identity = json.loads(conn.execute("SELECT git FROM checkpoints").fetchone()[0])
            conn.execute("UPDATE checkpoints SET git=?", (json.dumps(identity[:2]),))
    if pending:
        store.capture_after(scope, turn, ())
    preview = store.preview(scope, turn)
    assert preview["status"] == ("unavailable" if pending else "conflict")
    assert preview["reason"] == checkpoints.ABSENCE_REQUIRED
    with pytest.raises(checkpoints.CheckpointError):
        store.restore(scope, turn)
    assert path.read_text() == "must stay\n"


@pytest.mark.parametrize("subsequent", ["rewrite", "same bytes", "symlink", "index", "ignore rule"])
def test_conflict_preflight_never_applies_other_changes(checkout, tmp_path, subsequent):
    scope, store = checkout
    root = scope.root
    original = root / "nested/removed.txt"
    outside = tmp_path / "outside.txt"
    outside.write_text("outside original\n")

    def edit():
        (root / "file.txt").write_text("new file content\n")
        original.write_text("new nested content\n")

    turn = record(scope, store, edit)
    if subsequent == "rewrite":
        original.write_text("user edited again\n")
    elif subsequent == "same bytes":
        copy = root / "same.txt"
        copy.write_bytes(original.read_bytes())
        copy.replace(original)
    elif subsequent == "symlink":
        original.unlink()
        original.symlink_to(outside)
    elif subsequent == "index":
        git(root, "add", "nested/removed.txt")
    else:
        (root / ".git/info/exclude").write_text("nested/removed.txt\n")
    with pytest.raises(checkpoints.CheckpointError):
        store.restore(scope, turn)
    assert (root / "file.txt").read_text() == "new file content\n"
    assert outside.read_text() == "outside original\n"
    assert store.preview(scope, turn)["status"] == "conflict"


def test_unsupported_changes_and_repository_state_make_restore_unavailable(checkout):
    scope, store = checkout
    root = scope.root
    (root / "binary").write_bytes(b"\0\1")
    (root / "big.txt").write_bytes(b"x" * (checkpoints.MAX_FILE_BYTES + 1))
    (root / "token.txt").write_text("synthetic-known-secret\n")
    (root / "id_ed25519").write_text("synthetic-private-key\n")
    turn = record(scope, store, lambda: (root / "binary").write_bytes(b"\0\2"), (b"synthetic-known-secret",))
    assert store.preview(scope, turn)["status"] == "unavailable"
    storage = (store.directory / "messages.sqlite3").read_bytes()
    assert b"synthetic-known-secret" not in storage and b"synthetic-private-key" not in storage
    assert b"id_ed25519" not in storage
    turn = record(scope, store, lambda: git(root, "add", "token.txt"))
    assert store.preview(scope, turn)["status"] == "unavailable"


def test_wrong_scope_pending_overlap_and_retention(checkout, monkeypatch):
    scope, store = checkout
    turn = uuid4().hex
    store.capture_before(scope, turn, ())
    restarted = checkpoints.MessageCheckpoints(store.directory)
    assert restarted.preview(scope, turn)["status"] == "pending"
    for wrong in (
        checkpoints.Scope("another-project", scope.thread, scope.root),
        checkpoints.Scope(scope.workspace, "another-chat", scope.root),
        checkpoints.Scope(scope.workspace, scope.thread, scope.root.parent / "different-checkout"),
    ):
        with pytest.raises(HTTPException, match="404"):
            restarted.preview(wrong, turn)
    store.enter_turn(scope.root, turn)
    other = uuid4().hex
    store.enter_turn(scope.root, other)
    store.leave_turn(scope.root, other)
    store.capture_after(scope, turn, (), blocked=lambda: turn in store.overlaps)
    store.leave_turn(scope.root, turn)
    assert restarted.preview(scope, turn)["status"] == "unavailable"
    monkeypatch.setattr(checkpoints, "KEEP_CHECKPOINTS", 1)
    newer = record(scope, store, lambda: None)
    assert restarted.preview(scope, newer)["changes"] == []
    with pytest.raises(HTTPException, match="404"):
        restarted.preview(scope, turn)


def test_mid_restore_race_retains_new_user_work_and_recovery(checkout, monkeypatch):
    scope, store = checkout
    target = scope.root / "file.txt"
    turn = record(scope, store, lambda: target.write_text("agent edit\n"))
    rename = os.rename

    def racing_rename(src, dst, *, src_dir_fd, dst_dir_fd):
        target.write_text("concurrent user edit\n")
        rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(checkpoints.os, "rename", racing_rename)
    with pytest.raises(checkpoints.CheckpointError, match="복구 폴더"):
        store.restore(scope, turn)
    assert target.read_text() == "concurrent user edit\n"
    scratch, = scope.root.glob(".ana-restore-*")
    assert (scratch / "before").read_text() == "committed\n"
    assert (scratch / "after").read_text() == "concurrent user edit\n"
    restarted = checkpoints.MessageCheckpoints(store.directory)
    assert restarted.preview(scope, turn)["status"] == "recovery"
    with pytest.raises(checkpoints.CheckpointError):
        restarted.restore(scope, turn)


def test_checkout_path_and_private_directory_guard(checkout):
    scope, store = checkout
    for unsafe in ("../file.txt", "/file.txt", ".git/HEAD", "a/../file.txt", "a\\file.txt"):
        assert not checkpoints._safe_path(unsafe)
    bad_store = checkpoints.MessageCheckpoints(scope.root / "state")
    with pytest.raises(checkpoints.CheckpointError, match="비공개"):
        bad_store.capture_before(scope, uuid4().hex, ())
    assert not bad_store.directory.exists()
    (scope.root / "nested/removed.txt").unlink()
    (scope.root / "nested").rmdir()
    (scope.root / "nested").symlink_to(store.directory)
    turn = record(scope, store, lambda: None)
    assert store.preview(scope, turn)["status"] == "unavailable"


@pytest.mark.parametrize("limit", ["MAX_GIT_BYTES", "MAX_SNAPSHOT_BYTES", "MAX_CHANGED_BYTES", "MAX_DIRECTORY_ENTRIES"])
def test_exceeding_a_budget_fails_closed(checkout, monkeypatch, limit):
    scope, store = checkout
    monkeypatch.setattr(checkpoints, limit, 1)
    turn = record(scope, store, lambda: (scope.root / "file.txt").write_text("over limit\n"))
    assert store.preview(scope, turn)["status"] == "unavailable"
    with pytest.raises(checkpoints.CheckpointError):
        store.restore(scope, turn)
    assert (scope.root / "file.txt").read_text() == "over limit\n"


async def test_websocket_turn_has_matching_checkpoint_on_reconnect_and_api(checkout, monkeypatch):
    scope, store = checkout
    registry = RunnerRegistry()
    gate = GateRegistry()
    ended = asyncio.Event()
    release = asyncio.Event()
    saved_meta = {}

    async def discard(_frame):
        pass

    class Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(values={})

        async def astream(self, state, config, stream_mode):
            cfg = config["configurable"]
            saved_meta["checkpoint_id"] = cfg["checkpoint_id"]
            saved_meta["client_id"] = cfg["client_id"]
            assert store.preview(scope, cfg["checkpoint_id"])["status"] == "pending"
            (scope.root / "file.txt").write_text("response edit\n")
            await release.wait()
            yield {"type": "result", "text": "done"}

    runner = TurnRunner(
        thread_id=scope.thread, workspace_dir=str(scope.root), workspace_name=scope.workspace,
        gate_session=gate.register(scope.thread, discard), gate_registry=gate, adapters={},
        config={"configurable": {}}, graph=Graph(), checkpoints=store, checkpoint_workspace=scope.workspace,
    )
    registry.put(runner)
    app = FastAPI()
    app.include_router(checkpoints.router)
    app.state.pool = None
    app.state.runners = registry
    app.state.message_checkpoints = store
    app.state.workspace_processes = WorkspaceProcesses(None)
    app.state.gate_registry = gate

    workspaces = {
        scope.workspace: Workspace(scope.workspace, "Project", str(scope.root)),
        scope.thread: Workspace(scope.thread, "Chat", str(scope.root), conversation_of=scope.workspace),
        "sibling": Workspace("sibling", "Sibling", str(scope.root), conversation_of=scope.workspace),
    }
    monkeypatch.setattr(checkpoints, "get_workspace", AsyncMock(side_effect=lambda _pool, key: workspaces.get(key)))
    setup = websocket.ConversationSetup(scope.thread, str(scope.root), scope.workspace, {}, [],
                                        checkpoint_workspace=scope.workspace)
    monkeypatch.setattr(websocket, "prepare_conversation", AsyncMock(return_value=setup))
    monkeypatch.setenv("ANA_BACKGROUND_TURNS", "on")
    monkeypatch.setenv("ANA_ALLOWED_ORIGINS", "http://test")

    ws = SimpleNamespace(
        app=app, headers={}, query_params={"workspace": scope.thread}, accept=AsyncMock(),
        receive_text=AsyncMock(side_effect=[
            json.dumps({"prompt": "change it", "client_id": "browser-id", "checkpoint_id": uuid4().hex}),
            json.dumps({"prompt": "duplicate", "client_id": "browser-id"}),
            WebSocketDisconnect(),
        ]),
        send_json=AsyncMock(),
    )

    async def reconnected(frame):
        if frame.get("type") == "result":
            ended.set()

    try:
        await websocket.chat_ws(ws)
        for _ in range(100):
            if saved_meta:
                break
            await asyncio.sleep(0.01)
        assert saved_meta["client_id"] == "browser-id"
        acknowledgements = [call.args[0]["accepted"] for call in ws.send_json.await_args_list
                            if call.args[0]["type"] == "prompt_ack"]
        assert acknowledgements == [True, False]
        prompt, = [frame for frame in runner.attach(reconnected) if frame["type"] == "prompt"]
        turn = prompt["checkpoint_id"]
        assert turn == saved_meta["checkpoint_id"] and turn != "browser-id"
        path = f"/threads/{scope.thread}/checkpoints/{turn}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            pending = await client.get(path)
            assert pending.json()["status"] == "pending"
            assert pending.headers["Cache-Control"] == "no-store"
            busy = await client.post(path + "/restore", json={"confirmed": True})
            assert busy.status_code == 409 and busy.json()["detail"] == checkpoints.ACTIVE
            release.set()
            await asyncio.wait_for(ended.wait(), 3)
            app.state.message_checkpoints = checkpoints.MessageCheckpoints(store.directory)
            assert (await client.get(path)).json()["status"] == "ready"
            assert (await client.get(path.replace("/chat/", "/sibling/"))).status_code == 404
            assert (await client.post(path + "/restore", json={"confirmed": False})).status_code == 400
            assert (await client.post(path + "/restore", json={"confirmed": True},
                                      headers={"Origin": "http://foreign"})).status_code == 403
            assert (await client.post(path + "/restore", json={"confirmed": True})).json() == {"restored": 1}
            assert (await client.post(path + "/restore", json={"confirmed": True})).status_code == 409
            assert (scope.root / "file.txt").read_text() == "committed\n"
    finally:
        release.set()
        await registry.close_all()
