"""Run optional, branchless research within a routed worker's lifetime."""

import asyncio
import hashlib
import json
import logging
import uuid

from apps.server.app import read_only
from packages.mcp.servers.repo_reader import Reader
from packages.orchestrator.cooldown import usable
from packages.orchestrator.profiles import parse_profile, validate_read_only
from packages.orchestrator.routing import load_routing_table

MAX_CHILDREN = 2
MAX_ACTIVE_CHILDREN = 2
PARENT_AGENTS = {"claude", "codex"}


class Subdelegation:
    def __init__(self, coordinator, registry, usage_tracker, credential, secrets):
        self.project = coordinator
        self.registry = registry
        self.usage_tracker = usage_tracker
        self.credential = credential
        self.secrets = secrets

    def bind(self, worker, parent, route, checkout, origin_client_id):
        # The durable task record is the opt-in: without the lead's
        # allow_subdelegation flag on it, no grant exists for this worker.
        if (route.agent in PARENT_AGENTS and checkout
                and parent.get("workspace_id") and parent.get("allow_subdelegation")
                and not parent.get("read_only") and not parent.get("parent_task_id")
                and worker.scope.unrestricted):
            worker.subdelegation = ParentRun(
                self, worker, parent, route.tier, checkout, origin_client_id,
            )

    def revoke(self, *, parent_task_id=None, goal_id=None):
        for worker in tuple(self.registry.workers.values()):
            grant = worker.subdelegation
            if grant and grant.service is self and (
                grant.parent_id == parent_task_id or grant.goal_id == goal_id
            ):
                grant.revoke()

    def route(self, parent_tier, profile, override):
        table = load_routing_table()
        if parent_tier not in table.tiers:
            raise ValueError("상위 작업에 확인 가능한 라우팅 단계가 없습니다.")
        ceiling = table.tiers.index(parent_tier)
        target = override or table.profile_tier(profile) or parent_tier
        if override and (target not in table.tiers or table.tiers.index(target) > ceiling):
            raise ValueError("상위 작업의 현재 라우팅 단계 이하를 지정하세요.")
        tier = table.tiers[min(table.tiers.index(target), ceiling)]
        _, candidates = table.delegation_routes(
            parent_tier=parent_tier, override=tier, usage=self.usage_tracker.snapshot(),
        )
        route = next((r for r in usable(candidates) if r.agent == "codex" and r.model
                      and r.tier in table.tiers and table.tiers.index(r.tier) <= ceiling), None)
        if route is None:
            raise ValueError("허용된 라우팅 단계에 읽기 전용 Codex API 모델이 없습니다.")
        return route, read_only.api_key_for(route, self.credential)


class ParentRun:
    def __init__(self, service, worker, parent, tier, checkout, origin_client_id):
        self.service = service
        self.worker = worker
        self.parent_id = parent["id"]
        self.revision = parent["revision"]
        self.workspace_id = parent["workspace_id"]
        self.goal_id = parent["goal_id"]
        self.goal_revision = service.project.state["goals"].get(self.goal_id, {}).get("revision", 1)
        self.tier = tier
        self.checkout = checkout
        self.origin_client_id = origin_client_id
        self.run_id = uuid.uuid4().hex
        self.revoked = False
        self.execution = None
        self.completion = None

    def valid(self):
        project = self.service.project
        task = project.state["tasks"].get(self.parent_id)
        goal = project.state["goals"].get(self.goal_id)
        if task is None or goal is None:
            return False  # The state was replaced or reloaded under this run.
        parent_run = project.manager.by_id.get(self.parent_id)
        return (
            not self.revoked
            and self.service.registry.workers.get(self.worker.token) is self.worker
            and parent_run is not None and not parent_run.done() and not parent_run.cancelling()
            and task["status"] in ("running", "waiting") and task["revision"] == self.revision
            and task.get("allow_subdelegation") is True and task.get("goal_id") == self.goal_id
            and not task.get("parent_task_id") and not task.get("read_only")
            and self.worker.agent_id == f"routed:{self.parent_id}"
            and task.get("workspace_id") == self.workspace_id
            and task.get("workspace_path") == self.worker.workspace
            and goal["status"] == "active" and goal["revision"] == self.goal_revision
        )

    def revoke(self):
        if self.revoked:
            return
        self.revoked = True
        if self.execution is not None and not self.execution.done():
            self.execution.cancel()

    async def close(self):
        self.revoke()
        cancelled = False
        while self.completion is not None and not self.completion.done():
            try:
                await asyncio.shield(self.completion)
            except asyncio.CancelledError:
                # A second parent cancellation must not abandon the child's
                # HTTP/Git cleanup or the final durable status update.
                cancelled = True
            except Exception:
                logging.getLogger(__name__).exception(
                    "Could not drain child tasks of %s", self.parent_id)
                break
        if cancelled:
            raise asyncio.CancelledError

    def request(self, *, task_id="", title="", prompt="", profile="", tier=""):
        if not self.valid():
            raise ValueError("현재 상위 작업에서 조사 위임을 사용할 수 없습니다.")
        project = self.service.project
        children = [t for t in project.state["tasks"].values() if t.get("parent_task_id") == self.parent_id]
        lineage = {
            "parent_task_id": self.parent_id, "parent_revision": self.revision,
            "parent_workspace_id": self.workspace_id, "parent_goal_revision": self.goal_revision,
            "depth": 2, "parent_run_id": self.run_id,
        }
        scoped = [t for t in children if all(t.get(k) == v for k, v in lineage.items())]
        if task_id:
            record = next((t for t in scoped if t["id"] == task_id), None)
            if record is None:
                raise ValueError("현재 상위 작업의 조사 ID가 아닙니다.")
            return self.result(record)

        if not title or not prompt:
            raise ValueError("조사 제목과 지시가 필요합니다.")
        profile = parse_profile(profile)
        validate_read_only(True, profile)
        key = hashlib.sha256(json.dumps([title, prompt, profile, tier]).encode()).hexdigest()
        previous = next((t for t in scoped if t.get("request_key") == key), None)
        if previous:
            return self.result(previous)
        if len(children) >= MAX_CHILDREN:
            raise ValueError(f"상위 작업의 전체 조사 위임 한도({MAX_CHILDREN}건)에 도달했습니다.")
        if self.completion is not None and not self.completion.done():
            raise ValueError("이 상위 작업의 진행 중인 조사부터 확인하세요.")
        slots = self.service.registry.child_runs
        if sum(not task.done() for task in slots) >= MAX_ACTIVE_CHILDREN:
            raise ValueError("읽기 전용 조사 실행 슬롯이 모두 사용 중입니다. 잠시 후 다시 시도하세요.")
        route, credential = self.service.route(self.tier, profile, tier)

        # All admission checks, durable accounting and task registration run
        # in one event-loop step, before either persistence or model I/O.
        task_id = uuid.uuid4().hex
        project.register_task(task_id, project.clean(title), prompt, self.goal_id, [], 0,
                              profile=profile, tier=route.tier, tier_source="subdelegation",
                              read_only=True, lineage={**lineage, "request_key": key})
        record = project.state["tasks"][task_id]
        self.execution = asyncio.create_task(
            self.run(record, route, credential), name=f"subdelegate:{task_id}",
        )
        self.completion = asyncio.create_task(self.finish(record, self.execution))
        slots.add(self.completion)
        self.completion.add_done_callback(slots.discard)
        return self.result(record)

    @staticmethod
    def result(task):
        status = {"queued": "running", "integrated": "done"}.get(task["status"], task["status"])
        return {"status": status, "task_id": task["id"], **{
            field: task[field] for field in ("output", "error", "read_only_head") if field in task
        }}

    async def run(self, record, route, credential):
        project = self.service.project
        await project.save()
        if not self.valid():
            return {"status": "cancelled"}
        head = await self.checkout()
        if not self.valid():
            return {"status": "cancelled"}
        session = self.worker.session
        task_id = record["id"]
        runtime_id = f"routed:{task_id}"
        record["status"] = "running"
        record["route"] = {key: getattr(route, key) for key in ("agent", "model", "tier")}
        session.native_agents[runtime_id] = {
            "id": f"native:{runtime_id}", "title": record["title"], "status": "running",
            "turn_client_id": self.origin_client_id, "read_only": True,
            **{key: record[key] for key in ("parent_task_id", "parent_revision", "parent_workspace_id",
                                           "parent_goal_revision", "parent_run_id", "goal_id", "depth")},
        }
        return await read_only.run(
            record["title"], record["prompt"], route=route, key=credential,
            workspace_dir=self.worker.workspace, profile=record["profile"], task_id=task_id,
            control=None, usage_tracker=self.service.usage_tracker, native_agents=session.native_agents,
            send=session.send, secrets=self.service.secrets, origin_client_id=self.origin_client_id,
            upstream=(), activity=session.activity, workspace_id=self.workspace_id,
            pinned_reader=Reader(self.worker.workspace, head, ancestry_only=True),
            on_progress=lambda phase, **details: project.task_changed(task_id, phase, **details),
        )

    async def finish(self, record, execution):
        project = self.service.project
        try:
            try:
                result = await execution
            except asyncio.CancelledError:
                result = {"status": "cancelled"}
            except Exception:
                result = {"status": "error", "error": "읽기 전용 조사 작업이 실패했습니다."}
            if not self.valid():
                result = {"status": "cancelled", "error": "상위 작업의 실행 또는 요구사항이 변경되었습니다."}
            card = self.worker.session.native_agents.get(f"routed:{record['id']}")
            if card is not None:
                card["output"] = result.get("output", "")
            await project.finish_task(record["id"], result)
        except Exception:
            logging.getLogger(__name__).exception("Could not persist child task %s", record["id"])
