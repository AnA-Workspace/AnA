"""File browsing stays inside a branch checkout and saves against a revision."""

import asyncio
import errno
import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from apps.server.app import workspace_files


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "note.md").write_text("note\n", encoding="utf-8")

    async def get_workspace(_pool, _id):
        return SimpleNamespace(path=str(root)) if _id == "branch" else None

    monkeypatch.setattr(workspace_files, "get_workspace", get_workspace)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None)))
    return root, request


@pytest.mark.asyncio
async def test_tree_read_save_and_conflict(checkout):
    root, request = checkout
    tree = await workspace_files.list_files(request, "branch")
    assert [entry["name"] for entry in tree["entries"]] == ["docs", "README.md"]
    assert tree["git"] is True
    assert tree["entries"][1]["git_status"] == "??"

    opened = await workspace_files.read_file(request, "branch", "README.md")
    assert opened["content"] == "hello\n"
    saved = await workspace_files.write_file(
        request, "branch", "README.md",
        workspace_files.FileUpdate(content="edited\n", revision=opened["revision"]),
    )
    assert saved["revision"] == hashlib.sha256(b"edited\n").hexdigest()
    assert (root / "README.md").read_text() == "edited\n"
    with pytest.raises(HTTPException) as error:
        await workspace_files.write_file(
            request, "branch", "README.md",
            workspace_files.FileUpdate(content="stale", revision=opened["revision"]),
        )
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_parent_git_and_symlink_paths_are_rejected(checkout, tmp_path):
    root, request = checkout
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    (root / "link.txt").symlink_to(secret)
    for path in ("../secret.txt", ".git/config", "link.txt", "/etc/passwd"):
        with pytest.raises(HTTPException) as error:
            await workspace_files.read_file(request, "branch", path)
        assert error.value.status_code == 400
    assert "link.txt" not in [item["name"] for item in (await workspace_files.list_files(request, "branch"))["entries"]]


@pytest.mark.asyncio
async def test_image_preview_only_serves_supported_files(checkout):
    root, request = checkout
    (root / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    response = await workspace_files.preview_file(request, "branch", "icon.png")
    assert response.media_type == "image/png"
    assert response.headers["content-security-policy"] == "sandbox"
    with pytest.raises(HTTPException) as error:
        await workspace_files.preview_file(request, "branch", "README.md")
    assert error.value.status_code == 415


def test_pdf_preview_is_inline_and_rejects_non_pdf_content(checkout):
    root, _ = checkout
    pdf = b"%PDF-1.7\n%%EOF\n"
    (root / "My File.PDF").write_bytes(pdf)
    (root / "fake.pdf").write_text("<script>document.body.textContent = 'HTML'</script>")
    (root / "active.html").write_text("<h1>HTML</h1>")
    app = FastAPI()
    app.state.pool = None
    app.include_router(workspace_files.router)
    with TestClient(app) as client:
        path = "/workspaces/branch/files/preview"
        response = client.get(path, params={"path": "My File.PDF"})
        assert response.status_code == 200
        assert response.content == pdf
        assert response.headers["content-type"] == "application/pdf"
        assert response.headers["content-disposition"].startswith("inline;")
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        ranged = client.get(path, params={"path": "My File.PDF"}, headers={"Range": "bytes=0-7"})
        assert ranged.status_code == 206 and ranged.content == b"%PDF-1.7"
        for filename in ("fake.pdf", "active.html"):
            assert client.get(path, params={"path": filename}).status_code == 415
        content = "/workspaces/branch/files/content"
        assert client.get(content, params={"path": "My File.PDF"}).status_code == 415
        assert client.put(content, params={"path": "My File.PDF"}, json={
            "content": "overwrite", "revision": hashlib.sha256(pdf).hexdigest(),
        }).status_code == 415


@pytest.mark.asyncio
async def test_save_keeps_external_write_during_staging(checkout, monkeypatch):
    root, request = checkout
    target = root / "README.md"
    original = await workspace_files.read_file(request, "branch", target.name)
    real_fsync = workspace_files.os.fsync

    def external_save(fd):
        real_fsync(fd)
        target.write_text("saved elsewhere")

    monkeypatch.setattr(workspace_files.os, "fsync", external_save)
    with pytest.raises(HTTPException) as error:
        await workspace_files.write_file(request, "branch", target.name,
            workspace_files.FileUpdate(content="my draft", revision=original["revision"]))
    assert error.value.status_code == 409
    assert target.read_text() == "saved elsewhere"
    assert not list(root.glob(".ana-edit-*"))


@pytest.mark.asyncio
async def test_save_preserves_mode_and_guards_binary_content(checkout):
    root, request = checkout
    target = root / "README.md"
    target.chmod(0o751)
    original = await workspace_files.read_file(request, "branch", target.name)
    with pytest.raises(HTTPException) as error:
        await workspace_files.write_file(request, "branch", target.name,
            workspace_files.FileUpdate(content="a\x00b", revision=original["revision"]))
    assert error.value.status_code == 415
    assert target.read_bytes() == b"hello\n"
    await workspace_files.write_file(request, "branch", target.name,
        workspace_files.FileUpdate(content="a\r\nb\n", revision=original["revision"]))
    assert target.stat().st_mode & 0o777 == 0o751
    assert target.read_bytes() == b"a\r\nb\n"


@pytest.mark.asyncio
async def test_gitignore_marks_ignored_files_and_nested_entries(checkout):
    root, request = checkout
    (root / ".gitignore").write_text("secret.txt\ncache/\n", encoding="utf-8")
    (root / "secret.txt").write_text("hidden", encoding="utf-8")
    (root / "cache").mkdir()
    (root / "cache" / "inside.txt").write_text("hidden", encoding="utf-8")
    tree = await workspace_files.list_files(request, "branch")
    entries = {entry["name"]: entry for entry in tree["entries"]}
    assert entries["secret.txt"]["git_status"] == "!!"
    assert entries["secret.txt"]["git_ignore_rule"] == "secret.txt"
    assert entries["cache"]["git_status"] == "!!"
    nested = await workspace_files.list_files(request, "branch", "cache")
    assert nested["entries"][0]["git_status"] == "!!"
    assert tree["summary"]["untracked"] >= 1


@pytest.mark.asyncio
async def test_git_summary_distinguishes_staged_and_worktree_changes(checkout):
    root, request = checkout
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
    (root / "README.md").write_text("changed after staging\n", encoding="utf-8")
    tree = await workspace_files.list_files(request, "branch")
    readme = next(entry for entry in tree["entries"] if entry["name"] == "README.md")
    assert readme["git_status"] == "AM"
    assert tree["summary"]["staged"] == 1
    assert tree["summary"]["modified"] == 1


@pytest.mark.asyncio
async def test_git_history_includes_remote_tracking_and_detached_head(checkout):
    root, request = checkout
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()

    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("add", "README.md")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    (root / "README.md").write_text("remote commit\n")
    git("commit", "-am", "remote ahead")
    git("update-ref", "refs/remotes/origin/main", git("rev-parse", "HEAD"))
    git("checkout", "--detach", base)
    history = await workspace_files.git_history(request, "branch")
    graph = history["commits"]
    assert any("origin/main" in commit["refs"] for commit in graph)
    assert any(commit["subject"] == "remote ahead" for commit in graph)
    assert any("HEAD" in commit["refs"] for commit in graph)
    assert all(len(commit["id"]) == 40 for commit in graph)
    assert git("rev-parse", "HEAD") == base


@pytest.mark.asyncio
async def test_git_history_empty_repository(checkout):
    _, request = checkout
    assert (await workspace_files.git_history(request, "branch"))["empty"]


@pytest.mark.asyncio
async def test_git_history_preserves_octopus_merge_parents_and_subject(checkout):
    root, request = checkout

    def git(*args):
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()

    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("add", "README.md")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    for name in ("one", "two", "three"):
        git("checkout", "-b", name, base)
        (root / f"{name}.txt").write_text(name)
        git("add", f"{name}.txt")
        git("commit", "-m", name)
    git("checkout", "master")
    git("merge", "--no-ff", "-m", "merge | * / \\ refs", "one", "two", "three")
    commits = (await workspace_files.git_history(request, "branch"))["commits"]
    merge = next(commit for commit in commits if commit["subject"].startswith("merge |"))
    assert len(merge["parents"]) == 4
    assert all(parent in {commit["id"] for commit in commits} for parent in merge["parents"])
    assert merge["subject"] == "merge | * / \\ refs"


@pytest.fixture
async def upload_client(checkout):
    _, request = checkout
    app = FastAPI()
    app.state.pool = None
    app.include_router(workspace_files.router)
    request.app = app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.headers["content-type"] = "application/octet-stream"
        yield client


UPLOAD_URL = "/workspaces/branch/files/upload"


@pytest.mark.asyncio
@pytest.mark.parametrize("path,data", [
    ("empty.txt", b""),
    ("docs/한글 + #%.bin", bytes(range(256)) * 512),
    ("limit.bin", b"x" * (10 * 1024 * 1024)),
    ("picture.png", b"\x89PNG\r\n\x1a\n\x00\xff"),
], ids=["empty", "nested-binary", "size-limit", "image"])
async def test_upload_preserves_bytes_and_refreshes_tree(checkout, upload_client, path, data):
    root, _ = checkout
    await upload_client.get("/workspaces/branch/files")  # prime the status cache
    response = await upload_client.post(UPLOAD_URL, params={"path": path}, content=data)
    assert response.status_code == 201, response.text
    assert response.json() == {"path": path}
    assert (root / path).read_bytes() == data
    tree = (await upload_client.get("/workspaces/branch/files", params={"path": str(Path(path).parent)})).json()
    assert next(entry for entry in tree["entries"] if entry["path"] == path)["git_status"] == "??"
    assert not list(root.rglob(".ana-upload-*"))
    if path.endswith(".png"):
        preview = await upload_client.get("/workspaces/branch/files/preview", params={"path": path})
        assert preview.status_code == 200 and preview.content == data
    if not data:
        opened = await upload_client.get("/workspaces/branch/files/content", params={"path": path})
        saved = await upload_client.put("/workspaces/branch/files/content", params={"path": path},
                                       headers={"content-type": "application/json"}, json={
            "content": "edited\r\n", "revision": opened.json()["revision"],
        })
        assert saved.status_code == 200
        assert (root / path).read_bytes() == b"edited\r\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "", ".", "./new.txt", "docs/", "docs//new.txt", "../outside.txt", "docs/../../outside.txt",
    "/tmp/outside.txt", "docs\\new.txt", "bad\x00name", ".git/config", "docs/.git/config",
    ".ana-restore-private/file", "docs/.ana-restore-private", ".ana-edit-private", ".ana-upload-private",
])
async def test_upload_rejects_invalid_and_internal_paths(checkout, upload_client, path):
    root, _ = checkout
    before = sorted(root.rglob("*"))
    response = await upload_client.post(UPLOAD_URL, params={"path": path}, content=b"bad")
    assert response.status_code == 400, response.text
    assert sorted(root.rglob("*")) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("path,status", [("missing/new.txt", 404), ("README.md/new.txt", 400),
                                              ("README.md", 409), ("docs", 409)])
async def test_upload_requires_existing_parent_and_never_overwrites(checkout, upload_client, path, status):
    root, _ = checkout
    response = await upload_client.post(UPLOAD_URL, params={"path": path}, content=b"bad")
    assert response.status_code == status, response.text
    assert (root / "README.md").read_bytes() == b"hello\n"
    assert not (root / "missing").exists()
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
async def test_upload_rejects_symlinks_including_dangling_and_internal(checkout, upload_client, tmp_path):
    root, _ = checkout
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)
    (root / "inside").symlink_to(root / "docs", target_is_directory=True)
    (root / "dangling").symlink_to(outside / "missing")
    for path in ("linked/new.txt", "inside/new.txt", "dangling"):
        response = await upload_client.post(UPLOAD_URL, params={"path": path}, content=b"bad")
        assert response.status_code == 400
    assert not list(outside.iterdir())
    assert not (root / "docs/new.txt").exists()


@pytest.mark.asyncio
async def test_upload_workspace_lookup_and_isolation(checkout, upload_client, monkeypatch, tmp_path):
    root, _ = checkout
    other = tmp_path / "other"
    other.mkdir()

    async def lookup(_pool, workspace_id):
        return {"branch": SimpleNamespace(path=str(root)), "other": SimpleNamespace(path=str(other))}.get(workspace_id)

    monkeypatch.setattr(workspace_files, "get_workspace", lookup)
    missing = await upload_client.post("/workspaces/missing/files/upload", params={"path": "new"}, content=b"no")
    assert missing.status_code == 404
    for name, data in (("branch", b"first"), ("other", b"second")):
        response = await upload_client.post(f"/workspaces/{name}/files/upload", params={"path": "new"}, content=data)
        assert response.status_code == 201
    assert (root / "new").read_bytes() == b"first"
    assert (other / "new").read_bytes() == b"second"


@pytest.mark.asyncio
async def test_upload_blocks_internal_workspaces_but_allows_selected_branch(checkout, upload_client, monkeypatch):
    root, _ = checkout
    branch = root / ".ana/branches/feature"
    branch.mkdir(parents=True)
    (branch / "docs").mkdir()
    worktree = root / ".ana/worktrees/worker"
    worktree.mkdir(parents=True)
    nested = root / "docs/.ana/branches/other"
    nested.mkdir(parents=True)

    async def lookup(_pool, workspace_id):
        return {"branch": SimpleNamespace(path=str(root)), "feature": SimpleNamespace(path=str(branch))}.get(workspace_id)

    monkeypatch.setattr(workspace_files, "get_workspace", lookup)
    for path in (".ana/branches/feature/new", ".ana/worktrees/worker/new", "docs/.ana/branches/other/new"):
        response = await upload_client.post(UPLOAD_URL, params={"path": path}, content=b"blocked")
        assert response.status_code == 400, response.text
        assert not (root / path).exists()
    for path in ("new", "docs/new"):
        response = await upload_client.post("/workspaces/feature/files/upload", params={"path": path}, content=b"allowed")
        assert response.status_code == 201, response.text
        assert (branch / path).read_bytes() == b"allowed"
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
async def test_upload_rejects_oversize_header_without_reading_body(checkout, upload_client):
    root, _ = checkout

    async def unread():
        pytest.fail("oversize Content-Length should be rejected before reading")
        yield b""

    response = await upload_client.post(UPLOAD_URL, params={"path": "large"}, content=unread(),
        headers={"content-length": str(workspace_files.MAX_UPLOAD_BYTES + 1)})
    assert response.status_code == 413
    assert not (root / "large").exists()
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [None, "1"])
async def test_upload_bounds_stream_even_without_honest_content_length(checkout, upload_client, monkeypatch, declared):
    root, _ = checkout
    monkeypatch.setattr(workspace_files, "MAX_UPLOAD_BYTES", 16)
    chunks = []

    async def oversized():
        for index in range(10):
            chunks.append(index)
            yield b"12345678"

    response = await upload_client.post(UPLOAD_URL, params={"path": "large"}, content=oversized(),
                                        headers={} if declared is None else {"content-length": declared})
    assert response.status_code == 413
    assert chunks == [0, 1, 2]
    assert not (root / "large").exists()
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("headers,status", [
    ({"content-type": "text/plain"}, 415), ({"content-type": "multipart/form-data; boundary=test"}, 415),
    ({"content-length": "-1"}, 400), ({"content-length": "oops"}, 400),
    ({"content-length": "9" * 5000}, 413),
])
async def test_upload_validates_request_headers(checkout, upload_client, headers, status):
    root, _ = checkout
    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=b"", headers=headers)
    assert response.status_code == status
    assert not (root / "new").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ClientDisconnect, asyncio.CancelledError])
async def test_upload_cleans_interrupted_stream_without_deleting_competing_file(checkout, upload_client, failure):
    root, _ = checkout

    async def interrupted():
        yield b"partial"
        (root / "new").write_bytes(b"external")
        raise failure()

    with pytest.raises(failure):
        await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=interrupted())
    assert (root / "new").read_bytes() == b"external"
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
async def test_upload_cleans_disk_failure(checkout, upload_client, monkeypatch):
    root, _ = checkout

    def fail(_fd):
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(workspace_files.os, "fsync", fail)
    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=b"partial")
    assert response.status_code == 500
    assert not (root / "new").exists()
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
async def test_concurrent_uploads_publish_exactly_one_complete_file(checkout, upload_client):
    root, _ = checkout
    ready = asyncio.Event()
    arrived = 0

    async def body(data):
        nonlocal arrived
        yield data[:2]
        arrived += 1
        if arrived == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=5)
        yield data[2:]

    first, second = await asyncio.gather(*(
        upload_client.post(UPLOAD_URL, params={"path": "same.bin"}, content=body(data))
        for data in (b"first\x00", b"second\xff")
    ))
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    assert (root / "same.bin").read_bytes() == (b"first\x00" if first.status_code == 201 else b"second\xff")
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
async def test_upload_refuses_parent_symlink_swapped_after_validation(checkout, upload_client, monkeypatch, tmp_path):
    root, _ = checkout
    outside = tmp_path / "outside"
    outside.mkdir()
    real_open = workspace_files.os.open
    swapped = False

    def swap(path, flags, *args, **kwargs):
        nonlocal swapped
        if path == root and not swapped:
            swapped = True
            (root / "docs").rename(root / "old-docs")
            (root / "docs").symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(workspace_files.os, "open", swap)
    response = await upload_client.post(UPLOAD_URL, params={"path": "docs/new"}, content=b"bad")
    assert response.status_code == 400
    assert not list(outside.iterdir())
    assert not (root / "old-docs/new").exists()


@pytest.mark.asyncio
async def test_upload_refuses_parent_replaced_during_stream(checkout, upload_client):
    root, _ = checkout

    async def replaced():
        yield b"partial"
        (root / "docs").rename(root / "old-docs")
        (root / "docs").mkdir()
        yield b"rest"

    response = await upload_client.post(UPLOAD_URL, params={"path": "docs/new"}, content=replaced())
    assert response.status_code == 409
    assert not (root / "docs/new").exists()
    assert not (root / "old-docs/new").exists()
    assert not list(root.rglob(".ana-upload-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["file", "symlink", "directory", "removed"])
async def test_upload_refuses_staging_replaced_during_stream(checkout, upload_client, replacement):
    root, _ = checkout
    staged = None

    async def replaced():
        nonlocal staged
        yield b"partial"
        staged, = root.glob(".ana-upload-*")
        staged.unlink()
        if replacement == "file":
            staged.write_bytes(b"substituted")
        elif replacement == "symlink":
            staged.symlink_to(root / "README.md")
        elif replacement == "directory":
            staged.mkdir()
        yield b"rest"

    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=replaced())
    assert response.status_code == 409, response.text
    assert not (root / "new").exists()
    assert (root / "README.md").read_bytes() == b"hello\n"
    if replacement == "file":
        assert staged.read_bytes() == b"substituted"
    elif replacement == "symlink":
        assert staged.is_symlink() and staged.readlink() == root / "README.md"
    elif replacement == "directory":
        assert staged.is_dir()
    else:
        assert not staged.exists()


@pytest.mark.asyncio
async def test_upload_respects_restore_and_tracks_successful_changes(checkout, upload_client):
    root, request = checkout
    checkpoints = SimpleNamespace(restores={root: object()}, overlaps=set(), turns={root: {"active-turn"}})
    request.app.state.message_checkpoints = checkpoints
    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=b"blocked")
    assert response.status_code == 409
    assert not (root / "new").exists()
    checkpoints.restores.clear()

    async def restore_started():
        yield b"partial"
        checkpoints.restores[root] = object()

    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=restore_started())
    assert response.status_code == 409
    assert not (root / "new").exists()
    assert not list(root.rglob(".ana-upload-*"))
    assert checkpoints.overlaps == set()
    checkpoints.restores.clear()
    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=b"ok")
    assert response.status_code == 201
    assert checkpoints.overlaps == {"active-turn"}


@pytest.mark.asyncio
async def test_upload_staging_is_hidden_and_inaccessible_until_published(checkout, upload_client):
    root, _ = checkout

    async def body():
        yield b"partial"
        staged, = root.glob(".ana-upload-*")
        tree = (await upload_client.get("/workspaces/branch/files")).json()
        assert staged.name not in {entry["name"] for entry in tree["entries"]}
        for endpoint in ("content", "preview"):
            response = await upload_client.get(f"/workspaces/branch/files/{endpoint}", params={"path": staged.name})
            assert response.status_code == 400
        response = await upload_client.put("/workspaces/branch/files/content", params={"path": staged.name},
            headers={"content-type": "application/json"}, json={"content": "bad", "revision": "ignored"})
        assert response.status_code == 400
        assert not (root / "new").exists()
        yield b"rest"

    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=body())
    assert response.status_code == 201
    assert (root / "new").read_bytes() == b"partialrest"


@pytest.mark.asyncio
async def test_upload_does_not_replace_competing_symlink(checkout, upload_client):
    root, _ = checkout

    async def body():
        yield b"partial"
        (root / "new").symlink_to(root / "README.md")
        yield b"rest"

    response = await upload_client.post(UPLOAD_URL, params={"path": "new"}, content=body())
    assert response.status_code == 409
    assert (root / "new").is_symlink()
    assert (root / "README.md").read_bytes() == b"hello\n"
    assert not list(root.rglob(".ana-upload-*"))
