"""Linking ChatGPT accounts to the Codex CLI from the settings page.

The official CLI performs the whole exchange (`codex login --device-auth`) in
a throwaway CODEX_HOME. ANA reads the link and the one-time code off its
output and adopts the credential file once the CLI exits successfully. Nothing
else the CLI prints is logged, stored or returned.

Prompt format from codex-cli 0.177.4, which colors it even in a pipe:

    1. Open this link in your browser and sign in to your account
       https://auth.openai.com/codex/device

    2. Enter this one-time code (expires in 15 minutes)
       ABCD-12345
"""
import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel

from packages.governance.codex_accounts import (
    CONFIG,
    CodexAccountError,
    CodexAccounts,
    clean_label,
)

logger = logging.getLogger(__name__)

VERIFICATION_URL = "https://auth.openai.com/codex/device"
MAX_PENDING = 3
START_TIMEOUT_SECONDS = 30.0
CODE_LIFETIME_SECONDS = 15 * 60
# How long a finished attempt still answers a status poll.
KEEP_FINISHED_SECONDS = 10 * 60
MAX_FINISHED = 128
TERMINATE_GRACE_SECONDS = 3.0
MAX_OUTPUT_CHARS = 64 * 1024
# The login needs to find the CLI and reach the network, nothing else: the
# server's own environment holds database and provider credentials.
LOGIN_ENV = (
    "PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR", "CODEX_CA_CERTIFICATE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)

_ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~])")
_URL = re.compile(r"https?://\S+(?=\s)")
# The newline is part of the match so a code cut by a read is never accepted.
_CODE = re.compile(r"^[ \t]*([A-Z0-9]{4,8}-[A-Z0-9]{4,8})[ \t]*\r?\n", re.MULTILINE)
_EXPIRY = re.compile(r"expires in (\d{1,3}) minutes?")


def parse_prompt(output: str) -> Optional[tuple[str, int]]:
    """`(one-time code, lifetime in seconds)` once both lines have arrived.

    Raises when the CLI offers a code for any page but OpenAI's own."""
    text = _ANSI.sub("", output)
    code = _CODE.search(text)
    if code is None:
        return None
    before = text[:code.start()]
    if _URL.findall(before)[-1:] != [VERIFICATION_URL]:
        raise CodexAccountError("Codex CLI가 확인되지 않은 로그인 주소를 반환해 중단했습니다.", 502)
    expiry = _EXPIRY.search(before)
    lifetime = int(expiry.group(1)) * 60 if expiry else CODE_LIFETIME_SECONDS
    return code.group(1), max(60, min(lifetime, CODE_LIFETIME_SECONDS))


@dataclass
class LoginAttempt:
    label: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "pending"
    message: str = ""
    http_status: int = 502
    user_code: str = ""
    expires_at: float = 0.0
    finished_at: float = 0.0
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stopping: bool = False
    task: Optional[asyncio.Task] = None

    def finish(self, status: str, message: str = "", http_status: int = 502) -> None:
        self.status, self.message, self.http_status = status, message, http_status
        self.finished_at = time.monotonic()


class CodexLogins:
    """Device logins in progress. One per server process."""

    def __init__(
        self,
        store: CodexAccounts,
        source_home: os.PathLike | str,
        on_switch: Callable[[], None] = lambda: None,
        executable: str = "codex",
    ):
        self.store = store
        self.source_home = source_home
        self.on_switch = on_switch
        self.executable = executable
        self.attempts: dict[str, LoginAttempt] = {}
        # Logins die with the server, so whatever is still here was orphaned.
        try:
            store.clean_pending()
        except OSError as exc:
            logger.warning("codex login recovery failed: %s", type(exc).__name__)

    async def start(self, label: str) -> dict:
        label = clean_label(label)
        self._forget_finished()
        # Counted by task: an attempt being cleaned up still owns a process.
        if sum(not attempt.task.done() for attempt in self.attempts.values()) >= MAX_PENDING:
            raise CodexAccountError("진행 중인 로그인이 너무 많습니다. 기존 로그인을 취소하거나 잠시 후 시도해 주세요.", 429)
        attempt = LoginAttempt(label)
        attempt.task = asyncio.create_task(self._run(attempt), name="codex-login")
        self.attempts[attempt.id] = attempt
        ready = asyncio.create_task(attempt.ready.wait())
        try:
            await asyncio.wait({attempt.task, ready}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            await self._stop(attempt)
            raise
        finally:
            ready.cancel()
        if not attempt.ready.is_set():
            self.attempts.pop(attempt.id, None)
            raise CodexAccountError(
                attempt.message or "로그인을 시작하지 못했습니다. 다시 시도해 주세요.", attempt.http_status,
            )
        user_code, attempt.user_code = attempt.user_code, ""
        return {
            "login_id": attempt.id,
            "verification_url": VERIFICATION_URL,
            "user_code": user_code,
            "expires_in": max(1, int(attempt.expires_at - time.monotonic())),
        }

    def status(self, login_id: str) -> dict:
        self._forget_finished()
        attempt = self.attempts.get(login_id)
        if attempt is None:
            raise CodexAccountError("로그인 요청을 찾을 수 없습니다. 다시 시작해 주세요.", 404)
        return {"status": attempt.status, **({"message": attempt.message} if attempt.message else {})}

    async def cancel(self, login_id: str) -> None:
        """Stops a login. An unknown or ended one is already in that state."""
        attempt = self.attempts.get(login_id)
        if attempt is None:
            return
        if attempt.status == "completed":
            raise CodexAccountError("이미 연결이 완료된 로그인입니다.", 409)
        await self._stop(attempt)

    async def close(self) -> None:
        await asyncio.gather(*(self._stop(attempt) for attempt in list(self.attempts.values())))

    async def _stop(self, attempt: LoginAttempt) -> None:
        # Cancelled once at most: a second cancel would interrupt the cleanup.
        if attempt.status == "pending" and not attempt.stopping:
            attempt.stopping = True
            attempt.task.cancel()
        await asyncio.wait({attempt.task})
        if attempt.status == "pending":  # cancelled before its first step
            attempt.finish("failed", "로그인을 취소했습니다.")
        attempt.user_code = ""

    def _forget_finished(self) -> None:
        cutoff = time.monotonic() - KEEP_FINISHED_SECONDS
        finished = sorted(
            (attempt for attempt in self.attempts.values() if attempt.task.done()),
            key=lambda attempt: attempt.finished_at,
        )
        surplus = max(0, len(finished) - MAX_FINISHED)
        for index, attempt in enumerate(finished):
            if index < surplus or attempt.finished_at < cutoff:
                del self.attempts[attempt.id]

    async def _run(self, attempt: LoginAttempt) -> None:
        home: Optional[Path] = None
        process = None
        spawn = None
        try:
            async with asyncio.timeout(START_TIMEOUT_SECONDS) as limit:
                home = self.store.staging()
                (home / "config.toml").write_text(CONFIG, encoding="utf-8")
                spawn = asyncio.create_task(asyncio.create_subprocess_exec(
                    self.executable, "login", "--device-auth",
                    cwd=home,
                    env={
                        **{name: os.environ[name] for name in LOGIN_ENV if name in os.environ},
                        "HOME": str(home), "CODEX_HOME": str(home),
                    },
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    # The npm wrapper runs the native CLI as its child.
                    start_new_session=True,
                ))
                process = await asyncio.shield(spawn)
                output = ""
                while True:
                    # A child can inherit stdout and hold it open after the
                    # wrapper exits. Check its exit even if stdout never ends.
                    try:
                        chunk = await asyncio.wait_for(process.stdout.read(4096), 0.2)
                    except TimeoutError:
                        if process.returncode is None:
                            continue
                        break
                    if not chunk:
                        break
                    if attempt.ready.is_set() or len(output) >= MAX_OUTPUT_CHARS:
                        if process.returncode is not None:
                            break
                        continue  # Drained so the CLI never blocks on a full pipe.
                    output += chunk.decode("utf-8", errors="replace")
                    prompt = parse_prompt(output)
                    if prompt is not None:
                        attempt.user_code, lifetime = prompt
                        attempt.expires_at = time.monotonic() + lifetime
                        limit.reschedule(asyncio.get_running_loop().time() + lifetime)
                        output = ""
                        attempt.ready.set()
                return_code = await process.wait()
                await _reap(process)
                spawn = process = None
            if return_code == 0 and attempt.ready.is_set():
                # No await between adopting the login and recording it, so a
                # cancellation cannot land in the middle.
                switched = self.store.add(attempt.label, home, self.source_home)
                attempt.finish("completed")
                if switched:
                    self.on_switch()
            elif attempt.ready.is_set() and time.monotonic() >= attempt.expires_at - 5:
                self._expire(attempt)
            else:
                attempt.finish("failed", (
                    "ChatGPT 로그인을 완료하지 못했습니다. ChatGPT 보안 설정에서 기기 코드 로그인이 "
                    "허용되어 있는지 확인한 뒤 다시 시도해 주세요."
                ))
        except asyncio.CancelledError:
            attempt.finish("failed", "로그인을 취소했습니다.")
        except TimeoutError:
            if attempt.ready.is_set():
                self._expire(attempt)
            else:
                attempt.finish("failed", "Codex CLI가 로그인 코드를 제때 보내지 않았습니다. 다시 시도해 주세요.", 504)
        except FileNotFoundError:
            attempt.finish("failed", "서버에서 Codex CLI를 찾을 수 없습니다.", 503)
        except CodexAccountError as exc:
            attempt.finish("failed", str(exc), exc.status)
        except Exception as exc:  # noqa: BLE001 - only the type is logged: the
            # text may quote a path or something the CLI printed.
            logger.warning("codex login failed: %s", type(exc).__name__)
            if attempt.status == "pending":
                attempt.finish("failed", "로그인을 처리하지 못했습니다. 다시 시도해 주세요.", 500)
        finally:
            try:
                if process is None and spawn is not None:
                    with contextlib.suppress(OSError):
                        process = await spawn
                if process is not None:
                    await _reap(process)
            finally:
                if home is not None:
                    await delete_tree(home)

    @staticmethod
    def _expire(attempt: LoginAttempt) -> None:
        attempt.finish("expired", "로그인 코드가 만료되었습니다. 다시 시작해 주세요.")


async def _reap(process: asyncio.subprocess.Process) -> None:
    """Ends the whole process group and collects the CLI."""
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), TERMINATE_GRACE_SECONDS)
    # Also after a clean exit: a wrapper can leave its child behind.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    await process.wait()


async def delete_tree(path: Path) -> None:
    await asyncio.to_thread(shutil.rmtree, path, True)
    if os.path.lexists(path):
        logger.warning("a detached codex credential directory could not be deleted; retried at startup")


class _PrivateRoute(APIRoute):
    """Never cached, and every refusal is one Korean sentence in `detail`."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private(request: Request) -> Response:
            try:
                response = await handler(request)
            except CodexAccountError as exc:
                response = JSONResponse({"detail": str(exc)}, exc.status)
            except RequestValidationError:
                # FastAPI's own answer echoes the submitted body.
                response = JSONResponse({"detail": "요청 형식이 올바르지 않습니다."}, 422)
            except OSError as exc:
                logger.warning("codex account storage failed: %s", type(exc).__name__)
                response = JSONResponse({"detail": "Codex 계정 저장소를 사용할 수 없습니다."}, 500)
            response.headers["Cache-Control"] = "no-store"
            return response

        return private


router = APIRouter(prefix="/settings/codex", route_class=_PrivateRoute)


class ActiveAccount(BaseModel):
    id: str


class LoginStart(BaseModel):
    label: str


class LoginStatus(BaseModel):
    login_id: str


def _logins(request: Request) -> CodexLogins:
    return request.app.state.codex_logins


@router.get("/accounts")
async def list_accounts(request: Request) -> dict:
    logins = _logins(request)
    return logins.store.describe(logins.source_home)


@router.put("/active")
async def select_account(request: Request, body: ActiveAccount) -> dict:
    """Applies to Codex runs that start from now on, in every conversation."""
    logins = _logins(request)
    if logins.store.select(body.id):
        logins.on_switch()
    return logins.store.describe(logins.source_home)


@router.delete("/accounts/{account_id}")
async def remove_account(request: Request, account_id: str) -> dict:
    logins = _logins(request)
    detached = logins.store.remove(account_id)
    if detached is not None:
        await delete_tree(detached)
    return logins.store.describe(logins.source_home)


@router.post("/login")
async def start_login(request: Request, body: LoginStart) -> dict:
    return await _logins(request).start(body.label)


@router.post("/login/status")
async def login_status(request: Request, body: LoginStatus) -> dict:
    return _logins(request).status(body.login_id)


@router.delete("/login/{login_id}", status_code=204)
async def cancel_login(request: Request, login_id: str) -> Response:
    await _logins(request).cancel(login_id)
    return Response(status_code=204)
