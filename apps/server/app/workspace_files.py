"""Browse and edit text files inside a workspace checkout."""

import errno
import ctypes
import hashlib
import mimetypes
import os
import re
import stat
import subprocess
import time
import uuid
from contextlib import contextmanager
from tempfile import NamedTemporaryFile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from packages.governance.codex_accounts import account_storage
from packages.orchestrator.workspaces import get_workspace

router = APIRouter(prefix="/workspaces/{workspace_id}/files")
MAX_TEXT_BYTES = 1024 * 1024
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
_INTERNAL_PREFIXES = (".ana-restore-", ".ana-edit-", ".ana-upload-")
_git_status_cache: dict[str, tuple[float, dict[str, str], bool]] = {}


async def _location(request: Request, workspace_id: str, relative: str) -> tuple[Path, Path]:
    workspace = await get_workspace(request.app.state.pool, workspace_id)
    if workspace is None:
        raise HTTPException(404, "workspace not found")
    root = Path(workspace.path).resolve()
    if relative.startswith("/") or "\\" in relative or "\x00" in relative:
        raise HTTPException(400, "invalid file path")
    parts = Path(relative).parts
    if any(part in ("..", ".git") or part.startswith(_INTERNAL_PREFIXES) for part in parts):
        raise HTTPException(400, "invalid file path")
    target = root.joinpath(*parts)
    # Refuse symlinks even if they happen to point back into the checkout.
    if any(root.joinpath(*parts[:index]).is_symlink() for index in range(1, len(parts) + 1)):
        raise HTTPException(400, "symbolic links cannot be opened")
    if not target.resolve().is_relative_to(root):
        raise HTTPException(400, "file path escapes workspace")
    if target.is_relative_to(account_storage().resolve()):
        raise HTTPException(404, "file not found")
    return root, target


def _git_changes(root: Path) -> tuple[dict[str, str], bool]:
    key = str(root)
    cached = _git_status_cache.get(key)
    if cached and time.monotonic() - cached[0] < 1.5:
        return cached[1], cached[2]
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=root, capture_output=True, timeout=5, check=False,
        )
        if result.returncode:
            return {}, False
        records = result.stdout.split(b"\0")
        changes = {}
        index = 0
        while index < len(records):
            record = records[index]
            index += 1
            if len(record) < 4:
                continue
            status = record[:2].decode("ascii", "replace")
            path = record[3:].decode("utf-8", "replace")
            changes[path] = status
            if "R" in status or "C" in status:
                index += 1  # porcelain -z includes the original path next
        _git_status_cache[key] = (time.monotonic(), changes, True)
        if len(_git_status_cache) > 256:
            oldest = min(_git_status_cache, key=lambda path: _git_status_cache[path][0])
            _git_status_cache.pop(oldest, None)
        return changes, True
    except (OSError, subprocess.TimeoutExpired):
        return {}, False


def _git_ignored(root: Path, paths: list[str]) -> dict[str, str]:
    if not paths:
        return {}
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-v", "-z", "--stdin"], cwd=root,
            input=b"\0".join(path.encode("utf-8") for path in paths) + b"\0",
            capture_output=True, timeout=5, check=False,
        )
        fields = result.stdout.split(b"\0")
        return {
            fields[index + 3].decode("utf-8", "replace"): fields[index + 2].decode("utf-8", "replace")
            for index in range(0, len(fields) - 3, 4)
        }
    except (OSError, subprocess.TimeoutExpired):
        return {}


def _git_branch(root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "branch", "--show-current"], cwd=root,
            capture_output=True, text=True, timeout=5, check=False,
        )
        return result.stdout.strip() or None if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_summary(changes: dict[str, str]) -> dict[str, int]:
    counts = {"staged": 0, "modified": 0, "untracked": 0, "conflicts": 0}
    for status in changes.values():
        if "U" in status or status in ("AA", "DD"):
            counts["conflicts"] += 1
        elif status == "??":
            counts["untracked"] += 1
        else:
            if status[0] != " ":
                counts["staged"] += 1
            if status[1] != " ":
                counts["modified"] += 1
    return counts


@router.get("")
async def list_files(request: Request, workspace_id: str, path: str = "") -> dict:
    root, directory = await _location(request, workspace_id, path)
    if not directory.is_dir():
        raise HTTPException(404, "directory not found")
    changes, git = _git_changes(root)
    dirty_dirs = {
        "/".join(name.split("/")[:index])
        for name in changes for index in range(1, len(name.split("/")))
    }
    account_root = account_storage().resolve()
    children = [child for child in directory.iterdir()
                if child.name != ".git" and not child.name.startswith(_INTERNAL_PREFIXES)
                and not child.is_symlink() and child != account_root]
    ignored = _git_ignored(root, [child.relative_to(root).as_posix() for child in children]) if git else {}
    entries = []
    for child in children:
        relative = child.relative_to(root).as_posix()
        direct = changes.get(relative)
        entries.append({
            "name": child.name, "path": relative, "directory": child.is_dir(),
            "git_status": ("!!" if relative in ignored else direct or ("*" if relative in dirty_dirs else None)),
            "git_ignore_rule": ignored.get(relative),
        })
    entries.sort(key=lambda entry: (not entry["directory"], entry["name"].lower()))
    return {
        "entries": entries, "git": git,
        "branch": _git_branch(root) if git and not path else None,
        "summary": _git_summary(changes),
    }


@router.get("/history")
async def git_history(request: Request, workspace_id: str) -> dict:
    root, _ = await _location(request, workspace_id, "")
    try:
        head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=root,
                              capture_output=True, timeout=5, check=False)
        # NUL and unit separators keep subjects, names, and refs separate from
        # topology. --all includes remote-tracking refs without fetching.
        result = subprocess.run(
            ["git", "log", "--all", *([] if head.returncode else ["HEAD"]),
             "--topo-order", "--date=short", "--max-count=200",
             "--format=%H%x1f%P%x1f%D%x1f%s%x1f%an%x1f%ad%x00"],
            cwd=root, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, "Git 이력을 읽지 못했습니다") from exc
    if result.returncode:
        raise HTTPException(500, "Git 이력을 읽지 못했습니다")
    commits = []
    for record in result.stdout.split("\0"):
        if not record.strip():
            continue
        fields = record.strip("\n").split("\x1f")
        if len(fields) != 6:
            raise HTTPException(500, "Git 이력을 읽지 못했습니다")
        oid, parents, refs, subject, author, date = fields
        commits.append({"id": oid, "parents": parents.split() if parents else [],
                        "refs": refs, "subject": subject, "author": author, "date": date})
    return {"commits": commits, "empty": not commits}


def _editable_file(target: Path) -> tuple[bytes, str]:
    if not target.is_file():
        raise HTTPException(404, "file not found")
    if target.suffix.lower() == ".pdf":
        raise HTTPException(415, "PDF file cannot be edited")
    with target.open("rb") as stream:
        data = stream.read(MAX_TEXT_BYTES + 1)
    if len(data) > MAX_TEXT_BYTES:
        raise HTTPException(413, "file is too large to edit")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(415, "binary file cannot be edited") from exc
    if "\x00" in content:
        raise HTTPException(415, "binary file cannot be edited")
    return data, content


@router.get("/content")
async def read_file(request: Request, workspace_id: str, path: str) -> dict:
    _, target = await _location(request, workspace_id, path)
    data, content = _editable_file(target)
    return {"content": content, "revision": hashlib.sha256(data).hexdigest()}


@router.get("/preview")
async def preview_file(request: Request, workspace_id: str, path: str) -> FileResponse:
    _, target = await _location(request, workspace_id, path)
    if not target.is_file():
        raise HTTPException(404, "file not found")
    mime, _ = mimetypes.guess_type(target.name)
    pdf = mime == "application/pdf" and target.suffix.lower() == ".pdf"
    if not pdf and mime not in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/svg+xml"}:
        raise HTTPException(415, "preview is not available for this file")
    if target.stat().st_size > 10 * 1024 * 1024:
        raise HTTPException(413, "file is too large to preview")
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if pdf:
        with target.open("rb") as stream:
            if not re.fullmatch(rb"%PDF-\d\.\d", stream.read(8)):
                raise HTTPException(415, "invalid PDF header")
        # A sandbox policy disables the browser's built-in PDF viewer.
        headers["Content-Security-Policy"] = "default-src 'none'"
        return FileResponse(target, media_type="application/pdf", filename=target.name,
                            content_disposition_type="inline", headers=headers)
    headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(target, media_type=mime, headers=headers)


class FileUpdate(BaseModel):
    content: str
    revision: str


class FileMove(BaseModel):
    path: str
    destination: str


async def _mutation_path(request: Request, workspace_id: str, path: str):
    root, target = await _location(request, workspace_id, path)
    parts = tuple(path.split("/"))
    if any(part in ("", ".", "..", ".ana") for part in parts) or account_storage().resolve().is_relative_to(target):
        raise HTTPException(400, "invalid file path")
    return root, parts


@contextmanager
def _file_mutation(request: Request, root: Path):
    checkpoints = getattr(request.app.state, "message_checkpoints", None)
    if checkpoints is not None and root in checkpoints.restores:
        raise HTTPException(409, "이 작업 공간에서 코드 복원이 진행 중입니다.")
    try:
        yield
    except FileExistsError as exc:
        raise HTTPException(409, "file already exists") from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "file or directory not found") from exc
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EISDIR):
            raise HTTPException(400, "invalid file path") from exc
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise HTTPException(403, "file operation denied") from exc
        if exc.errno in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP, errno.EXDEV):
            raise HTTPException(503, "atomic file operation unavailable") from exc
        raise HTTPException(500, "file operation failed") from exc
    _git_status_cache.pop(str(root), None)
    if checkpoints is not None:
        checkpoints.overlaps.update(checkpoints.turns.get(root, ()))


def _verify_regular(directory: int, name: str, expected: os.stat_result):
    try:
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError as exc:
        raise HTTPException(409, "file changed during operation") from exc
    if (not stat.S_ISREG(current.st_mode)
            or (current.st_dev, current.st_ino) != (expected.st_dev, expected.st_ino)):
        raise HTTPException(409, "file changed during operation")


@contextmanager
def _regular_entry(directory: int, name: str):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise HTTPException(400, "only regular files are supported")
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise HTTPException(409, "file changed during operation")
        _verify_regular(directory, name, info)
        yield info
    finally:
        os.close(descriptor)


def _verify_parent(root: Path, parts: tuple[str, ...], directory: int):
    with _upload_directory(root, parts) as current:
        latest, original = os.fstat(current), os.fstat(directory)
        if (latest.st_dev, latest.st_ino) != (original.st_dev, original.st_ino):
            raise HTTPException(409, "file directory changed")


def _rename_noreplace(source_fd: int, source: str, destination_fd: int, destination: str):
    # Linux renameat2 is atomic across both names. Never fall back to a
    # check-then-rename or link/unlink sequence that can overwrite or split a move.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, "renameat2 unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(source_fd, os.fsencode(source), destination_fd, os.fsencode(destination), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


@router.post("/move")
async def move_file(request: Request, workspace_id: str, body: FileMove) -> dict:
    root, source = await _mutation_path(request, workspace_id, body.path)
    destination_root, destination = await _mutation_path(request, workspace_id, body.destination)
    if root != destination_root:
        raise HTTPException(409, "workspace changed during operation")
    with _file_mutation(request, root):
        with _upload_directory(root, source[:-1]) as source_fd, _upload_directory(root, destination[:-1]) as destination_fd:
            with _regular_entry(source_fd, source[-1]) as original:
                _verify_parent(root, source[:-1], source_fd)
                _verify_parent(root, destination[:-1], destination_fd)
                _verify_regular(source_fd, source[-1], original)
                _rename_noreplace(source_fd, source[-1], destination_fd, destination[-1])
    return {"path": body.destination}


@router.delete("/entry")
async def delete_entry(request: Request, workspace_id: str, path: str) -> dict:
    root, parts = await _mutation_path(request, workspace_id, path)
    with _file_mutation(request, root):
        with _upload_directory(root, parts[:-1]) as directory:
            with _regular_entry(directory, parts[-1]) as original:
                _verify_parent(root, parts[:-1], directory)
                _verify_regular(directory, parts[-1], original)
                os.unlink(parts[-1], dir_fd=directory)
    return {"path": path}


@contextmanager
def _upload_directory(root: Path, parts: tuple[str, ...]):
    # Walk existing directories without following links, including links swapped
    # in after _location checked the path. Keep the parent pinned during I/O.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(root, flags)
    try:
        for part in parts:
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


@router.post("/upload", status_code=201)
async def upload_file(request: Request, workspace_id: str, path: str) -> dict:
    root, target = await _location(request, workspace_id, path)
    parts = path.split("/")
    # Interpret internal paths relative to the selected workspace, so a branch
    # under its parent's .ana/branches remains usable through its own ID.
    if any(part in ("", ".", "..", ".ana") for part in parts):
        raise HTTPException(400, "invalid file path")
    checkpoints = getattr(request.app.state, "message_checkpoints", None)
    if checkpoints is not None and root in checkpoints.restores:
        raise HTTPException(409, "이 작업 공간에서 코드 복원이 진행 중입니다.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/octet-stream":
        raise HTTPException(415, "expected application/octet-stream")
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise HTTPException(400, "invalid content length")
        normalized = length.lstrip("0") or "0"
        if len(normalized) > len(str(MAX_UPLOAD_BYTES)) or int(normalized) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "file is too large to upload")

    try:
        with _upload_directory(root, tuple(parts[:-1])) as directory:
            try:
                os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise HTTPException(409, "file already exists")
            temporary = f".ana-upload-{uuid.uuid4().hex}"
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=directory)
            created = os.fstat(descriptor)
            # Keep the created inode alive through publication and cleanup;
            # unlinking its name must not allow inode reuse to pass the checks.
            with os.fdopen(descriptor, "wb") as stream:
                try:
                    size = 0
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > MAX_UPLOAD_BYTES:
                            raise HTTPException(413, "file is too large to upload")
                        for offset in range(0, len(chunk), 64 * 1024):
                            stream.write(chunk[offset:offset + 64 * 1024])
                    stream.flush()
                    os.fsync(stream.fileno())
                    if checkpoints is not None and root in checkpoints.restores:
                        raise HTTPException(409, "이 작업 공간에서 코드 복원이 진행 중입니다.")
                    # Recheck the parent after streaming; a renamed directory or
                    # replacement symlink must not redirect the published file.
                    with _upload_directory(root, tuple(parts[:-1])) as current:
                        latest, original = os.fstat(current), os.fstat(directory)
                        if (latest.st_dev, latest.st_ino) != (original.st_dev, original.st_ino):
                            raise HTTPException(409, "upload directory changed")
                    try:
                        staged = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
                    except FileNotFoundError as exc:
                        raise HTTPException(409, "upload staging file changed") from exc
                    if (not stat.S_ISREG(staged.st_mode)
                            or (staged.st_dev, staged.st_ino) != (created.st_dev, created.st_ino)):
                        raise HTTPException(409, "upload staging file changed")
                    # link() publishes a completed file exclusively: never replace
                    # a competing upload, editor save, directory, or symlink.
                    os.link(temporary, parts[-1], src_dir_fd=directory,
                            dst_dir_fd=directory, follow_symlinks=False)
                finally:
                    try:
                        remaining = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        if (remaining.st_dev, remaining.st_ino) == (created.st_dev, created.st_ino):
                            os.unlink(temporary, dir_fd=directory)
    except FileExistsError as exc:
        raise HTTPException(409, "file already exists") from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "directory not found") from exc
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise HTTPException(400, "invalid upload directory") from exc
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise HTTPException(403, "cannot write to upload directory") from exc
        raise HTTPException(500, "file upload failed") from exc

    _git_status_cache.pop(str(root), None)
    if checkpoints is not None:
        checkpoints.overlaps.update(checkpoints.turns.get(root, ()))
    return {"path": target.relative_to(root).as_posix()}


@router.put("/content")
async def write_file(request: Request, workspace_id: str, path: str, body: FileUpdate) -> dict:
    root, target = await _location(request, workspace_id, path)
    checkpoints = getattr(request.app.state, "message_checkpoints", None)
    if checkpoints is not None and root in checkpoints.restores:
        raise HTTPException(409, "이 작업 공간에서 코드 복원이 진행 중입니다.")
    current, _ = _editable_file(target)
    if hashlib.sha256(current).hexdigest() != body.revision:
        raise HTTPException(409, "file changed since it was opened")
    data = body.content.encode("utf-8")
    if len(data) > MAX_TEXT_BYTES:
        raise HTTPException(413, "file is too large to edit")
    if b"\x00" in data:
        raise HTTPException(415, "binary file cannot be edited")

    # Stage in the same directory to preserve the original after a failed
    # write. Check again immediately before replacing a live checkout file.
    mode = stat.S_IMODE(target.stat().st_mode)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, prefix=".ana-edit-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        if target.is_symlink() or not target.is_file():
            raise HTTPException(409, "file changed since it was opened")
        with target.open("rb") as stream:
            if stream.read(MAX_TEXT_BYTES + 1) != current:
                raise HTTPException(409, "file changed since it was opened")
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    _git_status_cache.pop(str(root), None)
    if checkpoints is not None:
        checkpoints.overlaps.update(checkpoints.turns.get(root, ()))
    return {"revision": hashlib.sha256(data).hexdigest()}
