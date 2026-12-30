"""ANA's own MCP server: one worker asking for a branchless research child.

The counterpart of `delegate`: that one is the lead starting a task, this one
is a worker that is already running asking for a short, read-only
investigation of the same repository while its own turn is still open — one
extra level, no branch, no shell, no new permissions.

Nothing here decides anything. The gate token names the worker, the server
side (apps/server/app/subdelegation.py and /gate/subdelegate) holds the grant
the lead created, and every identity it binds — workspace, goal, parent task,
revision — is read from project state rather than from this request, so the
call cannot claim to be somebody else's child.

Only exists for a worker the lead opted in with
`run_task(allow_subdelegation=true)`: packages/mcp/wiring.py leaves the server
out of every other agent's config, and the gate denies the call on top of
that. Written by hand for the same reason ask_user and delegate are: three
methods over newline-delimited JSON-RPC, no SDK needed.
"""
import json
import os
import sys
import urllib.request

from packages.orchestrator.profiles import READ_ONLY_PROFILES, parse_profile, validate_read_only

SERVER_NAME = "subdelegate"
TOOL_NAME = "subdelegate"
SERVER_INFO = "ana-subdelegate"

# Creation and polling both answer immediately — the child runs detached, in
# the server process — so this only has to outlast a slow HTTP round trip.
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _timeout() -> float:
    try:
        return max(1.0, float(os.environ.get("ANA_SUBDELEGATE_HTTP_TIMEOUT",
                                             _DEFAULT_TIMEOUT_SECONDS)))
    except ValueError:
        return _DEFAULT_TIMEOUT_SECONDS


TOOL = {
    "name": TOOL_NAME,
    "description": (
        "Ask for one branchless read-only investigation of this repository "
        "while your own task keeps running, then poll it. Available only when "
        "the lead started your task with allow_subdelegation; otherwise the "
        "gate denies the call. Call once with title, prompt and profile to "
        "start: it returns immediately with a task_id. Call again with only "
        "task_id to poll the same child; a repeated identical request returns "
        "the same task_id instead of starting a second child. Children are "
        "bounded (a small fixed total per task, one at a time), stay at or "
        "below your own routing tier, read only pinned Git history, and end "
        "when your own worker run ends — poll to completion before you finish. "
        "Results come back as the tool's text; they are also recorded as "
        "project tasks under your task."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "Poll a child you already started. Overrides the other fields.",
            },
            "title": {
                "type": "string",
                "maxLength": 120,
                "description": "Short Korean title for this investigation",
            },
            "prompt": {
                "type": "string",
                "description": (
                    "Self-contained English instruction: what to trace or "
                    "review, and which commits or refs to cite as evidence"
                ),
            },
            "profile": {
                "type": "string",
                "enum": list(READ_ONLY_PROFILES),
                "description": "Required specialist role for the read-only child",
            },
            "tier": {
                "type": "string",
                "maxLength": 64,
                "description": (
                    "Optional configured tier name at or below your own tier. "
                    "Omit to use the profile's default tier."
                ),
            },
        },
        "required": [],
    },
}


def _result(text: str, is_error: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _call(arguments: dict) -> dict:
    task_id = str(arguments.get("task_id") or "").strip()
    title = str(arguments.get("title") or "").strip()
    prompt = str(arguments.get("prompt") or "").strip()
    tier = str(arguments.get("tier") or "").strip()
    profile = str(arguments.get("profile") or "").strip()
    if not task_id:
        # Validated here so a bad request never reaches the server: the same
        # "nothing started" contract the lead's run_task has.
        try:
            profile = parse_profile(profile)
            validate_read_only(True, profile)
        except ValueError as exc:
            return _result(f"nothing was started. {exc}", True)
        if not title or not prompt:
            return _result("nothing was started. title and prompt are required, or task_id to poll", True)
    request = urllib.request.Request(
        (os.environ.get("ANA_GATE_URL") or "http://127.0.0.1:8000").rstrip("/") + "/gate/subdelegate",
        data=json.dumps({
            "task_id": task_id, "title": title, "prompt": prompt,
            **({"profile": profile} if profile else {}),
            **({"tier": tier} if tier else {}),
        }).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "x-ana-gate-token": os.environ.get("ANA_GATE_TOKEN", ""),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            result = json.load(response)
    except Exception as exc:  # The worker needs a tool result it can explain.
        return _result(f"subdelegation request failed: {exc}", True)

    status = result.get("status")
    if status == "running":
        text = (
            f"Investigation started. task_id={result['task_id']}. "
            "Call subdelegate again with task_id to poll it; it ends with your "
            "own run, so poll to completion before you finish."
        )
    elif status in ("done", "integrated"):
        text = result.get("output") or "The investigation returned no output."
    elif status == "cancelled":
        text = "The investigation was cancelled with its parent task."
    else:
        text = "\n\n".join(part for part in (result.get("error"), result.get("output")) if part) \
            or "The investigation could not be run."
    return _result(text, status not in ("running", "done", "integrated"))


def handle(message: dict) -> dict | None:
    method = message.get("method")
    message_id = message.get("id")
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": message_id, "result": {
            "protocolVersion": (message.get("params") or {}).get("protocolVersion") or "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_INFO, "version": "1.0.0"},
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": message_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": message_id, "result": {"tools": [TOOL]}}
    if method == "tools/call":
        params = message.get("params") or {}
        if params.get("name") != TOOL_NAME:
            return {"jsonrpc": "2.0", "id": message_id,
                    "error": {"code": -32602, "message": "unknown tool"}}
        return {"jsonrpc": "2.0", "id": message_id,
                "result": _call(params.get("arguments") or {})}
    return {"jsonrpc": "2.0", "id": message_id,
            "error": {"code": -32601, "message": "unknown method"}}


def main() -> None:
    for line in sys.stdin:
        try:
            result = handle(json.loads(line))
            if result is not None:
                print(json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as exc:  # Keep the stdio server alive after bad input.
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32603, "message": str(exc)}}), flush=True)


if __name__ == "__main__":
    main()
