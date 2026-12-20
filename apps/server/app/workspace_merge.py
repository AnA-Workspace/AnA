"""Local workspace integration shared by browser routes and the lead's branch tool."""
import json
import logging
from dataclasses import replace
from pathlib import Path

from psycopg import Error as DatabaseError
from psycopg.types.json import Jsonb

from packages.orchestrator.branch_store import DELEGATION_MARKER, NoSuchBranch, merge_branch
from packages.orchestrator.branches import BranchError, MergeOutcome
from packages.orchestrator.workspaces import get_workspace


async def _record_integration(conn, records, patch):
    for thread_id, task_id, task, _ in records:
        if task.get("retired") or task["status"] not in ("done", "integrated"):
            continue
        await conn.execute(
            "UPDATE project_orchestration SET state = jsonb_set(state, ARRAY['tasks', %s], "
            "((state->'tasks'->%s::text) - 'integration_error') || %s), updated_at = now() "
            "WHERE thread_id = %s AND state->'tasks'->%s::text->>'status' IN ('done', 'integrated') "
            "AND state->'tasks'->%s::text->>'retired' IS DISTINCT FROM 'true'",
            (task_id, task_id, Jsonb(patch), thread_id, task_id, task_id),
        )


async def merge_workspace(app, branch_id: str, *, commit_project: bool = False,
                          retire: bool | None = None, lead=None, project_id: str | None = None) -> MergeOutcome:
    pool = app.state.pool
    branch = await get_workspace(pool, branch_id)
    if branch is None or (project_id is not None and branch.parent_id != project_id):
        raise NoSuchBranch("그런 브랜치가 없다.")
    if branch.parent_id is None:
        raise BranchError("브랜치가 아니라 프로젝트다. 머지할 브랜치를 골라라.")

    runners = app.state.runners
    processes = getattr(app.state, "workspace_processes", None)
    marker = Path(branch.path) / DELEGATION_MARKER
    records = []
    planned = None

    def is_active() -> bool:
        nonlocal planned
        if any(task["status"] not in ("done", "integrated") for _, _, task, _ in records):
            return True
        runner = runners.get(branch.id)
        if runner and (runner.busy or runner.gate_session.active_delegations):
            return True
        if processes and any(owner == branch.id and not entry.finalized.is_set()
                             for (owner, _), entry in processes.items.items()):
            return True
        try:
            saved = json.loads(marker.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return planned is not None
        except (ValueError, OSError):
            return True
        if not isinstance(saved, dict) or "result" not in saved:
            return True
        if saved.get("planned"):
            evidence = saved["result"] if isinstance(saved["result"], dict) else {}
            if planned is not None and evidence != planned:
                return True
            planned = evidence
        return planned is not None and not saved.get("planned")

    if is_active():
        return MergeOutcome(status="active", detail="브랜치 작업이 아직 진행 중입니다.")

    # A task belongs to the conversation that assigned it. Inspect that state
    # without booting a runner or replaying orchestration recovery events.
    owners = {branch.parent_id: {}}
    if pool is not None:
        async with pool.connection() as conn:
            rows = await (await conn.execute(
                "SELECT w.id, p.state FROM workspaces w LEFT JOIN project_orchestration p "
                "ON p.thread_id = w.id WHERE w.id = %s OR w.conversation_of = %s",
                (branch.parent_id, branch.parent_id),
            )).fetchall()
        owners.update((thread_id, state or {}) for thread_id, state in rows)
    has_history = has_current = False
    for thread_id, state in owners.items():
        runner = runners.get(thread_id)
        coordinator = (lead.project if lead and lead.thread_id == thread_id else None) or (
            runner.gate_session.project if runner else None
        )
        if coordinator is not None and (pool is None or getattr(coordinator, "loaded", True)):
            state = coordinator.state
        matching = {task_id: task for task_id, task in state.get("tasks", {}).items()
                    if task.get("workspace_id") == branch.id}
        current = {task_id: task for task_id, task in matching.items() if task["status"] != "superseded"}
        has_history = has_history or bool(matching)
        has_current = has_current or bool(current)
        records.extend((thread_id, task_id, task, state["goals"].get(task["goal_id"], {}))
                       for task_id, task in current.items() if not task.get("retired"))

    if (has_history and not has_current) or is_active():
        return MergeOutcome(status="active", detail="최신 요구사항의 작업 완료를 기다려야 합니다.")
    candidates = [task for _, _, task, _ in records if task["status"] == "done"]
    if planned is not None and not records:
        if not planned.get("commit"):
            return MergeOutcome(status="failed", detail="병합할 작업 커밋이 준비되지 않았습니다.")
        candidates.append(planned)
    commits = set()
    for task in candidates:
        prepared = task.get("preparation")
        if prepared and (prepared.get("status") not in ("ready", "empty") or not task.get("commit")):
            return MergeOutcome(status="failed", detail="병합할 작업 커밋이 준비되지 않았습니다.")
        if task.get("commit"):
            commits.add(task["commit"])
    if len(commits) > 1:
        return MergeOutcome(status="failed", detail="기록된 작업 커밋이 일치하지 않습니다.")
    require_clean = bool(lead and retire is True)
    if retire is None:
        retire = (branch.base_branch == "main" and branch.checkout_ownership == "branch") or bool(lead and records)
    require_clean = require_clean or bool(records and (retire or not lead))
    cleanup_only = bool(records) and all(task["status"] == "integrated" for _, _, task, _ in records)
    commands = tuple(dict.fromkeys(command for task, goal in (
        [(task, goal) for _, _, task, goal in records] or [(planned or {}, {})]
    ) for command in (task.get("verify"), goal.get("verify")) if command))

    async def record_retirement(conn):
        await _record_integration(conn, records, {"status": "integrated", "retired": True})
        for thread_id, task_id, _, _ in records:
            await conn.execute(
                "UPDATE workspace_task_state SET state = jsonb_set(state, '{merge}', "
                "coalesce(state->'merge', '{}'::jsonb) || %s), updated_at = now() "
                "WHERE thread_id = %s AND task_id = %s AND state->>'workspace_id' = %s",
                (Jsonb({"status": "merged", "retired": True}), thread_id, f"native:routed:{task_id}", branch_id),
            )

    outcome = await merge_branch(
        pool, branch.id, commit_project=commit_project and not (records or planned is not None), verify_commands=commands,
        retire=retire, require_clean=require_clean,
        cleanup_only=cleanup_only, is_active=is_active,
        expected_commit=next(iter(commits), ""),
        record_retirement=record_retirement if records else None,
    )
    if outcome.status == "active":
        return outcome

    success = outcome.status in ("merged", "empty")
    patch = {"status": "integrated"} if success else {"integration_error": outcome.detail}
    if outcome.retired:
        patch["retired"] = True
    elif records and pool is not None:
        try:
            async with pool.connection() as conn:
                await _record_integration(conn, records, patch)
        except DatabaseError:
            logging.getLogger(__name__).exception("Could not record integration for %s", branch_id)
            detail = "작업 상태를 데이터베이스에 기록하지 못했습니다."
            outcome = replace(outcome, retirement_error=" ".join(filter(None, (outcome.retirement_error, detail))))
    for _, _, task, _ in records:
        if task.get("retired") or task["status"] not in ("done", "integrated"):
            continue
        if success:
            task.pop("integration_error", None)
        task.update(patch)
        if pool is None:
            await lead.project.save()
    if outcome.retired and runners.get(branch.id) is not None:
        await runners.drop(branch.id)
    return outcome
