"""Run lead-requested tasks through the shared routing table."""
import asyncio
import contextlib
import json
import os
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional

from pydantic import SecretStr

from apps.server.app.graph import _run_worker, attribute
from apps.server.app import read_only as read_only_runtime
from packages.governance.codex_accounts import is_current as is_current_account
from packages.governance.secrets import mask as mask_secrets
from packages.governance.atomic import write_text
from packages.governance.subagent_scope import Scope
from packages.observability.metrics import record_failover
from packages.orchestrator.activity import (
    ActivityTracker,
    IdleTimeout,
    WallTimeout,
    idle_timeout_seconds,
    supervise,
    wall_timeout_seconds,
)
from packages.orchestrator import branches, verification
from packages.orchestrator.planner import max_concurrency
from packages.orchestrator import context as shared_context
from packages.orchestrator import timeline as timeline_blocks
from packages.orchestrator import worktrees
from packages.orchestrator.breaker import (
    is_auth_failure,
    is_usage_limit,
)
from packages.orchestrator.cooldown import label_for, shared as shared_cooldowns, usable
from packages.orchestrator.profiles import parse_profile, profile_prompt, validate_read_only
from packages.orchestrator.routing import load_routing_table


# Return immediately by default. A configured positive wait remains useful for
# clients that explicitly want to wait on an existing task id.
_DEFAULT_WAIT_SECONDS = 0.0


def default_wait_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get("ANA_DELEGATE_WAIT_SECONDS",
                                             _DEFAULT_WAIT_SECONDS)))
    except ValueError:
        return _DEFAULT_WAIT_SECONDS


class DelegationManager:
    """One detached worker per request, with a stable id for inspection."""

    def __init__(self, active: set[asyncio.Task], wait_seconds: float | None = None):
        self.active = active
        self.wait_seconds = default_wait_seconds() if wait_seconds is None else wait_seconds
        self.capacity = max_concurrency()
        self.condition = asyncio.Condition()
        self.waiting: dict[str, int] = {}
        self.priorities: dict[str, int] = {}
        self.running = 0
        self.by_id: dict[str, asyncio.Task] = {}
        self.by_request: dict[tuple[int, str, str, str, str, str, str], str] = {}
        self.on_complete: Optional[Callable[[str, dict], Awaitable[None]]] = None
        self.on_progress: Optional[Callable[[str, str], Awaitable[None]]] = None

    async def request(
        self, generation: int, title: str, prompt: str,
        spawn: Callable[[], Awaitable[dict]], task_id: str = "",
        name: str = "", branch_name: str = "", tier: str = "", verify: str = "",
        *, new_task_id: str = "", needs: tuple[str, ...] = (), priority: int = 0,
    ) -> dict:
        if task_id:
            task = self.by_id.get(task_id)
            if task is None:
                return {"status": "error", "error": "알 수 없는 하위 작업 ID입니다."}
        else:
            key = (generation, title, prompt, name, branch_name, tier, verify)
            task_id = self.by_request.get(key) or new_task_id or uuid.uuid4().hex
            task = self.by_id.get(task_id)
            if task is None:
                self.priorities[task_id] = priority
                async def run_limited():
                    acquired = False
                    try:
                        for need in needs:
                            dependency = self.by_id.get(need)
                            if dependency is None:
                                raise ValueError(f"알 수 없는 선행 작업: {need}")
                            if not dependency.done() and self.on_progress is not None:
                                await self.on_progress(task_id, "dependency_wait")
                            result = await asyncio.shield(dependency)
                            if result.get("status") != "done":
                                raise ValueError(f"선행 작업 실패: {need}")
                        if self.on_progress is not None:
                            await self.on_progress(task_id, "queued")
                        async with self.condition:
                            self.waiting[task_id] = self.priorities[task_id]
                            await self.condition.wait_for(lambda: (
                                self.running < self.capacity and
                                task_id == min(self.waiting, key=self.waiting.get)
                            ))
                            self.waiting.pop(task_id)
                            self.running += 1
                            acquired = True
                        return await spawn()
                    finally:
                        async with self.condition:
                            self.waiting.pop(task_id, None)
                            if acquired:
                                self.running -= 1
                            self.condition.notify_all()
                task = asyncio.create_task(run_limited(), name=f"delegate:{task_id}")
                self.by_request[key] = task_id
                self.by_id[task_id] = task
                self.active.add(task)
                task.add_done_callback(self.active.discard)
                if self.on_complete is not None:
                    async def report_finished() -> None:
                        try:
                            result = await task
                        except asyncio.CancelledError:
                            result = {"status": "error", "error": "하위 작업이 중지됐습니다."}
                        except Exception as exc:
                            result = {"status": "error", "error": str(exc)}
                        await self.on_complete(task_id, result)
                    notification = asyncio.create_task(report_finished())
                    self.active.add(notification)
                    notification.add_done_callback(self.active.discard)
        if self.wait_seconds <= 0 and not task.done():
            return {"status": "running", "task_id": task_id}
        try:
            result = await asyncio.wait_for(asyncio.shield(task), self.wait_seconds)
        except asyncio.TimeoutError:
            return {"status": "running", "task_id": task_id}
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            return {"status": "error", "task_id": task_id, "error": "하위 작업이 중지됐습니다."}
        except Exception as exc:
            return {"status": "error", "task_id": task_id, "error": str(exc)}
        return {**result, "task_id": task_id}


    async def prioritize(self, task_id: str, priority: int) -> None:
        async with self.condition:
            self.priorities[task_id] = priority
            if task_id in self.waiting:
                self.waiting[task_id] = priority
            self.condition.notify_all()


def read_only_route(parent_tier, tier, profile, usage_tracker, credential: SecretStr | None):
    _, candidates = load_routing_table().delegation_routes(
        parent_tier=parent_tier, override=tier, profile=profile, usage=usage_tracker.snapshot(),
    )
    routes = usable(candidates)
    if not routes:
        raise ValueError("읽기 전용 작업에 사용할 수 있는 라우팅이 없습니다.")
    route = routes[0]
    return route, read_only_runtime.api_key_for(route, credential)


async def run_routed_task(
    title: str,
    prompt: str,
    *,
    worker_factory: Callable,
    workspace_dir: str,
    usage_tracker,
    native_agents: dict,
    send: Callable[[dict], Awaitable[None]],
    secrets: list | None = None,
    activity: Optional[ActivityTracker] = None,
    thread_id: str = "",
    origin_client_id: str = "",
    create_task_branch: Optional[Callable[[str], Awaitable[object]]] = None,
    save_branch_turn: Optional[Callable[[object, str, str, dict], Awaitable[None]]] = None,
    prepare_task_branch: Optional[Callable[[object, str, dict], Awaitable[dict]]] = None,
    branch_send: Optional[Callable[[str, dict], Awaitable[None]]] = None,
    name: str = "",
    branch_name: str = "",
    parent_tier: str = "",
    tier: str = "",
    parent_agent: str = "",
    parent_model: Optional[str] = None,
    parent_effort: Optional[str] = None,
    verify: str = "",
    task_id: str = "",
    control=None,
    project_context: str = "",
    upstream: tuple[dict, ...] = (),
    checkout_started: Optional[Callable[[dict], Awaitable[None]]] = None,
    prior_base_commit: str = "",
    is_resume: bool = False,
    profile: str = "",
    read_only: bool = False,
    read_only_credential: SecretStr | None = None,
    on_progress: Optional[Callable[..., Awaitable[None]]] = None,
    bind_worker_gate: Optional[Callable] = None,
) -> dict:
    async def progress(phase, **details):
        if on_progress is not None:
            await on_progress(phase, **details)

    await progress("preparing")
    try:
        profile = parse_profile(profile)
        validate_read_only(read_only, profile, branch=branch_name,
                           verify=verify() if read_only and callable(verify) else verify)
        if read_only:
            if is_resume or create_task_branch is not None:
                raise ValueError("읽기 전용 작업에 브랜치 생성이나 재개를 사용할 수 없습니다.")
            route, key = read_only_route(parent_tier, tier, profile, usage_tracker, read_only_credential)
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}
    if read_only:
        return await read_only_runtime.run(
            title, prompt, route=route, key=key, workspace_dir=workspace_dir, profile=profile,
            task_id=task_id or uuid.uuid4().hex, control=control, usage_tracker=usage_tracker,
            workspace_id=thread_id, native_agents=native_agents, send=send, secrets=secrets,
            origin_client_id=origin_client_id,
            upstream=upstream, activity=activity,
            on_progress=on_progress,
        )
    agent_id = f"routed:{task_id or uuid.uuid4().hex[:12]}"
    original_prompt = prompt
    context_snapshot = project_context() if callable(project_context) else project_context
    if context_snapshot:
        prompt = f"{context_snapshot}\n\n[YOUR TASK]\n{prompt}"
    # Also prepended to revised requirements, which replace the whole prompt.
    role_prefix = f"{profile_prompt(profile)}\n\n" if profile else ""
    if role_prefix:
        prompt = role_prefix + (prompt if context_snapshot else f"[YOUR TASK]\n{prompt}")

    def current_verifier():
        return verify() if callable(verify) else verify

    def preparation_failure(exc, stage):
        detail = mask_secrets(str(exc), secrets or [])
        failure = {"status": "error", "error": f"작업 브랜치 준비 실패: {detail}",
                   "preparation": {"status": "failed", "stage": stage, "detail": detail}}
        task.update(failure)
        return failure

    async def run_checked(routes, task, instruction, cwd, **kwargs):
        attempt = 0
        applied_revision = 0
        resume = None
        while True:
            revision = control.revision if control is not None else 1
            if control is not None:
                control.changed.clear()
                if control.instruction and applied_revision != revision:
                    instruction = (
                        f"{role_prefix}[REVISED REQUIREMENTS v{revision}]\n{control.instruction}\n"
                        "Inspect the existing branch and preserve completed work. "
                        "Continue only the remaining work for these requirements.\n"
                        + (project_context() if callable(project_context) else project_context)
                    )
            applied_revision = revision
            task["revision"] = revision
            await progress("running", revision=revision, attempt=attempt + 1)
            worker = asyncio.create_task(_run_ladder(routes, task, instruction, cwd, resume=resume, **kwargs))
            changed = asyncio.create_task(control.changed.wait()) if control is not None else None
            try:
                if changed is not None:
                    await asyncio.wait((worker, changed), return_when=asyncio.FIRST_COMPLETED)
                    if control.revision != revision:
                        worker.cancel()
                        await asyncio.gather(worker, return_exceptions=True)
                        resume = (task.get("agent"), task.get("model"), task.get("session_id"))
                        attempt = 0
                        continue
                result = await worker
            finally:
                if changed is not None:
                    changed.cancel()
                    await asyncio.gather(changed, return_exceptions=True)
                if not worker.done():
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
            if "preparation" in result:
                return {**{key: task[key] for key in ("execution", "verification") if key in task}, **result}
            task["execution"] = result["execution"] = {key: result[key] for key in ("status", "error") if key in result}
            if control is not None:
                result["revision"] = task["revision"] = revision
            command = current_verifier()
            if result["status"] != "done" or not command:
                return result
            check_checkout = kwargs.get("checkout")
            try:
                checked_head = await check_checkout() if check_checkout is not None else ""
            except branches.BranchError as exc:
                return {**result, **preparation_failure(exc, "integration")}
            await progress("verifying", revision=revision, attempt=attempt + 1)
            check = await verification.verify(command, cwd)
            if control is not None and control.revision != revision:
                attempt = 0
                continue
            evidence = {key: mask_secrets(value, secrets or []) if isinstance(value, str) else value
                        for key, value in check.as_dict().items()}
            task["verification"] = result["verification"] = evidence
            try:
                if check_checkout is not None and await check_checkout() != checked_head:
                    raise branches.BranchError("검증 중 작업 커밋이 변경되었습니다.")
            except branches.BranchError as exc:
                return {**result, **preparation_failure(exc, "integration")}
            if check.ran and check.passed:
                return result
            if not check.failed or not check.retryable or attempt >= verification.max_retries():
                result.update(status="error", error=evidence["reason"] or evidence["output"] or "검증 실패")
                task.update(status="error", error=result["error"])
                return result
            attempt += 1
            resume = (task.get("agent"), task.get("model"), task.get("session_id"))
            instruction = verification.retry_prompt(instruction, check)

    # A delegated worker has no plan, so it has no plan-level context — but the
    # workspace's own notes are about the repository, not about one turn, and
    # they are exactly what stops this worker re-reading what an earlier one
    # already worked out (packages/orchestrator/context.py).
    prompt = shared_context.attach(
        prompt,
        shared_context.render(None, workspace_dir, remembered=shared_context.recall(workspace_dir)),
    )
    try:
        target_tier, candidates = load_routing_table().delegation_routes(
            parent_tier=parent_tier, override=tier, usage=usage_tracker.snapshot(),
            parent_agent=parent_agent, parent_model=parent_model, parent_effort=parent_effort,
            profile=profile,
        )
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}
    routes = usable(candidates)
    if not routes:
        return {"status": "error", "error": f"「{target_tier or '기본 자동'}」에서 사용할 수 있는 하위 에이전트가 없습니다."}
    selected = routes[0]
    cooldowns = shared_cooldowns()
    task = {"id": f"native:{agent_id}", "title": title, "agent": selected.agent,
            "model": selected.model, "tier": selected.tier, "status": "running", "output": "",
            "prompt": mask_secrets(original_prompt, secrets or []),
            "tools": [], "blocks": [], "turn_client_id": origin_client_id,
            "runtime_id": agent_id, **({"profile": profile} if profile else {})}
    native_agents[agent_id] = task
    timing = None

    async def announce() -> None:
        if timing is not None and timing.duration_ms is None and task["status"] != "running":
            # A CLI rung can finish before verification or a retry does.
            return
        # Replay retains the frame. Later deltas and tool results mutate the card.
        snapshot = {**task, "blocks": [dict(block) for block in task["blocks"]],
                    "tools": list(task["tools"])}
        frame = {"type": "subagent", "text": "", "session_id": None,
                    "is_error": task["status"] == "error",
                    "agent": task["agent"], "task": snapshot}
        await send(frame)
        if branch_send is not None and task.get("workspace_id"):
            await branch_send(task["workspace_id"], frame)

    # The card should exist while the worker's worktree is being prepared,
    # not only after its CLI has started or completed.
    await announce()

    if create_task_branch is not None:
        try:
            branch = (await create_task_branch(name or title, branch_name)
                      if branch_name else await create_task_branch(name or title))
        except Exception as exc:
            failure = preparation_failure(exc, "startup")
            await announce()
            return failure
        identity = {"branch": branch.branch, "workspace_id": branch.id, "workspace_path": branch.path}
        task.update(identity)
        base_commit = prior_base_commit

        async def checkout():
            return await branches.checkout_head(branch.path, branch.branch, base_commit=base_commit,
                                                project=workspace_dir)

        try:
            base_commit = await checkout()
            if getattr(branch, "compare_ref", "") and not is_resume:
                if base_commit != branch.compare_ref:
                    raise branches.BranchError("새 작업 브랜치의 HEAD가 등록된 기준 커밋과 다릅니다.")
            identity["base_commit"] = task["base_commit"] = base_commit
            marker = Path(branch.path) / ".ana" / "delegation-running.json"
            marker_data = {"origin": thread_id, "title": title, **identity,
                           "prompt": mask_secrets(original_prompt, secrets or []), "verify": current_verifier(),
                           **({"profile": profile} if profile else {}), **({"tier": tier} if tier else {})}
            write_text(marker, json.dumps(marker_data, ensure_ascii=False))
            if checkout_started is not None:
                await checkout_started(identity)
            for dependency in upstream:
                if dependency["status"] not in ("done", "integrated"):
                    raise branches.BranchError(f"선행 작업 실패: {dependency['id']}")
                commit = dependency.get("commit")
                if not commit:
                    continue  # Older successful records may have no changes or commit.
                await checkout()
                code, output = await worktrees.git(
                    *await worktrees.merge_command(dependency.get("branch") or "", cwd=branch.path,
                                                   source_commit=commit),
                    commit, cwd=branch.path,
                )
                if code:
                    await worktrees.git("merge", "--abort", cwd=branch.path)
                    raise branches.BranchError(f"선행 작업 병합 실패: {output[-2000:]}")
            task["worker_base_commit"] = await checkout()
            base_commit = task["worker_base_commit"]
            write_text(marker, json.dumps({**marker_data, "worker_base_commit": base_commit}, ensure_ascii=False))
            if checkout_started is not None:
                await checkout_started({"worker_base_commit": base_commit})
        except (branches.BranchError, OSError) as exc:
            result = preparation_failure(exc, "startup")
            await announce()
            return {**result, **identity}
        timing = timeline_blocks.TurnTiming()
        task["started_at"] = timing.started_at
        if branch_send is not None:
            await branch_send(branch.id, {"type": "prompt", "text": mask_secrets(original_prompt, secrets or []),
                                          "agent": selected.agent, "started_at": timing.started_at})
        await announce()
        cancelled = False
        try:
            result = await run_checked(
                routes, task, prompt, branch.path,
                worker_factory=worker_factory, usage_tracker=usage_tracker, workspace_id=thread_id,
                bind_worker_gate=bind_worker_gate, announce=announce, secrets=secrets, activity=activity,
                agent_id=agent_id, cooldowns=cooldowns, checkout=checkout,
            )
            if result["status"] == "done":
                try:
                    task["completion_head"] = await checkout()
                except branches.BranchError as exc:
                    result.update(preparation_failure(exc, "integration"))
        except asyncio.CancelledError:
            cancelled = True
            task.update(status="error", error="작업이 취소되었습니다.")
            raise
        except Exception as exc:
            error = mask_secrets(str(exc), secrets or [])
            task.update(status="error", error=error)
            result = {"status": "error", "error": error, "output": _text_so_far(task)}
        finally:
            task["duration_ms"] = timing.finish()
            if save_branch_turn is not None:
                try:
                    await save_branch_turn(branch, original_prompt,
                                           task.get("output") or _text_so_far(task), task)
                except Exception as exc:
                    task["history_error"] = mask_secrets(str(exc), secrets or [])
            if cancelled:
                with contextlib.suppress(Exception):
                    await announce()
                    if branch_send is not None:
                        await branch_send(branch.id, {"type": "cancelled", "text": "", "is_error": False,
                                                      "duration_ms": task["duration_ms"]})
        prepared = result.get("preparation", {})
        if result["status"] == "done" and prepare_task_branch is not None:
            await progress("preparing_integration", revision=task.get("revision", 1))
            try:
                prepared = await prepare_task_branch(branch, title, task)
            except Exception as exc:
                prepared = {"status": "failed", "detail": mask_secrets(str(exc), secrets or [])}
            if prepared.get("status") in ("ready", "empty"):
                try:
                    if prepared.get("commit") != await checkout():
                        raise branches.BranchError("준비된 작업 커밋과 현재 브랜치 커밋이 다릅니다.")
                except branches.BranchError as exc:
                    prepared = {"status": "failed", "detail": str(exc)}
            prepared = {**prepared, "stage": "integration"}
            if prepared["status"] not in ("ready", "empty"):
                detail = mask_secrets(prepared.get("detail") or prepared["status"], secrets or [])
                prepared["detail"] = detail
                result.update(status="error", error=f"작업 브랜치 준비 실패: {detail}")
                task.update(status="error", error=result["error"])
        if prepared:
            task["preparation"] = result["preparation"] = prepared
        result["commit"] = prepared.get("commit") if prepared.get("status") in ("ready", "empty") else None
        notice = branches.task_branch_notice(branch.branch, branch.id, prepared)
        result["output"] = f"{result.get('output') or ''}\n\n{notice}".strip()
        if task.get("history_error"):
            result["output"] += f"\n브랜치 대화 기록 저장 실패: {task['history_error']}"
        task["output"] = result["output"]
        await announce()
        if branch_send is not None:
            await branch_send(branch.id, {"type": "result" if result["status"] == "done" else "error",
                                          "text": result["output"], "is_error": result["status"] != "done",
                                          "duration_ms": task["duration_ms"]})
        return {**result, **identity, "worker_base_commit": base_commit}

    # Git callers without registered branches hand the lead a local worktree.
    tree = (
        await worktrees.create(workspace_dir, agent_id, thread_id=thread_id)
        if workspace_dir
        else None
    )
    cwd = tree.path if tree is not None else workspace_dir
    checkout = None
    if tree is not None:
        async def checkout():
            return await branches.checkout_head(tree.path, tree.branch, base_commit=task.get("base_commit", ""),
                                                project=tree.workspace)
        try:
            task["base_commit"] = await checkout()
        except branches.BranchError as exc:
            result = preparation_failure(exc, "startup")
            await announce()
            return result
    timing = timeline_blocks.TurnTiming()
    task["started_at"] = timing.started_at
    try:
        result = await run_checked(
            routes, task, prompt, cwd,
            worker_factory=worker_factory, usage_tracker=usage_tracker, workspace_id=thread_id,
            announce=announce, secrets=secrets, activity=activity,
            agent_id=agent_id, cooldowns=cooldowns, checkout=checkout,
        )
    finally:
        task["duration_ms"] = timing.finish()
    if tree is not None:
        prepared = {}
        if result["status"] == "done":
            await progress("preparing_integration", revision=task.get("revision", 1))
            outcome = await branches.prepare_worktree(tree, f"ANA delegate: {title}", base_commit=task["base_commit"])
            prepared = {**outcome.as_dict(), "commit": outcome.commit, "stage": "integration"}
            if outcome.status not in ("ready", "empty"):
                result.update(status="error", error=outcome.detail)
                task.update(status="error", error=outcome.detail)
            task["preparation"] = result["preparation"] = prepared
        result.update(branch=tree.branch, base_commit=task["base_commit"], commit=prepared.get("commit"))
        notice = branches.task_branch_notice(tree.branch, "", prepared)
        result["output"] = f"{result.get('output') or ''}\n\n{notice}".strip()
        task["output"] = result["output"]
    await announce()
    return result


async def _run_ladder(
    routes, task: dict, prompt: str, cwd: str, *, worker_factory, usage_tracker,
    announce, secrets, activity, agent_id: str, cooldowns, resume=None, checkout=None,
    bind_worker_gate=None, workspace_id: str = "",
) -> dict:
    """Runs one delegated task down the worker ladder, in `cwd`.

    Split out so the caller's `finally` can always merge and remove the
    worktree — the same shape `_work_the_task` has in the fan-out."""
    for index, route in enumerate(routes):
        task.update(agent=route.agent, model=route.model, tier=route.tier, status="running", output="",
                    blocks=[], session_id=None)
        await announce()
        idle_for = 0.0
        ran_for = 0.0
        idle_clean = False
        try:
            base_head = await checkout() if checkout is not None else await _head(cwd)
        except branches.BranchError as exc:
            detail = mask_secrets(str(exc), secrets or [])
            task.update(status="error", error=detail)
            return {"status": "error", "error": detail,
                    "preparation": {"status": "failed", "stage": "startup", "detail": detail}}
        run = None
        adapter = None
        try:
            for_task = getattr(worker_factory, "for_task", None)
            arguments = (route.agent, route.model, route.effort, Scope(), cwd)
            if for_task is not None and bind_worker_gate is not None:
                adapter = for_task(agent_id, *arguments,
                                   bind_gate=lambda worker: bind_worker_gate(worker, route, checkout))
            else:
                adapter = for_task(agent_id, *arguments) if for_task is not None else worker_factory(*arguments)
            attribute(adapter, agent_id)
            if activity is not None:
                activity.start(agent_id)
            async def report_text(text: str) -> None:
                timeline_blocks.append_text(task.setdefault("blocks", []),
                                            mask_secrets(text, secrets or []))
                await announce()
            async def report_reasoning(text: str) -> None:
                timeline_blocks.append_reasoning(task.setdefault("blocks", []),
                                                 mask_secrets(text, secrets or []))
                await announce()
            async def report_tool(tool: dict) -> None:
                def masked(value):
                    if isinstance(value, str):
                        return mask_secrets(value, secrets or [])
                    if isinstance(value, list):
                        return [masked(item) for item in value]
                    if isinstance(value, dict):
                        return {key: masked(item) for key, item in value.items()}
                    return value
                timeline_blocks.append_tool(task.setdefault("blocks", []), masked(tool))
                await announce()
            # Watched rather than timed: the lead used to wait a fixed 30
            # minutes on this call, which cut working workers off mid-task and
            # waited the full half hour on ones that had already died quietly.
            run = await supervise(
                _run_worker(
                    adapter,
                    prompt,
                    # Streamed to the card as it arrives, so the worker's own
                    # narration is visible while it works and survives a run
                    # that never reaches a result.
                    on_text=report_text,
                    on_reasoning=report_reasoning,
                    on_tool=report_tool,
                    tracker=activity,
                    key=agent_id,
                    session_id=(resume[2] if resume and resume[:2] == (route.agent, route.model) else None),
                    on_session=lambda session_id: task.update(session_id=session_id),
                    usage_tracker=usage_tracker, agent=route.agent, task_id=agent_id,
                    workspace_id=workspace_id,
                ),
                tracker=activity,
                key=agent_id,
                idle_timeout=idle_timeout_seconds(),
                wall_timeout=wall_timeout_seconds(),
            )
            error = run.error or ""
            output = run.output or ""
            failed = run.failed
        except IdleTimeout as idle:
            idle_for = idle.idle_for
            # A stalled worker that left no commit and no dirty files did no
            # work, so retrying the task on the next rung cannot duplicate it.
            # That is precisely when an idle timeout used to be terminal even
            # though the branch was still untouched.
            idle_clean = not await _has_work(cwd, base_head)
            error, output, failed = (
                f"하위 에이전트가 {idle.idle_for:.0f}초 동안 아무 활동이 없어 중단했습니다.",
                _text_so_far(task),
                True,
            )
        except WallTimeout as wall:
            ran_for = wall.ran_for
            error, output, failed = (
                f"하위 에이전트가 {wall.ran_for:.0f}초 제한을 넘겨 중단했습니다.",
                _text_so_far(task),
                True,
            )
        except Exception as exc:  # A worker failure can still move to the next rung.
            error, output, failed = str(exc), _text_so_far(task), True
        finally:
            try:
                close_gate = getattr(adapter, "close_worker_gate", None)
                if close_gate is not None:
                    await close_gate()
            finally:
                # A cancelled parent must still clear its idle clock, or the
                # next rung on the same agent id starts already timed out.
                if activity is not None:
                    activity.forget(agent_id)
        error = mask_secrets(error, secrets or [])
        output = mask_secrets(output, secrets or [])
        if run is not None and run.session_id:
            task["session_id"] = run.session_id
        if not failed:
            task.update(status="done", output=output, model=run.model or route.model)
            await announce()
            return {"status": "done", "output": output, "agent": route.agent}
        combined = f"{error}\n{output}"
        if is_current_account(adapter) and (is_usage_limit(combined) or is_auth_failure(combined)):
            # About the account, not this task: the next worker should start one
            # rung further down instead of finding out the same way.
            cooldowns.trip(label_for(route.agent, route.model), reason=error[:200])
        # A CLI error goes to the next rung whatever its reason. A timeout does
        # not: the worker may already have committed, and a second model
        # redoing the task from scratch would apply it twice.
        can_fail_over = (
            idle_clean
            if idle_for
            else not ran_for
        )
        if index + 1 < len(routes) and can_fail_over:
            next_route = routes[index + 1]
            record_failover(f"{route.agent}/{route.model}",
                            f"{next_route.agent}/{next_route.model}")
            continue
        # A worker that was given up on usually left work behind — the first one
        # ANA cut off had already committed — so whatever it did say goes back to
        # the lead with the reason. Reporting only "failed" is what made the lead
        # redo the work by hand.
        task.update(
            status="timeout" if (idle_for or ran_for) else "error",
            output=output,
            error=error or "하위 작업을 완료하지 못했습니다.",
        )
        await announce()
        return {
            "status": "error",
            "error": error or task["error"],
            "output": output,
        }
    task.update(status="error", error="사용 가능한 하위 에이전트가 없습니다.")
    await announce()
    return {"status": "error", "error": task["error"]}


async def _head(cwd: str) -> str:
    code, output = await worktrees.git("rev-parse", "HEAD", cwd=cwd)
    return output.strip() if code == 0 else ""


async def _has_work(cwd: str, base_head: str) -> bool:
    code, status = await worktrees.git("status", "--porcelain", cwd=cwd)
    if code != 0 or status.strip():
        return True
    return bool(base_head) and await _head(cwd) != base_head


def _text_so_far(task: dict) -> str:
    return "".join(
        block.get("text", "")
        for block in task.get("blocks") or []
        if block.get("kind") == "text"
    )
