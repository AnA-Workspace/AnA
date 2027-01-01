"""Bounded, private working-tree snapshots for user turns."""

import asyncio
import base64
import contextlib
import difflib
import hashlib
import io
import json
import os
import re
import selectors
import sqlite3
import stat
import subprocess
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, UUID4

from apps.server.app.workspace_files import _git_status_cache
from packages.orchestrator.workspaces import get_workspace
from packages.orchestrator.worktrees import merge_lock_for

MAX_FILE_BYTES = 256 * 1024
MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024
MAX_CHANGED_BYTES = 8 * 1024 * 1024
MAX_PATHS = 6_000
MAX_DIRECTORY_ENTRIES = 12_000
MAX_GIT_BYTES = 8 * 1024 * 1024
KEEP_CHECKPOINTS = 12
MAX_PREVIEW_BYTES = 24 * 1024
MAX_DIFF_LINES = 4_000
DIR_FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
ACTIVE = "이 작업 공간에서 다른 작업이 진행 중입니다."
OMISSIONS = "Git 무시 파일, 비밀 파일, 바이너리, 링크 및 크기 제한을 넘는 파일은 복원 대상에서 제외됩니다."
ABSENCE_REQUIRED = "턴 전에 파일이 없었는지 확인할 수 없어 복원할 수 없습니다."
INVALID_SELECTION = "복원 선택이 유효하지 않습니다. 미리보기를 다시 확인하세요."


class CheckpointError(Exception):
    pass


@dataclass(frozen=True)
class Scope:
    workspace: str
    thread: str
    root: Path


@dataclass(frozen=True)
class FileChange:
    path: str
    before: dict | None
    after: dict | None

    @property
    def action(self) -> str:
        if self.before is None:
            return "delete"
        return "create" if self.after is None else "modify"


def _diff_range(start: int, stop: int) -> str:
    if stop == start + 1:
        return str(stop)
    return f"{start + (stop > start)},{stop - start}"


def _diff_lines(prefix: str, lines: list[bytes]) -> str:
    return "".join(
        prefix + line.decode().replace("\r", "␍")
        + ("" if line.endswith(b"\n") else "\n\\ 줄 끝에 개행 없음\n")
        for line in lines
    )


def _selection_plans(scope: Scope, turn: str, changes: list[FileChange]):
    """Use the same bounded plan for preview and restore. Opcodes run after → before."""
    budget = MAX_PREVIEW_BYTES
    for change in changes:
        key = json.dumps(["v1", scope.workspace, scope.thread, str(scope.root), turn, vars(change)], sort_keys=True)
        file_id = hashlib.sha256(key.encode()).hexdigest()
        metadata = change.action == "modify" and (
            change.before["stamp"][2] != change.after["stamp"][2] or change.before["gid"] != change.after["gid"]
        )
        item = {"path": change.path, "action": change.action, "id": file_id, "metadata": metadata,
                "diff": "", "truncated": True, "hunks": []}
        # Split only on LF so applying an opcode preserves the exact stored bytes.
        after = io.BytesIO(_contents(change.after)).readlines()
        before = io.BytesIO(_contents(change.before)).readlines()
        edits = {}
        if budget > 0 and len(after) + len(before) <= MAX_DIFF_LINES:
            parts = []
            item["truncated"] = False
            growth = 0
            for group in difflib.SequenceMatcher(None, after, before).get_grouped_opcodes():
                _, start, _, old_start, _ = group[0]
                _, _, end, _, old_end = group[-1]
                patch = f"@@ -{_diff_range(start, end)} +{_diff_range(old_start, old_end)} @@\n"
                replacements = []
                for tag, i, j, a, b in group:
                    if tag == "equal":
                        patch += _diff_lines(" ", after[i:j])
                    else:
                        patch += _diff_lines("-", after[i:j]) + _diff_lines("+", before[a:b])
                        replacements.append((i, j, before[a:b]))
                size = len(patch.encode()) + (0 if parts else len("--- 복원 전\n+++ 복원 후\n".encode()))
                if size > budget:
                    item["truncated"] = True
                    break
                budget -= size
                parts.append(patch)
                hunk_id = hashlib.sha256(f"{file_id}:{group}".encode()).hexdigest()
                edits[hunk_id] = replacements
                item["hunks"].append({"id": hunk_id, "line": start + 1, "diff": patch})
                growth += max(0, sum(sum(map(len, lines)) - sum(map(len, after[i:j]))
                                     for i, j, lines in replacements))
            if parts:
                item["diff"] = "--- 복원 전\n+++ 복원 후\n" + "".join(parts)
            if (
                change.action != "modify" or metadata or item["truncated"]
                or change.after["stamp"][3] + growth > MAX_FILE_BYTES
            ):
                edits.clear()
                item["hunks"] = []
        yield change, item, after, edits


def _selected_changes(scope: Scope, turn: str, changes: list[FileChange], undo: list[str]) -> list[FileChange]:
    pending = set(undo)
    if not pending or len(pending) != len(undo):
        raise CheckpointError(INVALID_SELECTION)
    selected = []
    for change, item, after, edits in _selection_plans(scope, turn, changes):
        hunks = pending.intersection(edits)
        if item["id"] in pending:
            if hunks:
                raise CheckpointError(INVALID_SELECTION)
            pending.remove(item["id"])
            selected.append(change)
        elif hunks:
            pending.difference_update(hunks)
            replacements = sorted(edit for hunk in hunks for edit in edits[hunk])
            for start, end, lines in reversed(replacements):
                after[start:end] = lines
            desired = {**change.after, "data": base64.b64encode(b"".join(after)).decode("ascii")}
            selected.append(FileChange(change.path, desired, change.after))
    if pending:
        raise CheckpointError(INVALID_SELECTION)
    return selected


def _git(root: Path, *args: str, data: bytes | None = None, codes=(0,)) -> bytes:
    command = ["git", "--no-optional-locks", "-C", str(root), *args]
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    if args[0] == "ls-files":
        # Limit Git's output before it can exhaust memory on an enormous checkout.
        with (
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env) as process,
            selectors.DefaultSelector() as output_ready,
        ):
            output = bytearray()
            deadline = time.monotonic() + 8
            try:
                output_ready.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if not output_ready.select(max(0, deadline - time.monotonic())):
                        raise CheckpointError("Git 파일 목록을 확인하는 시간이 초과되었습니다.")
                    chunk = os.read(process.stdout.fileno(), 64 * 1024)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_GIT_BYTES:
                        raise CheckpointError("Git 파일 목록이 체크포인트 한도를 넘었습니다.")
                if process.wait(timeout=max(0, deadline - time.monotonic())) not in codes:
                    raise CheckpointError("Git 파일 목록을 확인할 수 없습니다.")
            except BaseException:
                process.kill()
                raise
        return bytes(output)
    result = subprocess.run(
        command, input=data,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8,
        env=env,
    )
    if result.returncode not in codes:
        raise CheckpointError("로컬 Git 작업 트리를 확인할 수 없습니다.")
    return result.stdout


def _git_state(root: Path) -> tuple[str, dict[str, bytes]]:
    if _git(root, "rev-parse", "--show-prefix") != b"\n":
        raise CheckpointError("Git 작업 트리의 루트에서만 체크포인트를 사용할 수 있습니다.")
    head = _git(root, "rev-parse", "--verify", "HEAD", codes=(0, 128))
    branch = _git(root, "symbolic-ref", "-q", "HEAD", codes=(0, 1))
    stage = _git(root, "ls-files", "--stage", "-z")
    if stage.count(b"\0") > MAX_PATHS:
        raise CheckpointError("Git 인덱스의 파일 수가 체크포인트 한도를 넘었습니다.")
    flags = _git(root, "ls-files", "-v", "-z")
    index = {}
    for record in stage.split(b"\0")[:-1]:
        mode, _, number = record.partition(b"\t")[0].split()
        if number != b"0":
            raise CheckpointError("Git 인덱스에 해결되지 않은 충돌이 있습니다.")
        index[os.fsdecode(record.split(b"\t", 1)[1])] = mode
    return hashlib.sha256(head + branch + stage + flags).hexdigest(), index


def _ignored(root: Path, paths: dict | list) -> set[str]:
    data = b"".join(os.fsencode(path) + b"\0" for path in paths)
    if not data:
        return set()
    result = _git(root, "check-ignore", "--no-index", "-z", "--stdin", data=data, codes=(0, 1))
    return set(map(os.fsdecode, result.split(b"\0")[:-1]))


def _safe_path(path: str) -> bool:
    return (
        len(os.fsencode(path)) <= 1024 and "\\" not in path
        and not any(ord(char) < 32 or 0xD800 <= ord(char) < 0xE000 for char in path)
        and all(part and part.lower() not in {".git", ".", ".."} for part in path.split("/"))
    )


def _sensitive(path: str) -> bool:
    return any(
        part.startswith((".env", ".ana-restore-", ".ana-upload-", "id_rsa", "id_ed25519", "secret", "credential"))
        or part in {".ana", ".ssh", ".aws", ".gnupg", ".kube", ".netrc", ".npmrc", ".pypirc", ".pgpass"}
        or part.endswith((".pem", ".key", ".p12", ".pfx", ".jks", ".kdbx", ".sqlite", ".sqlite3"))
        for part in path.lower().split("/")
    )


_SECRET_CONTENT = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{20,}|"
    rb"github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b"
)


@contextlib.contextmanager
def _parent(root_fd: int, path: str, *, create: bool = False):
    """Walk relative to anchored directory descriptors without following links."""
    if not _safe_path(path):
        raise CheckpointError("안전하지 않은 파일 경로입니다.")
    parts = path.split("/")
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            try:
                next_fd = os.open(part, DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, dir_fd=fd)
                os.fsync(fd)
                next_fd = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            # Nested repositories have their own checkout, including submodules.
            if _stat(fd, ".git") is not None:
                raise CheckpointError("중첩 Git 작업 트리에는 접근할 수 없습니다.")
        yield fd, parts[-1]
    finally:
        os.close(fd)


def _stamp(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _stat(fd: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _read(fd: int, name: str, secrets: tuple[bytes, ...] = (), *, exclude: bool = False) -> dict | None:
    info = _stat(fd, name)
    if info is None:
        return None
    stamp = _stamp(info)
    if (exclude or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_size > MAX_FILE_BYTES or info.st_mode & 0o7000):
        return {"stamp": stamp}
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != stamp:
            raise CheckpointError("파일을 확인하는 동안 작업 트리가 변경되었습니다.")
        if os.listxattr(stream.fileno()):
            return {"stamp": stamp}
        content = stream.read(MAX_FILE_BYTES + 1)
        if _stamp(os.fstat(stream.fileno())) != stamp:
            raise CheckpointError("파일을 확인하는 동안 작업 트리가 변경되었습니다.")
    current = _stat(fd, name)
    if current is None or _stamp(current) != stamp:
        raise CheckpointError("파일을 확인하는 동안 작업 트리가 변경되었습니다.")
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return {"stamp": stamp}
    if b"\0" in content or _SECRET_CONTENT.search(content) or any(secret in content for secret in secrets):
        return {"stamp": stamp}
    return {"stamp": stamp, "gid": info.st_gid, "data": base64.b64encode(content).decode("ascii")}


def _entry(fd: int, path: str, secrets: tuple[bytes, ...] = (), *, exclude: bool = False) -> dict | None:
    try:
        with _parent(fd, path) as (parent, name):
            return _read(parent, name, secrets, exclude=exclude)
    except FileNotFoundError:
        return None


def _contents(entry: dict | None) -> bytes:
    return base64.b64decode(entry["data"]) if entry is not None else b""


def _entry_key(path: str) -> str:
    # Treat case and normalization aliases as potential collisions.
    folded = unicodedata.normalize("NFKD", path.casefold())
    return hashlib.sha256(os.fsencode(folded)).hexdigest()


def _directory_inventory(root_fd: int, paths: set[str]) -> dict:
    """Record entry names without reading files or descending into opaque trees."""
    ancestors = set()
    for path in paths:
        parent = path.rpartition("/")[0]
        while parent and parent not in ancestors:
            ancestors.add(parent)
            parent = parent.rpartition("/")[0]

    entries, directories = set(), set()
    count = 0

    def scan(fd: int, directory: str) -> None:
        nonlocal count
        before = _stamp(os.fstat(fd))
        with os.scandir(fd) as children:
            for child in children:
                count += 1
                if count > MAX_DIRECTORY_ENTRIES:
                    raise CheckpointError("파일 목록이 체크포인트 디렉터리 검사 한도를 넘었습니다.")
                path = f"{directory}/{child.name}" if directory else child.name
                entries.add(_entry_key(path))
                if path in ancestors and child.is_dir(follow_symlinks=False):
                    child_fd = os.open(child.name, DIR_FLAGS, dir_fd=fd)
                    try:
                        if _stat(child_fd, ".git") is None:
                            scan(child_fd, path)
                    finally:
                        os.close(child_fd)
        if _stamp(os.fstat(fd)) != before:
            raise CheckpointError("파일 목록을 확인하는 동안 작업 트리가 변경되었습니다.")
        directories.add(directory)

    scan(root_fd, "")
    return {"entries": sorted(entries), "directories": sorted(directories)}


def _proved_absent(path: str, directories: set[str], entries: set[str]) -> bool:
    while path:
        parent = path.rpartition("/")[0]
        if parent in directories:
            return _entry_key(path) not in entries
        path = parent
    return False


def _snapshot(scope: Scope, secrets: tuple[bytes, ...], previous: dict | None = None) -> dict:
    root = scope.root
    git_state, tracked = _git_state(root)
    others = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    paths = set(tracked) | set(map(os.fsdecode, others.split(b"\0")[:-1]))
    if previous:
        paths.update(previous["files"])
    if len(paths) > MAX_PATHS or any(not _safe_path(path) for path in paths):
        raise CheckpointError("파일 수 제한을 넘었거나 지원하지 않는 파일 경로가 있습니다.")
    ignored = _ignored(root, sorted(paths))
    files = {}
    excluded = {}
    size = 0
    root_fd = os.open(root, DIR_FLAGS)
    try:
        info = os.fstat(root_fd)
        inventory = _directory_inventory(root_fd, paths - ignored) if previous is None else previous.get("inventory", {})
        directories = set(inventory.get("directories", ()))
        entries = set(inventory.get("entries", ()))
        for path in sorted(paths):
            excluded_path = path in ignored or _sensitive(path) or tracked.get(path) == b"160000"
            uncertain = previous is not None and path not in previous["files"] and not _proved_absent(
                path, directories, entries,
            )
            entry = _entry(
                root_fd, path, secrets,
                exclude=excluded_path or uncertain,
            )
            if entry is None:
                continue
            if "data" not in entry:
                key = hashlib.sha256(os.fsencode(path)).hexdigest()
                if uncertain and not excluded_path and key not in previous["excluded"]:
                    raise CheckpointError(ABSENCE_REQUIRED)
                excluded[key] = entry["stamp"]
                continue
            size += entry["stamp"][3]
            if size > MAX_SNAPSHOT_BYTES:
                raise CheckpointError("작업 트리가 체크포인트 저장 한도를 넘었습니다.")
            files[path] = entry
        return {"root": [info.st_dev, info.st_ino], "git": git_state, "files": files,
                "excluded": excluded, "inventory": inventory}
    finally:
        os.close(root_fd)


def diff(before: dict, after: dict) -> list[FileChange]:
    """Compare supported file contents and modes. Restoration also checks stamps."""
    result = []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old is not None and new is not None:
            if old["data"] == new["data"] and old["stamp"][2] == new["stamp"][2] and old["gid"] == new["gid"]:
                continue
        result.append(FileChange(path, old, new))
    return result


@contextlib.contextmanager
def preflight(scope: Scope, changes: list[FileChange], identity: list, *, conflicts: dict[str, str] | None = None):
    """Validate all target paths before exposing a writable worktree descriptor."""
    root_identity, git_state = identity[:2]
    if git_state != _git_state(scope.root)[0]:
        raise CheckpointError("Git 상태 또는 무시 규칙이 바뀌었습니다. 복원할 수 없습니다.")
    ignored = _ignored(scope.root, [change.path for change in changes])
    root_fd = os.open(scope.root, DIR_FLAGS)
    try:
        info = os.fstat(root_fd)
        if [info.st_dev, info.st_ino] != root_identity:
            raise CheckpointError("작업 트리가 바뀌었습니다. 복원할 수 없습니다.")
        for change in changes:
            try:
                if identity[2:] != ["namespace-v1"] and change.before is None:
                    raise CheckpointError(ABSENCE_REQUIRED)
                if change.path in ignored:
                    raise CheckpointError("무시 규칙이 바뀌었습니다. 복원할 수 없습니다.")
                if _sensitive(change.path) or _entry(root_fd, change.path) != change.after:
                    raise CheckpointError(f"이후 변경과 충돌합니다. 복원할 수 없습니다. ({change.path})")
            except (OSError, CheckpointError) as exc:
                if conflicts is None:
                    raise
                conflicts[change.path] = _reason(exc)
        yield root_fd
    finally:
        os.close(root_fd)


class MessageCheckpoints:
    def __init__(self, directory: Path):
        self.directory = directory
        self.turns: dict[Path, set[str]] = {}
        self.overlaps: set[str] = set()
        self.restores: dict[Path, asyncio.Task] = {}

    def enter_turn(self, root: Path, turn: str) -> None:
        active = self.turns.setdefault(root, set())
        if active:
            self.overlaps.update(active | {turn})
        active.add(turn)

    def leave_turn(self, root: Path, turn: str) -> None:
        active = self.turns[root]
        active.remove(turn)
        if not active:
            del self.turns[root]
        self.overlaps.discard(turn)

    @contextlib.contextmanager
    def _db(self, scope: Scope):
        directory = self.directory
        resolved = directory.resolve()
        if resolved.is_relative_to(scope.root) or directory != resolved:
            raise CheckpointError("체크포인트는 작업 트리 밖의 비공개 저장소가 필요합니다.")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise CheckpointError("체크포인트 저장소 권한을 확인하세요.")
        path = directory / "messages.sqlite3"
        fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077):
                raise CheckpointError("체크포인트 데이터베이스 권한을 확인하세요.")
        finally:
            os.close(fd)
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("PRAGMA secure_delete = ON")
            conn.execute("""CREATE TABLE IF NOT EXISTS checkpoints (
                id TEXT PRIMARY KEY, workspace TEXT, thread TEXT, root TEXT,
                status TEXT, reason TEXT, baseline TEXT, changes TEXT, git TEXT
            )""")
            yield conn

    @staticmethod
    def _row(conn, scope: Scope, turn: str):
        return conn.execute(
            """SELECT status, reason, baseline, changes, git FROM checkpoints
               WHERE workspace=? AND thread=? AND root=? AND id=?""",
            (scope.workspace, scope.thread, str(scope.root), turn),
        ).fetchone()

    def capture_before(self, scope: Scope, turn: str, secrets: tuple[bytes, ...]) -> None:
        baseline, status, reason = None, "pending", ""
        try:
            baseline = json.dumps(_snapshot(scope, secrets))
        except (CheckpointError, OSError, subprocess.SubprocessError) as exc:
            status, reason = "unavailable", _reason(exc)
        with self._db(scope) as conn:
            conn.execute("BEGIN IMMEDIATE")
            count = conn.execute("SELECT count(*) FROM checkpoints").fetchone()[0]
            if count >= KEEP_CHECKPOINTS:
                removed = conn.execute("""DELETE FROM checkpoints WHERE id = (
                    SELECT id FROM checkpoints WHERE status NOT IN ('applying','recovery')
                    ORDER BY rowid LIMIT 1)""").rowcount
                if not removed:
                    raise CheckpointError("체크포인트 저장 한도에 도달했습니다.")
            conn.execute(
                "INSERT INTO checkpoints VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
                (turn, scope.workspace, scope.thread, str(scope.root), status, reason, baseline),
            )

    def capture_after(self, scope: Scope, turn: str, secrets: tuple[bytes, ...], *, blocked=lambda: False) -> None:
        with self._db(scope) as conn:
            row = self._row(conn, scope, turn)
        if not row or row[0] != "pending":
            return
        before = json.loads(row[2])
        status, reason, changes = "ready", "", []
        try:
            after = _snapshot(scope, secrets, before)
            if blocked():
                raise CheckpointError("턴 실행 중 다른 작업이 겹쳐 변경을 구분할 수 없습니다.")
            if before["root"] != after["root"] or before["git"] != after["git"]:
                raise CheckpointError("턴 실행 중 Git 브랜치 또는 인덱스가 변경되었습니다.")
            if before["excluded"] != after["excluded"]:
                raise CheckpointError("턴 실행 중 복원 대상에서 제외된 파일이 변경되었습니다.")
            changes = diff(before["files"], after["files"])
            if sum(entry["stamp"][3] for item in changes for entry in (item.before, item.after)
                   if entry is not None) > MAX_CHANGED_BYTES:
                raise CheckpointError("턴의 파일 변경이 체크포인트 저장 한도를 넘었습니다.")
        except (CheckpointError, OSError, subprocess.SubprocessError) as exc:
            status, reason = "unavailable", _reason(exc)
            changes = []
        with self._db(scope) as conn:
            conn.execute(
                """UPDATE checkpoints SET status=?, reason=?, baseline=NULL, changes=?, git=?
                   WHERE id=? AND status='pending'""",
                (status, reason, json.dumps([vars(change) for change in changes]),
                 json.dumps([before["root"], before["git"], "namespace-v1"]), turn),
            )

    def preview(self, scope: Scope, turn: str) -> dict:
        with self._db(scope) as conn:
            row = self._row(conn, scope, turn)
        if row is None:
            raise HTTPException(404, "체크포인트가 없거나 보관 범위를 벗어났습니다.")
        status, reason, _, encoded_changes, identity = row
        if status == "pending":
            reason = "턴이 아직 끝나지 않았거나 도중에 중단되었습니다."
        if status in {"applying", "recovery"}:
            reason = "복원이 중단되었습니다. 서버의 체크포인트와 .ana-restore- 복구 폴더를 확인하세요."
        if status == "restored":
            reason = "이미 복원한 체크포인트입니다."
        changes = [FileChange(**entry) for entry in json.loads(encoded_changes)] if status == "ready" else []
        conflicts: dict[str, str] = {}
        if changes:
            try:
                with preflight(scope, changes, json.loads(identity), conflicts=conflicts):
                    pass
            except (CheckpointError, OSError, subprocess.SubprocessError) as exc:
                status, reason, changes = "conflict", _reason(exc), []
        if conflicts:
            status, reason = "conflict", next(iter(conflicts.values()))
        items = [{**item, "conflict": conflicts.get(change.path, "")}
                 for change, item, _, _ in _selection_plans(scope, turn, changes)]
        return {"status": status, "reason": reason, "omissions": OMISSIONS, "changes": items}

    def restore(self, scope: Scope, turn: str, undo: list[str] | None = None) -> int:
        with self._db(scope) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, scope, turn)
            if not row or row[0] != "ready":
                raise CheckpointError("복원 가능한 체크포인트가 없거나 이미 사용되었습니다.")
            if conn.execute(
                "SELECT 1 FROM checkpoints WHERE root=? AND status IN ('applying','recovery')",
                (str(scope.root),),
            ).fetchone():
                raise CheckpointError("이 작업 공간에서 진행 중이거나 확인해야 할 복원이 있습니다.")
            changes = [FileChange(**entry) for entry in json.loads(row[3])]
            if undo is not None:
                changes = _selected_changes(scope, turn, changes, undo)
            if not changes:
                raise CheckpointError("복원할 파일 변경이 없습니다.")
            with preflight(scope, changes, json.loads(row[4])) as root_fd:
                conn.execute("UPDATE checkpoints SET status='applying', changes=? WHERE id=?",
                             (json.dumps([vars(change) for change in changes]), turn))
                conn.commit()  # Retain the actual restore targets even if interrupted.
                try:
                    for change in changes:
                        _apply(root_fd, turn, change)
                except (OSError, CheckpointError):
                    conn.execute("UPDATE checkpoints SET status='recovery' WHERE id=?", (turn,))
                    conn.commit()
                    raise CheckpointError(
                        "복원 중 작업 트리가 변경되었거나 쓰기에 실패했습니다. 일부 파일은 이미 복원되었을 수 있습니다. "
                        "체크포인트와 .ana-restore- 복구 폴더를 보존했습니다."
                    ) from None
                conn.execute("UPDATE checkpoints SET status='restored' WHERE id=?", (turn,))
        return len(changes)


def _apply(root_fd: int, turn: str, change: FileChange) -> None:
    with _parent(root_fd, change.path, create=change.before is not None) as (parent, name):
        if _read(parent, name) != change.after:
            raise CheckpointError("복원하는 동안 파일이 변경되었습니다.")
        scratch = f".ana-restore-{turn}-{uuid.uuid4().hex[:12]}"
        os.mkdir(scratch, 0o700, dir_fd=parent)
        fd = os.open(scratch, DIR_FLAGS, dir_fd=parent)
        try:
            if change.before is not None:
                flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
                with os.fdopen(os.open("before", flags, 0o600, dir_fd=fd), "wb") as stream:
                    stream.write(_contents(change.before))
                    stream.flush()
                    if os.fstat(stream.fileno()).st_gid != change.before["gid"]:
                        os.fchown(stream.fileno(), -1, change.before["gid"])
                    os.fchmod(stream.fileno(), stat.S_IMODE(change.before["stamp"][2]))
                    os.fsync(stream.fileno())
            if change.after is not None:
                os.rename(name, "after", src_dir_fd=parent, dst_dir_fd=fd)
                os.fsync(fd)
                os.fsync(parent)
                moved = _read(fd, "after")
                expected = change.after
                # A rename changes ctime. Check inode, mtime, mode and bytes.
                if (moved is None or moved.get("data") != expected["data"] or moved.get("gid") != expected["gid"]
                        or moved["stamp"][:-1] != expected["stamp"][:-1]):
                    # Put the displaced path back if a concurrent writer has not
                    # installed a new path. Keep the saved copy if that fails.
                    if moved is not None and not stat.S_ISDIR(moved["stamp"][2]):
                        os.link("after", name, src_dir_fd=fd, dst_dir_fd=parent, follow_symlinks=False)
                        os.fsync(parent)
                    raise CheckpointError("복원하는 동안 파일이 변경되었습니다.")
            if change.before is not None:
                # Link installs the new file only if the destination is still absent.
                os.link("before", name, src_dir_fd=fd, dst_dir_fd=parent)
            elif _stat(parent, name) is not None:
                raise CheckpointError("복원하는 동안 파일이 다시 생성되었습니다.")
            os.fsync(parent)
            if change.after is not None:
                if _read(fd, "after") != moved:
                    raise CheckpointError("복원하는 동안 기존 파일이 변경되었습니다.")
                os.unlink("after", dir_fd=fd)
            if change.before is not None:
                os.unlink("before", dir_fd=fd)
        finally:
            os.close(fd)
        os.rmdir(scratch, dir_fd=parent)
        os.fsync(parent)


def _reason(exc: Exception) -> str:
    return str(exc) if isinstance(exc, CheckpointError) else "체크포인트 저장소 또는 작업 트리에 접근할 수 없습니다."


router = APIRouter(prefix="/threads/{thread_id}/checkpoints")


async def _scope(request: Request, thread_id: str) -> Scope:
    pool = request.app.state.pool
    thread = await get_workspace(pool, thread_id)
    if thread is None or thread.archived:
        raise HTTPException(404, "대화를 찾을 수 없습니다.")
    owner = await get_workspace(pool, thread.conversation_of) if thread.conversation_of else thread
    if owner is None or owner.archived or Path(thread.path).resolve() != Path(owner.path).resolve():
        raise HTTPException(409, "대화의 작업 공간을 확인할 수 없습니다.")
    return Scope(owner.id, thread.id, Path(owner.path).resolve())


@router.get("/{turn}")
async def preview_checkpoint(request: Request, response: Response, thread_id: str, turn: UUID4) -> dict:
    scope = await _scope(request, thread_id)
    response.headers["Cache-Control"] = "no-store"
    try:
        return await asyncio.to_thread(request.app.state.message_checkpoints.preview, scope, turn.hex)
    except (CheckpointError, OSError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(409, _reason(exc)) from None


class RestoreConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmed: StrictBool
    undo: list[Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]] = Field(
        default_factory=list, min_length=1, max_length=MAX_PATHS + MAX_PREVIEW_BYTES // 16,
    )


@router.post("/{turn}/restore")
async def restore_checkpoint(request: Request, thread_id: str, turn: UUID4, body: RestoreConfirmation) -> dict:
    from apps.server.app.websocket import allowed_origins

    origin = request.headers.get("origin")
    if origin is not None and origin not in allowed_origins():
        raise HTTPException(403, "이 사이트에서는 복원을 요청할 수 없습니다.")
    if body.confirmed is not True or request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(400, "코드 복원을 명시적으로 확인해야 합니다.")
    scope = await _scope(request, thread_id)
    state = request.app.state
    store = state.message_checkpoints
    root = scope.root

    async def apply():
        async with merge_lock_for(str(root)), state.workspace_processes.lock:
            if (root in store.turns or state.runners.checkout_busy(root)
                    or any(owner == scope.workspace and entry.process.returncode is None
                           for (owner, _), entry in state.workspace_processes.items.items())):
                raise HTTPException(409, ACTIVE)
            try:
                restored = await asyncio.to_thread(store.restore, scope, turn.hex, body.undo or None)
            except (CheckpointError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
                raise HTTPException(409, _reason(exc)) from None
            finally:
                _git_status_cache.pop(str(root), None)
            return restored

    if root in store.restores:
        raise HTTPException(409, ACTIVE)
    task = asyncio.create_task(apply())
    store.restores[root] = task

    def finished(result):
        store.restores.pop(root, None)
        if not result.cancelled():
            result.exception()  # The browser may have disconnected.

    task.add_done_callback(finished)
    return {"restored": await asyncio.shield(task)}
