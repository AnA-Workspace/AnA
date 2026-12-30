"""Per-agent monthly usage accounting and budget admission (no DB, no Docker).

The ledger is content-free SQLite under ANA_STATE_DIR; every test gets its own
directory from conftest. Provider calls and CLI subprocesses are replaced with
in-memory adapters so nothing here launches an agent or touches a live service.
"""
import asyncio
import math
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from apps.server.app import delegation, graph, main, read_only
from packages.adapters.base import AdapterEvent, AgentAdapter
from packages.observability.agent_usage import (
    AgentBudgetExceeded,
    metered_stream,
    token_measurement,
    usage_run,
    valid_cost,
)
from packages.observability.limits import UsageTracker, month_reset, month_start


class StreamAdapter(AgentAdapter):
    def __init__(self, *events: AdapterEvent, model: str | None = None):
        self.events = list(events)
        self.model = model
        self.prompts: list[str] = []

    async def run_stream(self, prompt: str, session_id: str | None = None):
        self.prompts.append(prompt)
        for event in self.events:
            yield event

    async def terminate(self) -> None:
        return None


def usage_event(tokens=120, *, cost_usd=None, is_error=False, event_type="result", rate=None):
    usage = (
        {"total_tokens": tokens, "input_tokens": tokens - 20, "output_tokens": 20,
         "cache_read_input_tokens": 999}
        if tokens is not None else None
    )
    if rate:
        usage = {"unifiedWindows": {"five_hour": {"utilization": rate}}}
    return AdapterEvent(
        type=event_type, text="done" if event_type == "result" else "",
        cost_usd=cost_usd, usage=usage, is_error=is_error, model=None,
    )


def request_for(tracker):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(usage_tracker=tracker)))


# --- measurement semantics ---------------------------------------------------

def test_token_measurement_keeps_unknown_partial_and_complete_apart():
    assert token_measurement(None) == (None, False)
    assert token_measurement("120") == (None, False)
    assert token_measurement({"total_tokens": 120, "input_tokens": 1, "output_tokens": 2}) == (120, True)
    assert token_measurement({"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 999}) == (15, True)
    assert token_measurement({"input_tokens": 10}) == (10, False)
    assert token_measurement({"output_tokens": -1}) == (None, False)
    assert token_measurement({"total_tokens": True}) == (None, False)

    assert valid_cost(0.0) is True
    assert valid_cost(1.25) is True
    assert valid_cost(None) is False
    assert valid_cost(False) is False
    assert valid_cost(-0.01) is False
    assert valid_cost(math.inf) is False
    assert valid_cost(math.nan) is False


@pytest.mark.asyncio
async def test_metered_stream_records_one_attributed_run_without_double_counting():
    tracker = UsageTracker()
    adapter = StreamAdapter(
        AdapterEvent(type="text", text="working"),
        usage_event(120, event_type="usage"),
        usage_event(120, cost_usd=0.02, event_type="result"),
        model="gpt-6-astra",
    )
    async with metered_stream(
        adapter, "hi", tracker=tracker, agent="codex", task_id="t-1",
        workspace_id="w-1", model="gpt-6-astra", kind="worker",
    ) as events:
        frames = [event async for event in events]
    assert len(frames) == 3

    report = tracker.accounting.report()
    assert len(report["runs"]) == 1
    run = report["runs"][0]
    assert (run["agent"], run["task_id"], run["workspace_id"], run["model"], run["kind"]) == (
        "codex", "t-1", "w-1", "gpt-6-astra", "worker"
    )
    assert run["tokens"] == 120 and run["usd"] == 0.02
    assert run["tokens_complete"] == 1 and run["usd_complete"] == 1
    assert run["state"] == "done"
    # Rolling windows get one sample per execution attempt, never one per frame.
    assert len(tracker._samples["codex"]) == 1
    assert tracker.snapshot()["codex"]["windows"][0]["tokens"] == 120


@pytest.mark.asyncio
async def test_unknown_cost_stays_unknown_and_explicit_zero_is_complete():
    tracker = UsageTracker()
    for cost in (None, 0.0):
        adapter = StreamAdapter(usage_event(10, cost_usd=cost))
        async with metered_stream(adapter, "hi", tracker=tracker, agent="codex", task_id=f"t-{cost}") as events:
            [event async for event in events]

    report = tracker.accounting.report()
    assert report["agents"]["codex"]["usd"] == 0.0
    assert report["agents"]["codex"]["usd_incomplete"] == 1
    assert sum(run["usd_complete"] for run in report["runs"]) == 1


@pytest.mark.asyncio
async def test_failed_and_interrupted_attempts_keep_partial_measurements():
    tracker = UsageTracker()
    adapter = StreamAdapter(usage_event(None, is_error=True, event_type="result", cost_usd=0.01))
    async with metered_stream(adapter, "hi", tracker=tracker, agent="codex", task_id="failed") as events:
        [event async for event in events]
    failed = tracker.accounting.report()["runs"][0]
    assert failed["state"] == "error" and failed["tokens"] is None and failed["usd"] == 0.01
    assert failed["tokens_complete"] == 0 and failed["usd_complete"] == 1

    with pytest.raises(asyncio.CancelledError):
        async with metered_stream(StreamAdapter(), "hi", tracker=tracker, agent="kimi", task_id="cancelled") as events:
            [event async for event in events]
            raise asyncio.CancelledError
    interrupted = next(r for r in tracker.accounting.report()["runs"] if r["task_id"] == "cancelled")
    assert interrupted["state"] == "interrupted"
    assert interrupted["tokens"] is None and interrupted["tokens_complete"] == 0
    assert interrupted["usd_complete"] == 0


@pytest.mark.asyncio
async def test_metered_stream_early_break_is_interrupted_not_done():
    tracker = UsageTracker()
    adapter = StreamAdapter(usage_event(15, cost_usd=None, event_type="usage"), AdapterEvent(type="text", text="partial"))
    async with metered_stream(adapter, "hi", tracker=tracker, agent="codex", task_id="stopped") as events:
        async for event in events:
            break
    run = tracker.accounting.report()["runs"][0]
    assert run["state"] == "interrupted" and run["tokens"] == 15
    assert run["tokens_complete"] == 0


def test_usage_run_works_with_legacy_test_double():
    class FakeUsage:
        def __init__(self):
            self.calls = []

        def record_tokens(self, agent, tokens, usd=0.0):
            self.calls.append((agent, tokens, usd))

    fake = FakeUsage()
    with usage_run(fake, "claude") as measurement:
        measurement.observe(usage_event(42, cost_usd=0.05))
    assert fake.calls == [("claude", 42, 0.05)]


# --- budgets, concurrency, persistence ---------------------------------------

def run_turn(tracker, agent, tokens=10, usd=0.01, *, task_id=None, **scope):
    with usage_run(tracker, agent, task_id=task_id, **scope) as measurement:
        measurement.observe(usage_event(tokens, cost_usd=usd))
    return measurement


def test_budget_admission_allows_overshoot_by_one_run_then_blocks():
    tracker = UsageTracker()
    tracker.accounting.set_budget("codex", tokens=100, usd=None)
    run_turn(tracker, "codex", tokens=60)
    # Admission looks at what was spent *before* the run, so the second run is
    # allowed and can overshoot; the third one is refused.
    run_turn(tracker, "codex", tokens=60)
    report = tracker.accounting.report()
    assert report["agents"]["codex"]["tokens"] == 120
    assert "토큰 예산에 도달" in report["agents"]["codex"]["blocked_reason"]
    with pytest.raises(AgentBudgetExceeded, match="토큰 예산에 도달"):
        run_turn(tracker, "codex", tokens=1)


def test_unknown_data_blocks_only_the_configured_dimension_and_can_be_acknowledged():
    tracker = UsageTracker()
    tracker.accounting.set_budget("codex", tokens=None, usd=1.0)
    run_turn(tracker, "codex", tokens=50, usd=None)  # unknown USD, known tokens
    report = tracker.accounting.report()
    assert "USD 보고가 미확인" in report["agents"]["codex"]["blocked_reason"]
    with pytest.raises(AgentBudgetExceeded, match="USD 보고가 미확인"):
        run_turn(tracker, "codex", tokens=1, usd=0.01)

    assert tracker.accounting.acknowledge_incomplete("codex") == 1
    assert tracker.accounting.report()["agents"]["codex"]["blocked_reason"] is None
    run_turn(tracker, "codex", tokens=10, usd=0.5)
    assert tracker.accounting.report()["agents"]["codex"]["usd"] == 0.5
    run_turn(tracker, "codex", tokens=10, usd=0.6)  # admitted before the cap, overshoots once
    assert tracker.accounting.report()["agents"]["codex"]["usd"] == 1.1
    with pytest.raises(AgentBudgetExceeded, match="USD 예산에 도달"):
        run_turn(tracker, "codex", tokens=1, usd=0.01)


def test_concurrent_runs_are_blocked_and_dead_reservations_are_reaped():
    tracker = UsageTracker()
    tracker.accounting.set_budget("claude", tokens=10_000, usd=None)
    with usage_run(tracker, "claude", task_id="first") as first:
        first.observe(usage_event(20, cost_usd=0.01))
        with pytest.raises(AgentBudgetExceeded, match="다른 실행이 진행 중"):
            tracker.accounting.start("claude")
    assert tracker.accounting.report()["agents"]["claude"]["blocked_reason"] is None

    # A reservation left by a process that no longer exists must not hold the
    # budget hostage after a crash or restart.
    with tracker.accounting.connect() as db:
        db.execute("""INSERT INTO agent_run (id,agent,kind,started,state,pid)
            VALUES ('stale','claude','lead',?,'running',999999)""", (time.time(),))
    assert tracker.accounting.report()["agents"]["claude"]["active_runs"] == 0
    # The dead reservation left no measurement; acknowledging that uncertainty
    # is required before a budgeted agent may run again.
    assert tracker.accounting.acknowledge_incomplete("claude") == 1
    with usage_run(tracker, "claude", task_id="after-crash") as second:
        second.observe(usage_event(10, cost_usd=0.01))
    assert tracker.accounting.report()["agents"]["claude"]["runs"] == 3


def test_monthly_period_rollover_and_restart_persistence(tmp_path, monkeypatch):
    monkeypatch.setenv("ANA_STATE_DIR", str(tmp_path))
    tracker = UsageTracker()
    now = time.time()
    tracker.accounting.set_budget("kimi", tokens=100, usd=None)
    tracker.record_tokens("kimi", 200, usd=0.02, now=now, event_id="import-1", task_id="ext")
    # Replayed measurement with the same id is ignored, never double counted.
    tracker.record_tokens("kimi", 200, usd=0.02, now=now, event_id="import-1", task_id="ext")
    assert tracker.accounting.report()["agents"]["kimi"]["tokens"] == 200
    assert tracker.accounting.report()["period"] == "utc_calendar_month"
    assert tracker.accounting.report()["starts_at"] == month_start(now)
    assert tracker.accounting.report()["resets_at"] == month_reset(now)

    restarted = UsageTracker()
    assert restarted.accounting.report()["agents"]["kimi"]["tokens"] == 200
    assert restarted.accounting.report()["agents"]["kimi"]["budget"]["tokens"] == 100
    assert restarted.snapshot()["kimi"]["windows"][0]["tokens"] == 200
    with pytest.raises(AgentBudgetExceeded):
        restarted.accounting.start("kimi")

    next_month = month_reset(now) + 60
    assert restarted.accounting.report(now=next_month)["agents"]["kimi"]["blocked_reason"] is None
    assert restarted.accounting.start("kimi", now=next_month)


def test_acknowledgement_does_not_invent_missing_cost():
    tracker = UsageTracker()
    with usage_run(tracker, "codex", task_id="no-cost") as measurement:
        measurement.observe(usage_event(25, cost_usd=None))
    tracker.accounting.set_budget("codex", tokens=None, usd=1.0)
    assert tracker.accounting.acknowledge_incomplete("codex") == 1
    report = tracker.accounting.report()
    assert report["agents"]["codex"]["usd"] is None
    assert report["agents"]["codex"]["usd_incomplete"] == 1
    assert report["agents"]["codex"]["blocked_reason"] is None


# --- endpoints (called directly, without the DB-backed lifespan) --------------

@pytest.mark.asyncio
async def test_budget_endpoints_validate_set_and_clear():
    tracker = UsageTracker()
    request = request_for(tracker)

    report = await main.usage_report(request)
    assert report["period"] == "utc_calendar_month"
    assert "codex" in report["agents"]

    report = await main.put_usage_budget(request, main.UsageBudgetUpdate(agent="codex", tokens=5000, usd=2.0))
    assert report["agents"]["codex"]["budget"] == {"tokens": 5000, "usd": 2.0}

    # An omitted field keeps its value; an explicit null clears it.
    report = await main.put_usage_budget(request, main.UsageBudgetUpdate(agent="codex", usd=None))
    assert report["agents"]["codex"]["budget"] == {"tokens": 5000, "usd": None}

    run_turn(tracker, "codex", tokens=10, usd=None)
    await main.put_usage_budget(request, main.UsageBudgetUpdate(agent="codex", tokens=None, usd=1.0))
    assert "미확인" in (await main.usage_report(request))["agents"]["codex"]["blocked_reason"]
    ack = await main.ack_usage_budget(request, main.UsageAckUpdate(agent="codex"))
    assert ack["acknowledged"] == 1
    assert ack["agents"]["codex"]["blocked_reason"] is None

    with pytest.raises(ValueError, match="정수"):
        tracker.accounting.set_budget("codex", 1.5, None)
    for body in (
        main.UsageBudgetUpdate(agent="ghost", tokens=10),
        main.UsageBudgetUpdate(agent="codex", tokens=-1),
        main.UsageBudgetUpdate(agent="codex", usd=math.inf),
    ):
        with pytest.raises(HTTPException) as caught:
            await main.put_usage_budget(request, body)
        assert caught.value.status_code == 422
    with pytest.raises(HTTPException) as caught:
        await main.ack_usage_budget(request, main.UsageAckUpdate(agent="ghost"))
    assert caught.value.status_code == 422


# --- runtime wiring ----------------------------------------------------------

@pytest.mark.asyncio
async def test_graph_lead_worker_and_planning_are_attributed():
    tracker = UsageTracker()
    events = [usage_event(50, cost_usd=0.03)]
    adapter = StreamAdapter(*events)

    run = await graph._run_worker(
        adapter, "do work", tracker=None, key="t-1", usage_tracker=tracker,
        agent="codex", task_id="t-1", workspace_id="w-1",
    )
    assert not run.failed and run.tokens == 50 and run.cost_usd == 0.03

    outcome = graph._TurnOutcome(session_id=None)
    await graph._stream_turn(
        adapter, outcome=outcome, prompt="hello", agent="claude", session_id=None,
        writer=lambda frame: None, base_cost_usd=0.0, base_tokens=0,
        rate_limit_utilization=0.95, usage_tracker=tracker, workspace_id="w-1",
    )
    assert outcome.turn_tokens == 50

    class Tracer:
        def span(self, *a, **kw):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

    tracer = Tracer()
    await graph._ask_for_plan(
        adapter, "plan", tracer=tracer, trace={}, span="plan",
        usage={"tracker": tracker, "agent": "kimi", "workspace_id": "w-1", "model": "kimi-k3"},
    )

    runs = tracker.accounting.report()["runs"]
    assert {(r["agent"], r["kind"], r["task_id"], r["workspace_id"]) for r in runs} == {
        ("codex", "worker", "t-1", "w-1"),
        ("claude", "lead", None, "w-1"),
        ("kimi", "planning", None, "w-1"),
    }
    assert len(runs) == 3  # no extra per-frame or end-of-turn duplicate
    assert tracker.accounting.report()["agents"]["claude"]["tokens"] == 50


@pytest.mark.asyncio
async def test_failover_attempts_are_distinct_execution_runs():
    tracker = UsageTracker()
    attempts = 0

    class Factory:
        def for_task(self, task_id, agent, model, effort, scope, cwd):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return StreamAdapter(usage_event(None, is_error=True, cost_usd=None))
            return StreamAdapter(usage_event(20, cost_usd=0.01))

    def writer(frame):
        return None

    task = SimpleNamespace(id="t-failover", agent="codex", verify="", scope=object())
    card = {"blocks": []}
    routes = [
        SimpleNamespace(agent="claude", model="m1", effort=None, tier=None),
        SimpleNamespace(agent="codex", model="m2", effort=None, tier=None),
    ]
    await graph._work_the_task(
        task, "prompt", "base", "/tmp", routes, Factory(), writer,
        card=card, usage_tracker=tracker, workspace_id="w-1",
    )
    # Each rung's attempt gets its own ID and measurement; a failed rung's
    # unknown cost is kept as unknown rather than folded into the next rung.
    assert attempts == 2
    runs = tracker.accounting.report()["runs"]
    assert len(runs) == 2 and len({r["id"] for r in runs}) == 2
    assert {r["agent"] for r in runs} == {"claude", "codex"}
    failed = next(r for r in runs if r["agent"] == "claude")
    assert failed["state"] == "error" and failed["tokens"] is None and failed["usd"] is None
    ok = next(r for r in runs if r["agent"] == "codex")
    assert ok["state"] == "done" and ok["tokens"] == 20 and ok["usd"] == 0.01
    assert all(r["task_id"] == "t-failover" for r in runs)


@pytest.mark.asyncio
async def test_delegated_ladder_passes_task_and_workspace_scope():
    tracker = UsageTracker()
    routes = [SimpleNamespace(agent="codex", model="m", effort=None, tier=None)]
    task = {"id": "routed:t-9", "blocks": [], "status": "running"}
    factory = SimpleNamespace(for_task=lambda *a: StreamAdapter(usage_event(80, cost_usd=0.04)))
    result = await delegation._run_ladder(
        routes, task, "prompt", "/tmp", worker_factory=factory, usage_tracker=tracker,
        announce=lambda: asyncio.sleep(0), secrets=(), activity=None,
        agent_id="routed:t-9", cooldowns=SimpleNamespace(trip=lambda *a, **kw: None),
        workspace_id="w-9",
    )
    assert result["status"] == "done"
    runs = tracker.accounting.report()["runs"]
    assert len(runs) == 1
    assert (runs[0]["agent"], runs[0]["task_id"], runs[0]["workspace_id"], runs[0]["tokens"]) == (
        "codex", "routed:t-9", "w-9", 80
    )


def _git(*args: str, cwd: Path):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.mark.asyncio
async def test_read_only_runtime_records_additive_tokens_and_respects_budget(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", cwd=repo)
    _git("config", "user.email", "test@example.com", cwd=repo)
    _git("config", "user.name", "Test", cwd=repo)
    (repo / "a.txt").write_text("evidence\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-m", "init", cwd=repo)
    tracker = UsageTracker()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        payload = {
            "status": "completed",
            "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "finding"}]}],
            "usage": {"total_tokens": 18},
        }
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(read_only, "AsyncClient",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    route = SimpleNamespace(agent="codex", model="api-review-model", effort="medium", tier=None)
    result = await read_only.run(
        "Review", "Trace the code", route=route, key="test-key", workspace_dir=str(repo),
        profile="reviewer", task_id="ro-ro-1", control=None, usage_tracker=tracker,
        native_agents={}, send=lambda frame: asyncio.sleep(0), secrets=(),
        origin_client_id="c1", upstream=(), activity=None, workspace_id="w-ro",
    )
    assert result["status"] == "done"
    runs = tracker.accounting.report()["runs"]
    assert len(runs) == 1
    assert (runs[0]["kind"], runs[0]["task_id"], runs[0]["workspace_id"], runs[0]["tokens"]) == (
        "read_only", "ro-ro-1", "w-ro", 18
    )
    assert runs[0]["usd"] is None and runs[0]["usd_complete"] == 0

    # A tokens budget now blocks the next read-only task with the Korean reason.
    tracker.accounting.set_budget("codex", tokens=10, usd=None)
    blocked = await read_only.run(
        "Review", "Trace the code", route=route, key="test-key", workspace_dir=str(repo),
        profile="reviewer", task_id="ro-ro-2", control=None, usage_tracker=tracker,
        native_agents={}, send=lambda frame: asyncio.sleep(0), secrets=(),
        origin_client_id="c1", upstream=(), activity=None, workspace_id="w-ro",
    )
    assert blocked["status"] == "error" and "토큰 예산에 도달" in blocked["error"]
