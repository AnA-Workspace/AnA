"""Editor socket and conversation endpoints with fake workspaces and no database."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from apps.server.app import workspace_development as development
from apps.server.app.workspace_code_context import EditorContext, FILE_LIMIT, WIRE_LIMIT


CAPTURE = {
    "selection": {"start": {"line": 2, "column": 4}, "end": {"line": 3, "column": 4}, "text": "가😀\r\nend"},
    "diagnostics": [{"position": {"line": 2, "column": 4}, "severity": "warning", "message": "Fixture warning"}],
}
PATH = "src/hello world.ts"
BASE = "/workspaces/{}/development/code-server/context"


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / "work"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "src").mkdir()
    (root / PATH).write_text("fixture")
    return root


@pytest.fixture
def client(checkout, monkeypatch):
    app = FastAPI()
    app.include_router(development.router)
    rows = {
        "project": SimpleNamespace(id="project", path=checkout, conversation_of=None),
        "chat": SimpleNamespace(id="chat", path=None, conversation_of="project"),
        "other-chat": SimpleNamespace(id="other-chat", path=None, conversation_of="project"),
        "other-project": SimpleNamespace(id="other-project", path=checkout, conversation_of=None),
    }
    now = [0]

    async def find(_, key):
        return rows.get(key)

    @asynccontextmanager
    async def lifespan(app):
        app.state.pool = object()
        async with bridge_for(checkout, now) as first, bridge_for(checkout, now) as other:
            app.state.workspace_code_servers = SimpleNamespace(items={
                "project": SimpleNamespace(context=first, process=SimpleNamespace(returncode=None)),
                "other-project": SimpleNamespace(context=other, process=SimpleNamespace(returncode=None)),
            })
            yield

    monkeypatch.setattr(development, "get_workspace", find)
    app.router.lifespan_context = lifespan
    with TestClient(app) as test:
        yield test, app.state.workspace_code_servers.items, now


@asynccontextmanager
async def bridge_for(checkout, now):
    bridge = await EditorContext.start(checkout, lambda: now[0])
    try:
        yield bridge
    finally:
        await bridge.close()


@asynccontextmanager
async def socket_session(bridge):
    reader, writer = await asyncio.open_unix_connection(bridge.socket_path)
    try:
        async def exchange(payload):
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            writer.write(data + b"\n")
            await writer.drain()
            return await asyncio.wait_for(reader.readline(), 4)
        yield exchange
    finally:
        writer.close()
        await writer.wait_closed()


async def deposit(bridge, code, path=PATH, capture=CAPTURE):
    async with socket_session(bridge) as exchange:
        for data, expected in [(code, b"authorized\n"), ({"path": path}, b"ready\n"), (capture, b"ok\n")]:
            response = await exchange(data)
            if response != expected:
                return response
        return response


def begin(http, chat="chat"):
    result = http.post(BASE.format(chat), json={})
    assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
    return result.json()


def preview(http, grant, chat="chat"):
    return http.post(BASE.format(chat) + "/preview", json={"receipt": grant["receipt"]})


def test_consent_scope_single_use_and_no_cache(client):
    http, editors, _ = client
    bridge, other = (editors[key].context for key in ("project", "other-project"))
    assert http.portal.call(deposit, bridge, "x" * 32) == b"rejected\n"
    assert http.post(BASE.format("chat"), content="{}").status_code == 415
    assert http.post(BASE.format("chat"), json={"payload": "x" * 256}).status_code == 413
    assert http.post(BASE.format("chat"), json={"path": PATH}).status_code == 422
    grant = begin(http)
    assert preview(http, grant).status_code == 409
    assert http.portal.call(deposit, bridge, grant["receipt"]) == b"rejected\n"
    assert http.portal.call(deposit, other, grant["code"]) == b"rejected\n"
    assert http.portal.call(deposit, bridge, grant["code"]) == b"ok\n"
    assert http.portal.call(deposit, bridge, grant["code"]) == b"rejected\n"
    assert preview(http, grant, chat="other-project").status_code == 410
    assert preview(http, grant, chat="other-chat").status_code == 410
    assert preview(http, grant, chat="project").status_code == 410
    assert preview(http, {"receipt": grant["code"]}).status_code == 410
    response = preview(http, grant)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"path": PATH, **CAPTURE}
    assert preview(http, grant).status_code == 410


def test_cancel_expire_and_stop(client):
    http, editors, now = client
    entry = editors["project"]
    grant = begin(http)
    assert http.request("DELETE", BASE.format("other-chat"), json={"receipt": grant["receipt"]}).status_code == 410
    assert http.request("DELETE", BASE.format("chat"), json={"receipt": grant["receipt"]}).status_code == 200
    assert http.portal.call(deposit, entry.context, grant["code"]) == b"rejected\n"
    grant = begin(http)
    now[0] = 121
    assert preview(http, grant).status_code == 410
    assert http.portal.call(deposit, entry.context, grant["code"]) == b"rejected\n"
    grant = begin(http)
    assert http.portal.call(deposit, entry.context, grant["code"]) == b"ok\n"
    entry.process.returncode = 0
    assert preview(http, grant).status_code == 409
    assert http.post(BASE.format("chat"), json={}).status_code == 409


@pytest.mark.parametrize("path", [
    "../external.txt", "/external.txt", "src//hello world.ts", "src/./hello world.ts",
    "src\\hello world.ts", "src/\nfile", "src/.env.production", "src/server.PEM", "src/db-passwords.json",
    "src/ignored.ts", "src/local.ts", "src/global.ts", "src/nested/inner.ts", "src/inside.ts",
    "src/link/hello world.ts", "src/external-link.txt", "src/hardlink.ts", "src/big.ts", "src", "src/missing.ts",
])
def test_invalid_file_is_rejected_before_content(client, checkout, tmp_path, path):
    http, editors, _ = client
    (checkout / "src/.gitignore").write_text("ignored.ts\n")
    (checkout / ".git/info/exclude").write_text("src/local.ts\n")
    (tmp_path / ".gitconfig").write_text("[core]\nexcludesfile = " + str(tmp_path / "ignore") + "\n")
    (tmp_path / "ignore").write_text("global.ts\n")
    for name in ("ignored.ts", "local.ts", "global.ts", ".env.production", "server.PEM", "db-passwords.json"):
        (checkout / "src" / name).touch()
    # Even accidentally tracked ignored files are blocked.
    subprocess.run(["git", "-C", str(checkout), "add", "-f", "src/ignored.ts"], check=True)
    nested = checkout / "src/nested"
    nested.mkdir()
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    (nested / "inner.ts").touch()
    outside = tmp_path / "external.txt"
    outside.write_text("outside")
    (checkout / "src/inside.ts").symlink_to(checkout / PATH)
    (checkout / "src/link").symlink_to(checkout / "src", target_is_directory=True)
    (checkout / "src/external-link.txt").symlink_to(outside)
    os.link(outside, checkout / "src/hardlink.ts")
    with (checkout / "src/big.ts").open("wb") as large:
        large.truncate(FILE_LIMIT + 1)
    grant = begin(http)
    assert http.portal.call(deposit, editors["project"].context, grant["code"], path) == b"rejected\n"
    assert preview(http, grant).status_code == 409


@pytest.mark.parametrize("capture", [
    b"x" * WIRE_LIMIT,
    {"selection": None, "diagnostics": [], "path": "../override"},
    {"selection": None, "diagnostics": CAPTURE["diagnostics"] * 21},
    {"selection": {**CAPTURE["selection"], "end": {"line": 3, "column": 3}}, "diagnostics": []},
    {"selection": {**CAPTURE["selection"], "text": "가" * 8192}, "diagnostics": []},
    {"selection": None, "diagnostics": [{**CAPTURE["diagnostics"][0], "message": "가" * 512}]},
    {"selection": None, "diagnostics": [{**CAPTURE["diagnostics"][0], "message": 'password = "test-fixture"'}]},
])
def test_invalid_content_is_rejected_without_preview(client, capture):
    http, editors, _ = client
    grant = begin(http)
    assert http.portal.call(deposit, editors["project"].context, grant["code"], PATH, capture) == b"rejected\n"
    assert preview(http, grant).status_code == 409


def test_file_changes_during_capture_or_before_preview(client, checkout):
    http, editors, _ = client
    bridge = editors["project"].context

    async def race(code):
        async with socket_session(bridge) as exchange:
            assert await exchange(code) == b"authorized\n"
            assert await exchange({"path": PATH}) == b"ready\n"
            (checkout / PATH).write_text("changed on disk")
            assert await exchange(CAPTURE) == b"rejected\n"

    http.portal.call(race, begin(http)["code"])
    grant = begin(http)
    assert http.portal.call(deposit, bridge, grant["code"]) == b"ok\n"
    (checkout / "src/.gitignore").write_text("hello world.ts\n")
    assert preview(http, grant).status_code == 422


def test_extension_uses_live_editor_api_after_consent(client):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed for the mocked VS Code extension host.")
    http, editors, _ = client
    extension = Path(__file__).resolve().parents[1] / "editor-context-extension/extension.cjs"
    bridge = editors["project"].context
    grant = begin(http)
    script = """
const assert = require("node:assert/strict");
const Module = require("node:module");
const [extension, code, relative] = process.argv.slice(1);
const root = process.env.ANA_EDITOR_CONTEXT_ROOT;
let run;
let reads = 0;
let captured = false;
let entered;
const selection = {
  start: { line: 1, character: 2 }, end: { line: 1, character: 5 },
  isEmpty: false, isEqual(other) { return this === other; },
};
const document = {
  version: 1, uri: { scheme: "file", fsPath: root + "/" + relative },
  offsetAt(point) { return point.character; },
  getText(range) { assert.equal(range, selection); reads++; return "한😀"; },
};
const editor = { document, selection };
const vscode = {
  commands: { registerCommand(id, fn) { assert.equal(id, "ana.captureEditorContext"); run = fn; } },
  window: {
    showInputBox: async () => entered,
    get activeTextEditor() { assert.equal(entered, code); return editor; },
    showInformationMessage() { captured = true; },
    showErrorMessage() {},
  },
  workspace: { getWorkspaceFolder: () => ({ uri: { scheme: "file", fsPath: root } }) },
  languages: { getDiagnostics: () => [] },
};
const load = Module._load;
Module._load = (name, ...args) => name === "vscode" ? vscode : load(name, ...args);
(async () => {
  require(extension).activate({ subscriptions: [] });
  await run();
  entered = "x".repeat(32);
  await run();
  assert.equal(reads, 0);
  entered = code;
  await run();
  assert.equal(reads, 1);
  assert.equal(captured, true);
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([node, "-e", script, str(extension), grant["code"], PATH],
                   env={**os.environ, "ANA_EDITOR_CONTEXT_SOCKET": bridge.socket_path,
                        "ANA_EDITOR_CONTEXT_ROOT": str(bridge.root)}, timeout=12, check=True)
    assert preview(http, grant).json() == {
        "path": PATH, "diagnostics": [],
        "selection": {"start": {"line": 2, "column": 3}, "end": {"line": 2, "column": 6}, "text": "한😀"},
    }
