"""MCP tool that lets a lead run one task through ANA's shared routing table."""
import json
import os
import sys
import urllib.request

from packages.orchestrator.branch_names import conventional_problem
from packages.orchestrator.profiles import PROFILES, parse_profile, validate_read_only

TOOL_NAME = "run_task"
TOOL = {
    "name": TOOL_NAME,
    "description": (
        "Run one delegated task using the shared routing table. The default "
        "starts one configured step below the lead's actual tier, staying at the lowest tier if already there. "
        "Start with a short Korean title "
        "and a self-contained English prompt. The call returns a task_id "
        "immediately. Continue serving the user; ANA will send the completion "
        "report as a new turn. Use task_id only to inspect the same task."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short task title in Korean"},
            "prompt": {"type": "string", "description": "Self-contained worker instruction"},
            "name": {"type": "string", "description": "Optional human-readable name for the persistent task branch; defaults to title"},
            "branch": {"type": "string", "description": "Required for a new task unless read_only is true. Omit when resuming with workspace_id or polling with task_id. The exact Git branch name you choose from the request, in type/kebab-case with meaningful English words, e.g. feat/config-ui-improve or fix/docs-bugs (types: feat, fix, docs, refactor, test, chore, hotfix, release; lowercase a-z0-9 and hyphens, one slash, at most 60 chars). An invalid name is rejected before any work starts, and an existing name is rejected"},
            "verify": {"type": "string", "description": "Executable acceptance check, run by ANA before completion"},
            "read_only": {"type": "boolean", "description": "Start a branchless explorer, researcher or reviewer with committed Git reads only. Omit branch, workspace_id and verify. Requires a Codex route with an OpenAI API model and a server read-only API key. Success is recorded as integrated automatically. Poll with task_id alone."},
            "profile": {
                "type": "string", "enum": list(PROFILES),
                "description": "Specialist role for the worker, chosen by the task's main work: "
                + "; ".join(f"{name} = {profile.use_for}" for name, profile in PROFILES.items())
                + ". Adds role instructions and a default tier; grants no permission. Omit when none fits. "
                "Resuming with workspace_id keeps the previous profile when omitted.",
            },
            "tier": {
                "type": "string", "maxLength": 64,
                "description": "Use an exact configured name from the lead instructions. Honor the user's choice; otherwise choose by task complexity or omit for the default. With a profile, omit it to use the profile's tier; an explicit tier wins.",
            },
            "task_id": {"type": "string", "description": "ID returned while running; resumes waiting for that same task"},
            "allow_subdelegation": {"type": "boolean", "description": (
                "Give this task's worker one level of branchless read-only research "
                "children: it may call the subdelegate tool while its own run is open, "
                "bounded and at or below its own tier, with no branch, shell or extra "
                "permission. Requires a server-local Git branch task, the gate and MCP "
                "enabled, and the read-only API key. Off unless set to true."
            )},
        },
        "required": [],
    },
}


def _tool(name, description, properties, required=()):
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties, "required": list(required),
    }}


TEXT = {"type": "string"}
PROJECT_TOOLS = [
    _tool("project_state", "Read durable goals, tasks, questions and shared decisions. Pass task_id for a full task record beyond the bounded shared snapshot, or goal_id for a goal's acceptance items, evidence and unmet reasons.", {"task_id": TEXT, "goal_id": TEXT}),
    _tool("update_goal", (
        "Set acceptance criteria, verification command and active/blocked/done status for an existing goal. "
        "For multi-step work, also record named acceptance items; ANA refuses done while any is unmet and "
        "project_state lists the unmet reasons. Skip acceptance for simple answers. Changing criteria or "
        "acceptance, or amending the request, starts a new goal revision: review and resend the full acceptance "
        "list, and record manual evidence again. Avoid rewriting criteria in the same call as status=done. "
        "On refusal, resolve the listed reasons instead of repeating the call or dropping items."
    ), {
        "goal_id": TEXT, "criteria": TEXT,
        "verify": {"type": "string", "description": "Executable check of the integrated project; ANA runs it on every status=done"},
        "acceptance": {
            "type": "array", "maxItems": 20,
            "description": "Complete replacement list of conditions required for done. Omit to keep the current list",
            "items": {"type": "object", "required": ["id", "description", "kind"], "properties": {
                "id": {"type": "string", "description": "Stable short name: letters, digits, _ or -"},
                "description": {"type": "string", "maxLength": 300},
                "kind": {"type": "string", "enum": ["tasks", "verify", "manual"], "description": (
                    "tasks: required tasks are integrated and their checks passed. "
                    "verify: the goal's verify command passes. "
                    "manual: needs evidence of something ANA cannot check, such as an operator action")},
                "task_ids": {"type": "array", "items": TEXT, "description": (
                    "tasks only. Required tasks of this goal; omit to require every task, including cancelled ones. "
                    "A task resumed on the same branch replaces its predecessor automatically")},
            }},
        },
        "evidence": {
            "type": "array",
            "description": "Evidence for manual items. Record only what you or the operator actually observed, with its source; never assume an operator action happened",
            "items": {"type": "object", "required": ["id", "evidence"], "properties": {
                "id": TEXT, "evidence": {"type": "string", "maxLength": 2000}}},
        },
        "amends_request": {"type": "boolean", "description": "Link the current new user request to this existing goal as an amendment"},
        "status": {"type": "string", "enum": ["active", "blocked", "done"]},
    }),
    _tool("answer_question", "Answer every question in a worker_question event. Ask the user yourself only when needed, then relay their answers here.", {
        "question_id": TEXT, "answers": {"type": "array", "items": {"oneOf": [TEXT, {"type": "array", "items": TEXT}]}},
    }, ("question_id", "answers")),
    _tool("control_task", "Update an active worker's complete requirements, cancel work, or change queued priority. Updates preserve the branch and restart the worker on the new revision.", {
        "task_id": TEXT, "operation": {"type": "string", "enum": ["update", "cancel", "priority"]},
        "instruction": TEXT, "verify": TEXT, "priority": {"type": "integer"},
    }, ("task_id", "operation")),
]
PROJECT_ACTIONS = {"project_state": "state", "update_goal": "goal", "answer_question": "answer", "control_task": "control"}
TOOL["inputSchema"]["properties"].update({
    "goal_id": {"type": "string", "description": "Existing goal from project_state; defaults to the current goal"},
    "workspace_id": {"type": "string", "description": "Resume an existing inactive worker branch for corrections, conflicts or restart recovery. Preserve existing work."},
    "needs": {"type": "array", "items": TEXT, "description": "Task IDs whose verified work is required first"},
    "priority": {"type": "integer", "description": "Lower numbers start first among queued tasks"},
})


def _project_call(name, arguments):
    request = urllib.request.Request(
        (os.environ.get("ANA_GATE_URL") or "http://127.0.0.1:8000").rstrip("/") + "/gate/project",
        data=json.dumps({**arguments, "action": PROJECT_ACTIONS[name]}).encode(),
        headers={"content-type": "application/json", "x-ana-gate-token": os.environ.get("ANA_GATE_TOKEN", "")},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            result = json.load(response)
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": result.get("status") == "error"}
    except Exception as exc:
        return {"content": [{"type": "text", "text": f"project request failed: {exc}"}], "isError": True}


# The lead's wait on a worker is no longer a deadline. ANA decides when a
# worker is finished or gone — it watches the worker's activity and answers as
# soon as either happens (packages/orchestrator/activity.py) — so this only has
# to outlast a long, healthy task. The old value here was 1800: a worker three
# commands from committing was reported to the lead as a timeout at the
# half-hour mark, and the lead then redid its work by hand.
_DEFAULT_TIMEOUT_SECONDS = 86400.0


def _timeout() -> float:
    try:
        return max(1.0, float(os.environ.get("ANA_DELEGATE_HTTP_TIMEOUT",
                                             _DEFAULT_TIMEOUT_SECONDS)))
    except ValueError:
        return _DEFAULT_TIMEOUT_SECONDS


def _call(arguments: dict) -> dict:
    title = str(arguments.get("title") or "").strip()
    prompt = str(arguments.get("prompt") or "").strip()
    task_id = str(arguments.get("task_id") or "").strip()
    name = str(arguments.get("name") or "").strip()
    branch = str(arguments.get("branch") or "").strip()
    tier = str(arguments.get("tier") or "").strip()
    read_only = arguments.get("read_only", False)
    workspace_id = str(arguments.get("workspace_id") or "").strip()
    verify = str(arguments.get("verify") or "").strip()
    allow_subdelegation = arguments.get("allow_subdelegation", False)
    if type(allow_subdelegation) is not bool:
        return {"content": [{"type": "text", "text": "nothing was started. allow_subdelegation must be boolean."}], "isError": True}
    try:
        profile = parse_profile(arguments.get("profile"))
        validate_read_only(read_only, profile, branch=branch, workspace_id=workspace_id,
                           verify=verify, task_id=task_id)
    except ValueError as exc:
        return {"content": [{"type": "text", "text": f"nothing was started. {exc}"}], "isError": True}
    if allow_subdelegation and (read_only or task_id):
        return {"content": [{"type": "text", "text": (
            "nothing was started. allow_subdelegation applies to a new branch task: "
            "drop it from a read_only request or a task_id poll."
        )}], "isError": True}
    if not task_id and (not title or not prompt):
        return {"content": [{"type": "text", "text": "title and prompt, or task_id, are required"}], "isError": True}
    if not read_only and not task_id and not workspace_id:
        problem = conventional_problem(branch)
        if problem:
            return {"content": [{"type": "text", "text": (
                "branch is required for a new task and was not accepted; nothing was started. "
                f"Call run_task again with a correct branch. {problem}")}], "isError": True}
    request = urllib.request.Request(
        (os.environ.get("ANA_GATE_URL") or "http://127.0.0.1:8000").rstrip("/")
        + "/gate/delegate",
        data=json.dumps({"title": title, "prompt": prompt, "task_id": task_id,
                         "name": name, "branch": branch,
                         **({"verify": str(arguments["verify"])} if arguments.get("verify") else {}),
                         **({"tier": tier} if tier else {}),
                         **({"profile": profile} if profile else {}),
                         **({"read_only": True} if read_only else {}),
                         **({"allow_subdelegation": True} if allow_subdelegation else {}),
                         **{key: arguments[key] for key in ("goal_id", "needs", "priority", "workspace_id") if key in arguments}}).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "x-ana-gate-token": os.environ.get("ANA_GATE_TOKEN", ""),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            result = json.load(response)
    except Exception as exc:  # The lead needs a tool result it can explain.
        return {"content": [{"type": "text", "text": f"worker request failed: {exc}"}], "isError": True}
    # An error carries the worker's partial output when it left any: a worker
    # ANA gave up on has usually done real work, and "failed" on its own is what
    # sent the lead off to repeat it.
    if result.get("status") == "running":
        message = (
            f"하위 작업이 진행 중입니다. task_id={result['task_id']}. "
            "완료 보고가 새 대화 턴으로 전달됩니다. 그동안 다른 사용자 지시를 처리할 수 있습니다."
        )
    elif result.get("status") == "done":
        message = result.get("output") or "Worker returned no output"
    else:
        message = "\n\n".join(
            part for part in (result.get("error"), result.get("output")) if part
        ) or "Worker returned no output"
    return {"content": [{"type": "text", "text": message}],
            "isError": result.get("status") not in ("running", "done")}


def handle(message: dict) -> dict | None:
    method = message.get("method")
    message_id = message.get("id")
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": message_id, "result": {
            "protocolVersion": (message.get("params") or {}).get("protocolVersion") or "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ana-delegate", "version": "1.0.0"},
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": message_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": message_id, "result": {"tools": [TOOL, *PROJECT_TOOLS]}}
    if method == "tools/call":
        params = message.get("params") or {}
        if params.get("name") in PROJECT_ACTIONS:
            return {"jsonrpc": "2.0", "id": message_id,
                    "result": _project_call(params["name"], params.get("arguments") or {})}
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
