"""On-demand code-server processes; secrets and launch tickets live only in memory."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import tempfile
import time
from dataclasses import dataclass, field

from fastapi import HTTPException

from apps.server.app.workspace_code_context import EditorContext
from apps.server.app.workspace_processes import port_ready, process_env

NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
DEFAULT_SETTINGS = {
    "telemetry.telemetryLevel": "off",
    "update.mode": "none",
    "workbench.startupEditor": "none",
    "terminal.integrated.defaultProfile.linux": "bash",
}


def has_connections(port: int) -> bool:
    """Linux TCP tables include browser WebSockets, without an optional psutil dep.

    If inspection is unavailable, keep the editor alive rather than interrupt work.
    Only accepted, established connections count (not listeners or TIME_WAIT).
    """
    try:
        for name in ("tcp", "tcp6"):
            for line in Path(f"/proc/net/{name}").read_text().splitlines()[1:]:
                fields = line.split()
                if int(fields[1].rsplit(":", 1)[1], 16) == port and fields[3] == "01":
                    return True
    except (OSError, ValueError, IndexError):
        return True
    return False


@dataclass
class CodeServer:
    workspace_id: str
    port: int
    process: asyncio.subprocess.Process
    password: str = field(repr=False)
    last_used: float = 0
    context: EditorContext | None = field(default=None, repr=False)


@dataclass
class LaunchTicket:
    workspace_id: str
    instance: CodeServer
    expires: float


class WorkspaceCodeServers:
    def __init__(self, *, clock=time.monotonic, connections=has_connections,
                 startup_seconds: float = 10, monitor_seconds: float = 15):
        self.root = Path(os.environ.get("ANA_STATE_DIR", os.path.expanduser("~/.ana"))) / "code-server"
        first = int(os.environ.get("ANA_CODE_SERVER_PORT_START", "8320"))
        last = int(os.environ.get("ANA_CODE_SERVER_PORT_END", "8339"))
        if not 1 <= first <= last <= 65535:
            raise ValueError("ANA_CODE_SERVER_PORT_START/END must be a valid port range")
        self.ports = range(first, last + 1)
        self.max_instances = max(1, int(os.environ.get("ANA_CODE_SERVER_MAX_INSTANCES", "2")))
        self.idle_seconds = max(1, float(os.environ.get("ANA_CODE_SERVER_IDLE_SECONDS", "1800")))
        self.clock, self.connections = clock, connections
        self.startup_seconds, self.monitor_seconds = startup_seconds, monitor_seconds
        self.items: dict[str, CodeServer] = {}
        self.tickets: dict[str, LaunchTicket] = {}
        # ponytail: one lock covers the default two editors; use per-workspace
        # locks only if serial startup becomes a throughput problem.
        self.lock = asyncio.Lock()
        self.monitor: asyncio.Task | None = None
        self.closed = False

    def start_monitor(self) -> None:
        if self.monitor is None:
            self.monitor = asyncio.create_task(self._monitor())

    def _directories(self, workspace_id: str) -> tuple[Path, Path, Path]:
        if not workspace_id or Path(workspace_id).name != workspace_id or workspace_id in (".", ".."):
            raise HTTPException(422, "작업 공간 ID를 확인하세요.")
        data = self.root / "workspaces" / workspace_id / "user-data"
        (data / "User").mkdir(parents=True, exist_ok=True)
        extensions = data.parent / "extensions"
        legacy = self.root / "extensions"
        if not extensions.exists():
            # Publish only a complete independent copy. A failed/interrupted seed
            # never becomes the live directory; an existing (even empty) one is
            # authoritative, so removed extensions stay removed after restart.
            with tempfile.TemporaryDirectory(prefix=".extensions-", dir=data.parent) as scratch:
                staged = Path(scratch) / "extensions"
                if legacy.exists():
                    shutil.copytree(legacy, staged, symlinks=False)
                    self._rebase_extensions(staged / "extensions.json", legacy, extensions)
                else:
                    staged.mkdir()
                staged.rename(extensions)
        # Named profiles also keep extension manifests under the existing User
        # directory. Retain their membership/metadata, but stop following legacy
        # absolute extension locations. Settings and all other files stay intact.
        for manifest in (data / "User" / "profiles").glob("*/extensions.json"):
            self._rebase_extensions(manifest, legacy, extensions)
        defaults = self.root / "settings.json"
        if not defaults.exists():
            defaults.write_text(json.dumps(DEFAULT_SETTINGS, indent=2) + "\n")
        # Seed once: project-specific edits survive restarts and default changes.
        settings = data / "User" / "settings.json"
        if not settings.exists():
            settings.write_bytes(defaults.read_bytes())
        # Ignore any HOME-level config (password/cert/socket overrides).
        config = data.parent / "config.yaml"
        config.write_text("{}\n")
        return extensions, data, config

    @staticmethod
    def _rebase_extensions(manifest: Path, source: Path, destination: Path) -> None:
        if not manifest.exists():
            return
        source, destination = source.absolute(), destination.absolute()
        try:
            records = json.loads(manifest.read_text())
            changed = False
            for record in records:
                location = record.get("location", {})
                if location.get("scheme") != "file":
                    continue
                old = location.get("path", location.get("fsPath"))
                if old and Path(old).is_relative_to(source):
                    relative = Path(old).relative_to(source)
                else:
                    # VS Code prefers relativeLocation, including for linked
                    # legacy extensions whose absolute URI points elsewhere.
                    relative = Path(record.get("relativeLocation", ""))
                    if (not record.get("relativeLocation") or relative.is_absolute()
                            or ".." in relative.parts or not (source / relative).exists()):
                        continue
                new = str(destination / relative)
                if location.get("path") != new or location.get("fsPath", new) != new:
                    location["path"] = new
                    if "fsPath" in location:
                        location["fsPath"] = new
                    if "external" in location:
                        location["external"] = Path(new).as_uri()
                    changed = True
        except (ValueError, TypeError, AttributeError):
            raise OSError(f"Invalid extension manifest: {manifest}") from None
        if changed:
            # Atomic replacement keeps an existing profile readable on failure.
            with tempfile.NamedTemporaryFile(dir=manifest.parent, delete=False) as temporary:
                pending = Path(temporary.name)
                try:
                    temporary.write((json.dumps(records) + "\n").encode())
                    temporary.close()
                    shutil.copymode(manifest, pending)
                    pending.replace(manifest)
                finally:
                    pending.unlink(missing_ok=True)

    async def ensure(self, workspace) -> CodeServer:
        async with self.lock:
            if self.closed:
                raise HTTPException(503, "서버 종료 중입니다. 잠시 후 다시 열어 주세요.")
            current = self.items.get(workspace.id)
            if current and current.process.returncode is None:
                current.last_used = self.clock()
                return current
            binary = shutil.which("code-server", path=process_env().get("PATH"))
            if not binary:
                raise HTTPException(503, "code-server가 설치되지 않았습니다. 운영자가 서버 이미지를 다시 빌드해야 합니다.")
            for entry in list(self.items.values()):
                if entry.process.returncode is not None:
                    await self._stop(entry)
            try:
                extensions, data, config = self._directories(workspace.id)
            except OSError:
                raise HTTPException(503, "code-server 설정 디렉터리를 만들 수 없습니다. 상태 볼륨 권한을 확인하세요.") from None
            if len(self.items) >= self.max_instances:
                await self._stop(min(self.items.values(), key=lambda item: item.last_used))
            port = None
            for candidate in self.ports:
                if all(item.port != candidate for item in self.items.values()) and not await port_ready(candidate):
                    port = candidate
                    break
            if port is None:
                raise HTTPException(503, "사용 가능한 code-server 포트가 없습니다. 포트 범위와 실행 중인 서비스를 확인하세요.")
            password = secrets.token_urlsafe(32)
            args = [binary, "--bind-addr", f"0.0.0.0:{port}", "--auth", "password",
                    "--disable-telemetry", "--disable-update-check", "--disable-workspace-trust",
                    "--ignore-last-opened", "--extensions-dir", str(extensions),
                    "--user-data-dir", str(data), "--config", str(config), str(workspace.path)]
            bridge = None
            try:
                bridge = await EditorContext.start(workspace.path, self.clock)
                process = await asyncio.create_subprocess_exec(
                    *args, cwd=workspace.path, env={
                        **process_env(), "PASSWORD": password,
                        "ANA_EDITOR_CONTEXT_SOCKET": bridge.socket_path,
                        "ANA_EDITOR_CONTEXT_ROOT": str(bridge.root),
                    },
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
                )
            except BaseException as exc:
                if bridge is not None:
                    await bridge.close()
                if isinstance(exc, OSError):
                    raise HTTPException(503, "code-server를 시작하지 못했습니다. 서버 이미지와 작업 폴더 권한을 확인하세요.") from None
                raise
            entry = CodeServer(workspace.id, port, process, password, self.clock(), bridge)
            self.items[workspace.id] = entry
            ready = False
            try:
                async with asyncio.timeout(self.startup_seconds):
                    while process.returncode is None:
                        if await port_ready(port) and process.returncode is None:
                            self.start_monitor()
                            ready = True
                            return entry
                        await asyncio.sleep(0.05)
                raise HTTPException(503, "code-server가 시작 중 종료되었습니다. 서버 이미지와 작업 폴더를 확인하세요.")
            except TimeoutError:
                raise HTTPException(503, "code-server 시작 시간이 초과되었습니다. 잠시 후 다시 시도하세요.") from None
            finally:
                if not ready:
                    await asyncio.shield(self._stop(entry))

    def issue_ticket(self, workspace_id: str, entry: CodeServer) -> str:
        self._expire_tickets()
        # Limit in-memory bearer credentials even under repeated authorized calls.
        if len(self.tickets) >= 256:
            self.tickets.pop(next(iter(self.tickets)))
        token = secrets.token_urlsafe(32)
        self.tickets[token] = LaunchTicket(workspace_id, entry, self.clock() + 120)
        return token

    async def consume_ticket(self, workspace_id: str, token: str) -> CodeServer:
        async with self.lock:
            ticket = self.tickets.pop(token, None)
            if ticket is None or ticket.workspace_id != workspace_id:
                raise HTTPException(404, "유효하지 않은 실행 링크입니다. VS Code 버튼을 다시 눌러 주세요.", headers=NO_STORE)
            if ticket.expires <= self.clock():
                raise HTTPException(410, "실행 링크가 만료되었습니다. VS Code 버튼을 다시 눌러 주세요.", headers=NO_STORE)
            entry = ticket.instance
            if (self.items.get(entry.workspace_id) is not entry or entry.process.returncode is not None
                    or not await port_ready(entry.port)):
                raise HTTPException(410, "편집기가 종료되었습니다. VS Code 버튼을 다시 눌러 주세요.", headers=NO_STORE)
            entry.last_used = self.clock()
            return entry

    def _expire_tickets(self) -> None:
        self.tickets = {key: ticket for key, ticket in self.tickets.items() if ticket.expires > self.clock()}

    async def _stop(self, entry: CodeServer) -> None:
        if entry.context is not None:
            await entry.context.close()
        # Signal the entire group even when its original parent has exited.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(entry.process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(entry.process.wait(), 3)
        except TimeoutError:
            pass
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(entry.process.pid, signal.SIGKILL)
            await entry.process.wait()
        self.items.pop(entry.workspace_id, None)
        self.tickets = {key: ticket for key, ticket in self.tickets.items() if ticket.instance is not entry}

    async def stop_workspace(self, workspace_id: str) -> None:
        async with self.lock:
            if entry := self.items.get(workspace_id):
                await self._stop(entry)

    async def sweep(self) -> None:
        async with self.lock:
            self._expire_tickets()
            for entry in list(self.items.values()):
                if entry.process.returncode is not None:
                    await self._stop(entry)
                elif await asyncio.to_thread(self.connections, entry.port):
                    entry.last_used = self.clock()
                elif self.clock() - entry.last_used >= self.idle_seconds:
                    await self._stop(entry)
                if entry.context is not None:
                    entry.context.expire()

    async def _monitor(self) -> None:
        while True:
            await asyncio.sleep(self.monitor_seconds)
            await self.sweep()

    async def close(self) -> None:
        if self.monitor:
            self.monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.monitor
        async with self.lock:
            self.closed = True
            for entry in list(self.items.values()):
                await self._stop(entry)
            self.tickets.clear()
