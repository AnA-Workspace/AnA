"""The only tools a read-only worker has: reads of committed repository content.

Everything comes from git objects at a commit, never from the working tree. So
a symlink is an entry that is refused rather than a path that is followed,
ignored and uncommitted files do not exist here, and no command below runs a
hook, filter, diff driver, pager or signature program the repository configured.

The read-only runtime calls this allowlist directly without starting an MCP server.
"""
import asyncio
import os
import re
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import PurePosixPath

GIT_TIMEOUT_SECONDS = 30
MAX_GIT_BYTES = 20 * 1024 * 1024
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_RESULT_CHARS = 40_000
MAX_LINE_CHARS = 2_000
MAX_LINES = 1_000

# Committed by mistake more often than on purpose. Matched against every path
# component, ignoring case.
CREDENTIAL_PATTERNS = (
    ".git", ".env", ".env.*", "*.env", "*.env.*", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.kdbx", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".netrc", ".npmrc", ".pypirc",
    ".git-credentials", ".htpasswd", ".ssh", ".aws", ".gnupg", "credentials", "credentials.*",
    ".credentials*", "auth.json", "secrets.*", "service-account*.json", "*.tfstate", "*.tfstate.*",
)
_EXCLUDES = tuple(f":(exclude,icase,glob)**/{pattern}{tail}"
                  for pattern in CREDENTIAL_PATTERNS for tail in ("", "/**"))
_REVISION_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./+-]{0,199}(?:[~^][0-9]{0,6}){0,4}")


class ReaderError(ValueError):
    """A refused or impossible read, worded for the agent."""


async def _git(root: str, *args: str) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "git", "--no-pager", "-c", f"safe.directory={root}", "-c", "core.fsmonitor=false",
        "-c", "core.hooksPath=/dev/null", *args,
        cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={
            "PATH": os.defpath, "LC_ALL": "C.UTF-8", "HOME": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
            # The workspace directory itself must be the repository.
            "GIT_CEILING_DIRECTORIES": os.path.dirname(root),
        },
    )
    try:
        async with asyncio.timeout(GIT_TIMEOUT_SECONDS):
            await process.stdout.readexactly(MAX_GIT_BYTES + 1)
            raise ReaderError("The result is too large. Narrow the path or revision.")
    except asyncio.IncompleteReadError as exc:
        output = exc.partial
        code = await process.wait()
        if code:
            raise subprocess.CalledProcessError(code, "git")
        return output
    except TimeoutError:
        raise ReaderError("git was stopped after its time limit. Narrow the request.") from None
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            # Drain the pipe so a large, cancelled response cannot stall cleanup.
            await process.communicate()


async def resolve(root: str, revision: str) -> str:
    """The full commit id for `revision`."""
    if not isinstance(revision, str) or not _REVISION_RE.fullmatch(revision):
        raise ReaderError("Invalid revision. Use a commit id, branch or tag name.")
    try:
        return (await _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options",
                           f"{revision}^{{commit}}")).decode().strip()
    except (subprocess.CalledProcessError, OSError):
        raise ReaderError(f"No such commit in this repository: {revision}") from None


def _is_credential(path: str) -> bool:
    return any(fnmatch(part.lower(), pattern) for part in path.split("/") for pattern in CREDENTIAL_PATTERNS)


def _path(arguments: dict, *, required: bool = False) -> str:
    raw = arguments.get("path") or ""
    if not isinstance(raw, str) or len(raw) > 4096 or "\0" in raw or "\\" in raw:
        raise ReaderError("path must be text.")
    path = PurePosixPath(raw)
    if path.is_absolute() or ".." in path.parts or raw.startswith("~"):
        raise ReaderError("path must be relative to the repository root, without '..'.")
    clean = "" if str(path) == "." else str(path)
    if required and not clean:
        raise ReaderError("path is required.")
    if _is_credential(clean):
        raise ReaderError("This path looks like a credential file and cannot be read.")
    return clean


def _number(arguments: dict, name: str, default: int, maximum: int) -> int:
    value = arguments.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ReaderError(f"{name} must be a positive integer.")
    return min(value, maximum)


def _flag(arguments: dict, name: str) -> bool:
    value = arguments.get(name, False)
    if not isinstance(value, bool):
        raise ReaderError(f"{name} must be true or false.")
    return value


def _page(lines: list[str], arguments: dict, *, numbered: bool = False) -> str:
    offset = _number(arguments, "offset", 1, sys.maxsize)
    limit = _number(arguments, "limit", MAX_LINES, MAX_LINES)
    shown, size = [], 0
    for number, line in enumerate(lines[offset - 1:offset - 1 + limit], offset):
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + " [line truncated]"
        line = f"{number}: {line}" if numbered else line
        size += len(line) + 1
        if size > MAX_RESULT_CHARS:
            break
        shown.append(line)
    following = offset + len(shown)
    if following <= len(lines):
        shown.append(f"[{len(lines)} lines in total; continue with offset={following}]")
    return "\n".join(shown) or "(no results)"


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _pathspecs(path: str) -> list[str]:
    return ["--", f":(literal){path}" if path else ".", *_EXCLUDES]


class Reader:
    def __init__(self, root: str, commit: str, *, ancestry_only: bool = False):
        self.root = root
        self.commit = commit
        self.ancestry_only = ancestry_only

    @classmethod
    async def at_head(cls, root: str):
        if not root:
            raise ReaderError("A local Git workspace is required.")
        root = os.path.realpath(root)
        return cls(root, await resolve(root, "HEAD"))

    async def _revision(self, arguments: dict, name: str = "revision") -> str:
        value = arguments.get(name)
        if value in (None, "", "HEAD", self.commit):
            return self.commit
        if not self.ancestry_only:
            return await resolve(self.root, value)
        if not isinstance(value, str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value):
            raise ReaderError("Use the pinned commit or the full id of one of its ancestors.")
        try:
            await _git(self.root, "merge-base", "--is-ancestor", value, self.commit)
        except subprocess.CalledProcessError:
            raise ReaderError("This commit is outside the pinned workspace history.") from None
        return value

    async def list_files(self, arguments: dict) -> str:
        path = _path(arguments)
        pattern = arguments.get("glob") or ""
        if not isinstance(pattern, str):
            raise ReaderError("glob must be text.")
        output = await _git(self.root, "--literal-pathspecs", "ls-tree", "-r", "-z", "--name-only", await self._revision(arguments),
                      *(["--", path] if path else []))
        names = [name for name in _text(output).split("\0") if name]
        return _page([name for name in names if not _is_credential(name) and (not pattern or fnmatch(name, pattern))], arguments)

    async def read_file(self, arguments: dict) -> str:
        path = _path(arguments, required=True)
        output = await _git(self.root, "--literal-pathspecs", "ls-tree", "-z", await self._revision(arguments), "--", path)
        entry = _text(output).partition("\0")[0]
        info, _, name = entry.partition("\t")
        if name != path:
            raise ReaderError(f"No such file at this revision: {path}")
        mode, kind, blob = info.split()
        if mode == "120000":
            raise ReaderError("This path is a symlink, and symlinks are not followed.")
        if kind != "blob":
            raise ReaderError("This path is a directory or submodule. Use list_files.")
        if int(await _git(self.root, "cat-file", "-s", blob)) > MAX_FILE_BYTES:
            raise ReaderError("The file is too large to read. Use search.")
        content = await _git(self.root, "cat-file", "blob", blob)
        if b"\0" in content[:8000]:
            raise ReaderError("The file is binary.")
        return _page(_text(content).splitlines(), arguments, numbered=True)

    async def search(self, arguments: dict) -> str:
        pattern = arguments.get("pattern")
        if not isinstance(pattern, str) or not pattern or len(pattern) > 4096 or "\0" in pattern or "\n" in pattern:
            raise ReaderError("pattern must be one line of text.")
        path = _path(arguments)
        flags = ["-F" if _flag(arguments, "literal") else "-E"]
        if _flag(arguments, "ignore_case"):
            flags.append("-i")
        revision = await self._revision(arguments)
        try:
            output = await _git(self.root, "grep", "-n", "-z", "-I", "--full-name", "--no-color", "--no-textconv",
                          "--no-recurse-submodules", *flags, "-e", pattern, revision, *_pathspecs(path))
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 1:
                return "(no matches)"
            raise ReaderError("The search failed. Check the regular expression.") from None
        lines = [line.removeprefix(f"{revision}:").replace("\0", ":", 2) for line in _text(output).split("\n") if line]
        return _page(lines, arguments)

    async def history(self, arguments: dict) -> str:
        path = _path(arguments)
        output = await _git(self.root, "rev-list", "--no-commit-header", f"--max-count={_number(arguments, 'count', 20, 200)}",
                      "--format=commit %H%n%an, %aI%n%w(0,4,4)%B", await self._revision(arguments), *_pathspecs(path))
        return _page(_text(output).splitlines(), arguments)

    async def diff(self, arguments: dict) -> str:
        path = _path(arguments)
        head = await self._revision(arguments, "head")
        if arguments.get("base"):
            base = await self._revision(arguments, "base")
            try:
                base = (await _git(self.root, "merge-base", base, head)).decode().split()[0]
            except (subprocess.CalledProcessError, IndexError):
                raise ReaderError("These revisions share no history.") from None
        else:
            try:
                base = await resolve(self.root, f"{head}^")
            except ReaderError:
                raise ReaderError("This is the first commit or its parent is unavailable. Use list_files and read_file.") from None
        common = ("diff-tree", "-r", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short")
        style = ["--stat=200"] if _flag(arguments, "stat") else ["-p"]
        output = await _git(self.root, *common, *style, base, head, *_pathspecs(path))
        return _page([f"diff {base}..{head}", *_text(output).splitlines()], arguments)


_TEXT = {"type": "string"}
_POSITIVE = {"type": "integer", "minimum": 1}
_PATH = {"type": "string", "description": "Path relative to the repository root"}
_REVISION = {"type": "string", "description": "Commit id, branch or tag. Defaults to the project commit this task is pinned to"}
_PAGING = {"offset": {**_POSITIVE, "description": "First result line, from 1"},
           "limit": {**_POSITIVE, "maximum": MAX_LINES}}


def _tool(name: str, description: str, properties: dict, required=()) -> dict:
    return {"name": name, "description": description, "annotations": {"readOnlyHint": True},
            "inputSchema": {"type": "object", "properties": {**properties, **_PAGING}, "required": list(required)}}


TOOLS = [
    _tool("list_files", "List committed files, recursively.", {
        "path": _PATH, "revision": _REVISION,
        "glob": {"type": "string", "description": "Match the whole path, e.g. *.py or apps/*/test_*"}}),
    _tool("read_file", "Read a committed text file with line numbers.", {"path": _PATH, "revision": _REVISION}, ("path",)),
    _tool("search", "Search committed text with a POSIX extended regular expression. Results are path:line:text. "
          "Credential-like files are skipped.", {
              "pattern": _TEXT, "path": _PATH, "revision": _REVISION,
              "literal": {"type": "boolean"}, "ignore_case": {"type": "boolean"}}, ("pattern",)),
    _tool("history", "Show commits with their messages, newest first.", {
        "revision": _REVISION, "path": _PATH, "count": {**_POSITIVE, "maximum": 200}}),
    _tool("diff", "Show what `head` changed since it diverged from `base`. Without `base`, show the commit `head` alone.", {
        "head": _REVISION, "base": _REVISION, "path": _PATH,
        "stat": {"type": "boolean", "description": "Only the changed files and line counts"}}),
]
TOOL_NAMES = tuple(tool["name"] for tool in TOOLS)


async def call(reader: Reader, name: str, arguments: dict) -> str:
    if name not in TOOL_NAMES or not isinstance(arguments, dict):
        return "Refused: unknown tool or invalid arguments."
    try:
        return await getattr(reader, name)(arguments)
    except ReaderError as exc:
        return f"Refused: {exc}"
    except (subprocess.CalledProcessError, OSError):
        return "git could not read this from the repository."
