"""ChatGPT accounts ANA can run the Codex CLI with.

Every linked account owns a complete CODEX_HOME, so its credentials, token
refreshes and rollouts never meet another account's:

    $ANA_STATE_DIR/codex_accounts/accounts.json    ids, labels, the active id
    $ANA_STATE_DIR/codex_accounts/homes/<id>/      one CODEX_HOME per account
    $ANA_STATE_DIR/codex_accounts/pending/         unfinished logins, removals

"host" is the login the machine already had (~/.codex). It is the default,
is never stored here, and nothing in this module writes to it.

Changes are made from the server's event loop without awaiting in between, so
they are serialized; readers on other threads see whole files because every
write is a rename.
"""
import contextlib
import json
import os
import re
import shutil
import stat
import tempfile
import tomllib
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

HOST_ID = "host"
HOST_LABEL = "서버 기본 로그인"
DIRECTORY = "codex_accounts"
MAX_LABEL_CHARS = 60
MAX_AUTH_BYTES = 1024 * 1024
# The credential has to be a file in the account's own home: a keyring is one
# per machine, which is exactly the sharing these homes exist to prevent.
CONFIG = 'cli_auth_credentials_store = "file"\n'
# Each of these outranks or redirects the login stored in CODEX_HOME.
OVERRIDING_ENV = (
    "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "CODEX_SQLITE_HOME", "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "CODEX_REFRESH_TOKEN_URL_OVERRIDE", "CODEX_REVOKE_TOKEN_URL_OVERRIDE",
)
_ID = re.compile(r"[0-9a-f]{32}")


class CodexAccountError(Exception):
    """A refusal whose text is safe to show to the user."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def default_state_dir() -> Path:
    return Path(os.environ.get("ANA_STATE_DIR", os.path.expanduser("~/.ana")))


def clean_label(value: object) -> str:
    label = value.strip() if isinstance(value, str) else ""
    if not label or len(label) > MAX_LABEL_CHARS or any(
        unicodedata.category(char).startswith("C") for char in label
    ):
        raise CodexAccountError(f"계정 이름은 1~{MAX_LABEL_CHARS}자로 입력해 주세요.", 422)
    return label


def _private_dir(path: Path) -> Path:
    """`path` as a directory only this user can enter, never through a link."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not _is_dir(path):
        raise CodexAccountError("Codex 계정 저장소 경로가 안전하지 않습니다.", 500)
    os.chmod(path, 0o700)
    return path


def _is_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _read_json(path: Path, *, follow: bool = False):
    """Parsed JSON from a regular file. Raises OSError or ValueError."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (0 if follow else os.O_NOFOLLOW))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (not follow and info.st_nlink != 1):
            raise ValueError("not a regular file")
        return json.loads(handle.read(MAX_AUTH_BYTES))


def _write_private(path: Path, text: str) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(fd)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def has_chatgpt_login(home: Path) -> bool:
    if not _is_dir(home):
        return False
    try:
        auth = _read_json(home / "auth.json")
    except (OSError, ValueError):
        return False
    tokens = auth.get("tokens") if isinstance(auth, dict) else None
    return isinstance(tokens, dict) and auth.get("auth_mode", "chatgpt") == "chatgpt" and all(
        isinstance(tokens.get(name), str) and tokens[name]
        for name in ("access_token", "refresh_token")
    )


def redact_cli_error(account: Optional["CodexAccount"], text: str) -> str:
    """The CLI can include a provider's error body in a turn failure."""
    if account is None or not account.managed or not account.store.usable(account.id):
        return text
    try:
        auth = _read_json(account.home / "auth.json")
        tokens = auth.get("tokens", {})
    except (OSError, ValueError, AttributeError):
        return text
    for name in ("access_token", "refresh_token", "id_token"):
        value = tokens.get(name) if isinstance(tokens, dict) else None
        if isinstance(value, str) and value:
            text = text.replace(value, "[REDACTED]")
    return text


def host_available(state_dir: os.PathLike | str, source_home: os.PathLike | str) -> bool:
    """Whether the machine's own Codex setup looks usable.

    Errs towards yes. The answer decides whether a first login may take over
    by itself, and displacing a working setup is the worse mistake."""
    if os.environ.get("CODEX_API_KEY") or os.environ.get("CODEX_ACCESS_TOKEN"):
        return True
    for home in (Path(source_home), Path(state_dir) / "codex_home"):
        try:
            auth = _read_json(home / "auth.json", follow=True)
        except (OSError, ValueError):
            continue
        if isinstance(auth, dict) and (auth.get("tokens") or auth.get("OPENAI_API_KEY")):
            return True
    try:
        config = tomllib.loads((Path(source_home) / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        config.get("model_provider", "openai") != "openai"
        or config.get("cli_auth_credentials_store", "file") != "file"
    )


# Runs per account home: [adapter, still streaming]. A cancelled stream can end
# before its process does, so the process is consulted as well.
_RUNS: dict[str, list[list]] = {}


def _live_runs(home: Path) -> list[list]:
    live = []
    for run in _RUNS.pop(str(home), []):
        process = getattr(run[0], "_process", None)
        if run[1] or (process is not None and process.returncode is None):
            live.append(run)
    if live:
        _RUNS[str(home)] = live
    return live


@dataclass(frozen=True)
class CodexAccount:
    """The account one adapter was built for. It never changes afterwards."""

    id: str
    store: "CodexAccounts"

    @property
    def managed(self) -> bool:
        return self.id != HOST_ID

    @property
    def home(self) -> Path:
        return self.store.home(self.id)

    def is_current(self) -> bool:
        return self.store.active().id == self.id

    def problem(self) -> str:
        """Why a run cannot start, or "". Another account is never substituted."""
        if self.managed and not self.store.usable(self.id):
            return "선택한 ChatGPT 계정을 사용할 수 없습니다. 설정에서 Codex 계정을 다시 선택해 주세요."
        return ""

    @contextlib.contextmanager
    def running(self, adapter) -> Iterator[None]:
        """Marks the home as in use, which is what blocks its removal."""
        if not self.managed:
            yield
            return
        _live_runs(self.home)
        run = [adapter, True]
        _RUNS.setdefault(str(self.home), []).append(run)
        try:
            yield
        finally:
            run[1] = False
            _live_runs(self.home)

    def owns_session(self, session_id: str, home: os.PathLike | str) -> bool:
        """Whether this account's home holds the conversation's saved rollout."""
        if not self.managed and not self.store.exists():
            return True
        if not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
            return False
        return any(
            path.is_file() and not path.is_symlink()
            for sessions in (Path(home) / "sessions", Path(home) / "archived_sessions")
            if _is_dir(sessions)
            for path in sessions.rglob(f"rollout-*-{session_id}.jsonl")
        )


class CodexAccounts:
    def __init__(self, state_dir: Optional[os.PathLike | str] = None):
        self.state_dir = (Path(state_dir) if state_dir is not None else default_state_dir()).absolute()
        self.root = self.state_dir / DIRECTORY
        self.registry = self.root / "accounts.json"

    def exists(self) -> bool:
        return os.path.lexists(self.registry)

    def usable(self, account_id: str) -> bool:
        return (
            _ID.fullmatch(account_id) is not None
            and _is_dir(self.root)
            and _is_dir(self.root / "homes")
            and has_chatgpt_login(self.home(account_id))
        )

    def home(self, account_id: str) -> Path:
        """An account's CODEX_HOME. The id is checked because it arrives in URLs."""
        if account_id == HOST_ID:
            return self.state_dir / "codex_home"
        # An unreadable registry yields the id "", whose home never exists.
        name = account_id if _ID.fullmatch(account_id) else "unavailable"
        return self.root / "homes" / name

    def _load(self) -> dict:
        if os.path.lexists(self.root) and not _is_dir(self.root):
            raise CodexAccountError("Codex 계정 저장소 경로가 안전하지 않습니다.", 500)
        if not self.exists():
            return {"active_id": HOST_ID, "accounts": []}
        try:
            data = _read_json(self.registry)
            accounts = [{"id": item["id"], "label": item["label"]} for item in data["accounts"]]
            known = {item["id"] for item in accounts}
            if (
                not all(isinstance(item["label"], str) and _ID.fullmatch(item["id"]) for item in accounts)
                or len(known) != len(accounts)
                or data["active_id"] not in known | {HOST_ID}
            ):
                raise ValueError("invalid registry")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Not treated as "no accounts": that would silently run work on the
            # host login and let the next write erase the list.
            raise CodexAccountError("Codex 계정 목록을 읽을 수 없습니다. 서버 저장소를 확인해 주세요.", 500) from exc
        return {"active_id": data["active_id"], "accounts": accounts}

    def _save(self, data: dict) -> None:
        _private_dir(self.root)
        _write_private(self.registry, json.dumps({"version": 1, **data}, ensure_ascii=False, indent=2))

    def describe(self, source_home: os.PathLike | str) -> dict:
        data = self._load()
        return {
            "active_id": data["active_id"],
            "accounts": [
                {"id": HOST_ID, "label": HOST_LABEL,
                 "available": host_available(self.state_dir, source_home)},
                *({**item, "available": self.usable(item["id"])}
                  for item in data["accounts"]),
            ],
        }

    def active(self) -> CodexAccount:
        try:
            return CodexAccount(self._load()["active_id"], self)
        except CodexAccountError:
            return CodexAccount("", self)

    def select(self, account_id: str) -> bool:
        """Changes the account new runs use. Returns whether it changed."""
        data = self._load()
        self._require(data, account_id)
        if account_id != HOST_ID and not self.usable(account_id):
            raise CodexAccountError("이 계정의 로그인 정보를 사용할 수 없습니다. 다시 로그인해 주세요.", 409)
        if data["active_id"] == account_id:
            return False
        self._save({**data, "active_id": account_id})
        return True

    def staging(self) -> Path:
        _private_dir(self.root)
        return Path(tempfile.mkdtemp(dir=_private_dir(self.root / "pending")))

    def clean_pending(self) -> None:
        # A crash may leave unfinished staging or a removal after its settings
        # were saved. Restore a detached home when the registry still owns it.
        pending = self.root / "pending"
        if not _is_dir(self.root) or not _is_dir(pending):
            return
        try:
            known = {item["id"] for item in self._load()["accounts"]}
        except CodexAccountError:
            return
        for entry in pending.iterdir():
            if not _is_dir(entry):
                continue
            account_id = entry.name.removeprefix("remove-")
            if entry.name.startswith("remove-") and account_id in known:
                home = self.home(account_id)
                if _is_dir(home.parent) and not os.path.lexists(home) and os.path.lexists(entry / "home"):
                    os.rename(entry / "home", home)
                else:
                    continue
            shutil.rmtree(entry, ignore_errors=True)

    def add(self, label: str, login_home: Path, source_home: os.PathLike | str) -> bool:
        """Adopts a finished login. Returns whether it became the active account.

        Only the credential is taken: the CLI's login log stays behind."""
        data = self._load()
        if not has_chatgpt_login(login_home):
            raise CodexAccountError("로그인 정보를 확인하지 못했습니다. 다시 시도해 주세요.", 502)
        account_id = uuid.uuid4().hex
        _private_dir(self.root)
        _private_dir(self.root / "homes")
        home = self.home(account_id)
        home.mkdir(mode=0o700)
        takes_over = (
            data["active_id"] == HOST_ID
            and not any(self.usable(item["id"]) for item in data["accounts"])
            and not host_available(self.state_dir, source_home)
        )
        try:
            _write_private(home / "config.toml", CONFIG)
            os.replace(login_home / "auth.json", home / "auth.json")
            os.chmod(home / "auth.json", 0o600)
            self._save({
                "active_id": account_id if takes_over else data["active_id"],
                "accounts": [*data["accounts"], {"id": account_id, "label": label}],
            })
        except BaseException:
            for name in ("auth.json", "config.toml"):
                (home / name).unlink(missing_ok=True)
            home.rmdir()
            raise
        return takes_over

    def remove(self, account_id: str) -> Optional[Path]:
        """Unlinks an account. Returns the detached home for the caller to delete."""
        data = self._load()
        if account_id == HOST_ID:
            raise CodexAccountError("서버 기본 로그인은 연결 해제할 수 없습니다.", 409)
        self._require(data, account_id)
        if data["active_id"] == account_id:
            raise CodexAccountError("사용 중인 계정입니다. 다른 계정을 선택한 뒤 연결 해제해 주세요.", 409)
        home = self.home(account_id)
        if _live_runs(home):
            raise CodexAccountError("이 계정으로 실행 중인 작업이 있습니다. 작업이 끝난 뒤 다시 시도해 주세요.", 409)
        detached = None
        if os.path.lexists(home.parent) and not _is_dir(home.parent):
            raise CodexAccountError("Codex 계정 저장소 경로가 안전하지 않습니다.", 500)
        if os.path.lexists(home):
            removing = _private_dir(self.root / "pending") / f"remove-{account_id}"
            removing.mkdir(mode=0o700)
            detached = removing / "home"
            try:
                os.rename(home, detached)
            except OSError:
                removing.rmdir()
                raise
        try:
            self._save({**data, "accounts": [
                item for item in data["accounts"] if item["id"] != account_id
            ]})
        except BaseException:
            if detached is not None:
                os.rename(detached, home)
                detached.parent.rmdir()
            raise
        return detached.parent if detached is not None else None

    @staticmethod
    def _require(data: dict, account_id: str) -> None:
        if account_id != HOST_ID and all(item["id"] != account_id for item in data["accounts"]):
            raise CodexAccountError("Codex 계정을 찾을 수 없습니다.", 404)


def is_current(adapter) -> bool:
    """False for a Codex adapter whose account is no longer the selected one.

    Its limits and refusals say nothing about the account now in use."""
    account = getattr(adapter, "account", None)
    return not isinstance(account, CodexAccount) or account.is_current()


def account_storage() -> Path:
    return (default_state_dir() / DIRECTORY).absolute()
