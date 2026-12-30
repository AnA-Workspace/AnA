"""One-use editor captures, scoped to a running editor and a chat conversation."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
from tempfile import TemporaryDirectory
from typing import Callable, Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.server.app.workspace_processes import process_env

LEASE_SECONDS = 120
WIRE_LIMIT = 65536
FILE_LIMIT = 1024 * 1024
TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")
SECRET_PATH = re.compile(
    r"(?:^|[_.-])(?:secrets?|credentials?|passwords?|tokens?|id_rsa|id_ed25519)(?:$|[_.-])"
    r"|\.(?:pem|key|p12|pfx|jks|kdbx)$", re.I,
)
SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b"
    r"|://[^/\s:@]+:[^/\s@]+@"
    r"|\b(?:password|passwd|secret|token|api[_-]?key)[\"']?\s*[:=]\s*[\"'][^\"'\r\n]+[\"']",
    re.I,
)
BLOCKED = "이 파일 또는 편집기 데이터를 첨부할 수 없습니다."
EXPIRED = "편집기 연결이 만료되었습니다. 다시 연결해 주세요."


class CaptureModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Position(CaptureModel):
    line: int = Field(ge=1, le=FILE_LIMIT + 1)
    column: int = Field(ge=1, le=FILE_LIMIT + 1)


class Selection(CaptureModel):
    start: Position
    end: Position
    text: str = Field(min_length=1, max_length=8192)


class Diagnostic(CaptureModel):
    position: Position
    severity: Literal["error", "warning", "information", "hint"]
    message: str = Field(min_length=1, max_length=512)


class Capture(CaptureModel):
    selection: Selection | None
    diagnostics: list[Diagnostic] = Field(max_length=20)


class FileClaim(CaptureModel):
    path: str = Field(min_length=1, max_length=1024)


def _validate_content(capture: Capture) -> None:
    if selection := capture.selection:
        start, end = selection.start, selection.end
        # VS Code positions count UTF-16 code units and the end is exclusive.
        lines = re.split(r"\r\n|\n|\r", selection.text)
        last = len(lines[-1].encode("utf-16-le")) // 2
        column = last + (start.column if len(lines) == 1 else 1)
        if (end.line, end.column) != (start.line + len(lines) - 1, column):
            raise ValueError
    fields = [(note.message, 512) for note in capture.diagnostics]
    if capture.selection:
        fields.append((capture.selection.text, 8192))
    for value, limit in fields:
        if (len(value.encode()) > limit or SECRET_TEXT.search(value)
                or any(ord(char) < 32 and char not in "\r\n\t" for char in value)):
            raise ValueError


def _file_identity(root: Path, relative: str) -> tuple:
    parts = relative.split("/")
    if (len(relative.encode()) > 1024 or "\\" in relative or re.match(r"^[A-Za-z]:", relative)
            or any(ord(char) < 32 or ord(char) == 127 for char in relative)
            or any(not part or part.startswith(".") or SECRET_PATH.search(part) for part in parts)):
        raise ValueError
    # Inspect path components without following symlinks, and never read file contents.
    directory = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
            # A nested repository may have independent exclude rules.
            try:
                os.stat(".git", dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError
        info = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > FILE_LIMIT:
            raise ValueError
    finally:
        os.close(directory)
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "--", "./" + relative], cwd=root,
        env=process_env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=2,
    )
    # Fail closed outside Git and on errors such as traversing a submodule boundary.
    if ignored.returncode != 1 or ignored.stderr:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass
class Consent:
    conversation: str
    code: str
    expires: float
    path: str = ""
    identity: tuple = ()
    capture: Capture | None = None


@dataclass
class EditorContext:
    root: Path
    clock: Callable[[], float]
    directory: TemporaryDirectory
    server: asyncio.Server | None = None
    pending: dict[str, Consent] = field(default_factory=dict)

    @classmethod
    async def start(cls, root, clock):
        # A short private path fits sockaddr_un even when the workspace path is long.
        directory = TemporaryDirectory(prefix="ana-editor-")
        bridge = cls(Path(root).absolute(), clock, directory)
        try:
            bridge.server = await asyncio.start_unix_server(
                bridge.handle, bridge.socket_path, limit=WIRE_LIMIT,
            )
        except BaseException:
            directory.cleanup()
            raise
        return bridge

    @property
    def socket_path(self) -> str:
        return str(Path(self.directory.name) / "bridge.sock")

    def expire(self) -> None:
        self.pending = {key: item for key, item in self.pending.items() if item.expires > self.clock()}

    def begin(self, conversation: str) -> dict:
        self.expire()
        if len(self.pending) >= 32:
            raise HTTPException(429, "편집기 연결이 너무 많습니다. 잠시 후 다시 시도하세요.")
        receipt, code = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.pending[receipt] = Consent(conversation, code, self.clock() + LEASE_SECONDS)
        return {"receipt": receipt, "code": code}

    def lookup(self, conversation: str, receipt: str) -> Consent:
        self.expire()
        item = self.pending.get(receipt)
        if item is None or item.conversation != conversation:
            raise HTTPException(410, EXPIRED)
        return item

    async def preview(self, conversation: str, receipt: str) -> dict:
        item = self.lookup(conversation, receipt)
        if item.capture is None:
            raise HTTPException(409, "VS Code에서 연결 코드를 입력한 뒤 다시 시도하세요.")
        # Consume before awaiting. The path must still be eligible at delivery.
        del self.pending[receipt]
        try:
            identity = await asyncio.to_thread(_file_identity, self.root, item.path)
        except (ValueError, OSError, subprocess.SubprocessError):
            raise HTTPException(422, BLOCKED) from None
        if self.server is None or item.expires <= self.clock() or identity != item.identity:
            raise HTTPException(410, EXPIRED)
        return {"path": item.path, **item.capture.model_dump()}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(8):
                code_frame = await reader.readuntil()
                if len(code_frame) > 35:
                    raise ValueError
                code = json.loads(code_frame)
                if not isinstance(code, str) or not TOKEN.fullmatch(code):
                    raise ValueError
                self.expire()
                item = next((item for item in self.pending.values()
                             if secrets.compare_digest(item.code, code)), None)
                if item is None:
                    raise ValueError
                # A single extension connection can fulfill each request.
                item.code = ""
                writer.write(b"authorized\n")
                await writer.drain()
                path = FileClaim.model_validate_json(await reader.readuntil()).path
                if not self.active(item):
                    raise ValueError
                identity = await asyncio.to_thread(_file_identity, self.root, path)
                if not self.active(item):
                    raise ValueError
                writer.write(b"ready\n")
                await writer.drain()
                capture = Capture.model_validate_json(await reader.readuntil())
                _validate_content(capture)
                current = await asyncio.to_thread(_file_identity, self.root, path)
                if not self.active(item) or current != identity:
                    raise ValueError
                item.path, item.identity, item.capture = path, identity, capture
                writer.write(b"ok\n")
                await writer.drain()
        except (ValueError, OSError, EOFError, subprocess.SubprocessError, TimeoutError, asyncio.LimitOverrunError):
            with suppress(OSError):
                writer.write(b"rejected\n")
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    def active(self, consent: Consent) -> bool:
        self.expire()
        return any(item is consent for item in self.pending.values())

    async def close(self) -> None:
        self.pending.clear()
        if self.server is not None:
            server, self.server = self.server, None
            server.close()
            await server.wait_closed()
        self.directory.cleanup()


async def context_request(request: Request, *, start: bool = False) -> str:
    # Keep receipts out of URLs, and avoid validation errors that echo request data.
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "편집기 연결 요청 형식을 확인하세요.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 256:
            raise HTTPException(413, "편집기 연결 요청이 너무 큽니다.")
        data.extend(chunk)
    try:
        body = json.loads(data)
        if start and body == {}:
            return ""
        if not start and isinstance(body, dict) and body.keys() == {"receipt"}:
            receipt = body["receipt"]
            if isinstance(receipt, str) and TOKEN.fullmatch(receipt):
                return receipt
    except ValueError:
        pass
    raise HTTPException(422, "편집기 연결 요청을 확인하세요.")
