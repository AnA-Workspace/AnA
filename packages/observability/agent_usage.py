"""Durable, content-free accounting and admission for ANA's monthly agent budgets.

SQLite transactions serialize admission across tracker instances. Budgets cap
reported usage, not provider billing: an admitted run can overshoot by one run.
Missing measurements stay missing (never invented as zero) and block a budgeted
agent until the user acknowledges the uncertainty.
"""
import asyncio
from contextlib import asynccontextmanager, aclosing, contextmanager
from pathlib import Path
import math
import os
import sqlite3
import time
import uuid

from packages.orchestrator.handoff import AGENTS


class AgentBudgetExceeded(ValueError):
    pass


def token_measurement(usage):
    """(tokens, complete) from a CLI's normalized usage frame.

    `total_tokens` is the run's own total when present. Otherwise summing valid
    input/output tokens is complete only when both sides are present; cache
    breakdown is never added on top of the input total.
    """
    if not isinstance(usage, dict):
        return None, False
    valid = lambda value: type(value) is int and value >= 0
    if valid(usage.get("total_tokens")):
        return usage["total_tokens"], True
    values = [usage.get(key) for key in ("input_tokens", "output_tokens")]
    measured = [value for value in values if valid(value)]
    return (sum(measured), len(measured) == 2) if measured else (None, False)


def valid_cost(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _process_identity(pid):
    """Linux process instance, including the boot and container PID namespace.

    An unreadable identity is unknown, never evidence that an owner died.
    The stat command name may itself contain spaces and closing parentheses.
    """
    try:
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        namespace = os.readlink(f'/proc/{pid}/ns/pid')
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        started = int(fields[19])  # stat field 22; fields[0] is field 3.
        return f'{boot}:{namespace}:{started}' if boot else None
    except (OSError, ValueError, IndexError):
        return None


class AgentUsage:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS agent_budget (
                    agent TEXT PRIMARY KEY, tokens INTEGER, usd REAL
                );
                CREATE TABLE IF NOT EXISTS agent_run (
                    id TEXT PRIMARY KEY, agent TEXT NOT NULL, task_id TEXT,
                    workspace_id TEXT, model TEXT, kind TEXT NOT NULL,
                    started REAL NOT NULL, ended REAL, state TEXT NOT NULL,
                    tokens INTEGER, usd REAL, tokens_complete INTEGER NOT NULL DEFAULT 0,
                    usd_complete INTEGER NOT NULL DEFAULT 0, pid INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS agent_run_month ON agent_run(agent, started);
                CREATE TABLE IF NOT EXISTS usage_meta (key TEXT PRIMARY KEY, value REAL);
            """)
            # Older ledgers predate the acknowledgement flag; keep their rows.
            columns = {row[1] for row in db.execute("PRAGMA table_info(agent_run)")}
            if "acknowledged" not in columns:
                db.execute("ALTER TABLE agent_run ADD COLUMN acknowledged INTEGER NOT NULL DEFAULT 0")
            if "process_identity" not in columns:
                db.execute("ALTER TABLE agent_run ADD COLUMN process_identity TEXT")
            db.execute("INSERT OR IGNORE INTO usage_meta VALUES ('tracking_since', ?)", (time.time(),))
            self._reap_dead(db)

    @staticmethod
    def _reap_dead(db):
        # A dead process cannot finish its reservations. Keep its partial
        # measurements and uncertainty instead of resetting spend to zero.
        for row in db.execute("SELECT DISTINCT pid,process_identity FROM agent_run WHERE state='running'").fetchall():
            dead = False
            try:
                os.kill(row['pid'], 0)
            except ProcessLookupError:
                dead = True
            except PermissionError:
                pass
            identity = _process_identity(row['pid']) if not dead else None
            if dead or (row['process_identity'] is not None and identity is not None
                        and row['process_identity'] != identity):
                db.execute("""UPDATE agent_run SET state='interrupted', ended=?,
                    tokens_complete=0,usd_complete=0,acknowledged=0
                    WHERE state='running' AND pid=? AND process_identity IS ?""",
                           (time.time(), row['pid'], row['process_identity']))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, agent, tokens, usd, *, now, event_id=None, task_id=None, workspace_id=None,
               model=None, kind="reported"):
        """Import one external measurement, deduplicated by `event_id`."""
        with self.connect() as db:
            return db.execute("""INSERT OR IGNORE INTO agent_run
                (id,agent,task_id,workspace_id,model,kind,started,ended,state,tokens,usd,
                 tokens_complete,usd_complete,pid,acknowledged)
                VALUES (?,?,?,?,?,?,?,?,'done',?,?,?,?,?,0)""",
                (event_id or uuid.uuid4().hex, agent, task_id, workspace_id, model, kind, now, now,
                 tokens, usd, tokens is not None, usd is not None, os.getpid())).rowcount > 0

    def set_budget(self, agent, tokens, usd):
        if agent not in AGENTS:
            raise ValueError("알 수 없는 에이전트입니다.")
        if tokens is not None and (type(tokens) is not int or tokens < 0 or tokens > 2**53 - 1):
            raise ValueError("토큰 예산은 0 이상의 정수 또는 빈 값이어야 합니다.")
        if usd is not None and not valid_cost(usd):
            raise ValueError("USD 예산은 0 이상의 유한한 수 또는 빈 값이어야 합니다.")
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO agent_budget VALUES (?, ?, ?)", (agent, tokens, usd))

    @staticmethod
    def _summary(db, agent, since):
        return dict(db.execute("""
            SELECT COUNT(*) AS runs, COALESCE(SUM(tokens), 0) AS tokens,
                SUM(usd) AS usd,
                SUM(tokens_complete=0) AS tokens_incomplete,
                SUM(usd_complete=0) AS usd_incomplete,
                SUM(tokens_complete=0 AND acknowledged=0) AS tokens_unacknowledged,
                SUM(usd_complete=0 AND acknowledged=0) AS usd_unacknowledged,
                SUM(state='running') AS active_runs
            FROM agent_run WHERE agent=? AND started>=?
        """, (agent, since)).fetchone())

    def _reason(self, db, agent, since):
        budget = db.execute("SELECT * FROM agent_budget WHERE agent=?", (agent,)).fetchone()
        if budget is None or (budget['tokens'] is None and budget['usd'] is None):
            return None
        self._reap_dead(db)
        if db.execute("SELECT 1 FROM agent_run WHERE agent=? AND state='running' LIMIT 1", (agent,)).fetchone():
            return f"{agent}: 예산이 설정된 에이전트의 다른 실행이 진행 중이거나 종료 확인이 필요합니다."
        summary = self._summary(db, agent, since)
        for key, label in (("tokens", "토큰"), ("usd", "USD")):
            if budget[key] is None:
                continue
            if summary[f'{key}_unacknowledged']:
                return f"{agent}: 이번 달 {label} 보고가 미확인 또는 부분 보고 상태여서 새 실행을 차단했습니다. 확인 후 다시 시도하거나 예산을 비우세요."
            if (summary[key] or 0) >= budget[key]:
                return f"{agent}: 이번 달 {label} 예산에 도달해 새 실행을 차단했습니다."
        return None

    def start(self, agent, *, task_id=None, workspace_id=None, model=None, kind="lead", now=None):
        from packages.observability.limits import month_start
        if agent not in AGENTS:
            raise ValueError("알 수 없는 에이전트입니다.")
        now = time.time() if now is None else now
        run_id = uuid.uuid4().hex  # New execution attempt, never a provider session ID.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            reason = self._reason(db, agent, month_start(now))
            if reason:
                raise AgentBudgetExceeded(reason)
            db.execute("""INSERT INTO agent_run
                (id,agent,task_id,workspace_id,model,kind,started,state,pid,process_identity)
                VALUES (?,?,?,?,?,?,?,'running',?,?)""",
                       (run_id, agent, task_id, workspace_id, model, kind, now, os.getpid(),
                        _process_identity(os.getpid())))
        return run_id

    def update(self, run_id, tokens, usd, tokens_complete, usd_complete, *, state="running", model=None):
        with self.connect() as db:
            db.execute("""UPDATE agent_run SET tokens=?,usd=?,tokens_complete=?,usd_complete=?,
                state=?,ended=?,model=COALESCE(?,model) WHERE id=? AND state='running'""",
                       (tokens, usd, tokens_complete, usd_complete, state,
                        None if state == "running" else time.time(), model, run_id))

    def acknowledge_incomplete(self, agent, *, now=None):
        """Accept the uncertainty of this month's unknown/partial reports.

        Acknowledging does not invent the missing figures: it only lets a
        budgeted agent run again, with the explicit risk of overshooting.
        """
        from packages.observability.limits import month_start
        if agent not in AGENTS:
            raise ValueError("알 수 없는 에이전트입니다.")
        now = time.time() if now is None else now
        with self.connect() as db:
            return db.execute("""UPDATE agent_run SET acknowledged=1
                WHERE agent=? AND started>=? AND acknowledged=0 AND state!='running'
                  AND (tokens_complete=0 OR usd_complete=0)""", (agent, month_start(now))).rowcount

    def report(self, *, now=None):
        from packages.observability.limits import month_start, month_reset
        now = time.time() if now is None else now
        with self.connect() as db:
            self._reap_dead(db)
            budgets = {row['agent']: dict(row) for row in db.execute("SELECT * FROM agent_budget")}
            agents = {}
            for agent in AGENTS:
                summary = self._summary(db, agent, month_start(now))
                summary.update(budget={key: budgets.get(agent, {}).get(key) for key in ('tokens', 'usd')},
                               blocked_reason=self._reason(db, agent, month_start(now)))
                agents[agent] = summary
            runs = [dict(row) for row in db.execute("""SELECT id,agent,task_id,workspace_id,model,kind,started,
                ended,state,tokens,usd,tokens_complete,usd_complete,acknowledged FROM agent_run
                WHERE started>=? ORDER BY started DESC LIMIT 100""", (month_start(now),))]
            tracking_since = db.execute("SELECT value FROM usage_meta WHERE key='tracking_since'").fetchone()[0]
        return dict(agents=agents, runs=runs, period="utc_calendar_month", starts_at=month_start(now),
                    resets_at=month_reset(now), tracking_since=tracking_since)

    def samples(self):
        from packages.observability.limits import ONE_MONTH
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT agent,started,tokens,usd FROM agent_run WHERE started>=?", (time.time() - ONE_MONTH,))]


class UsageRun:
    """One execution attempt's measurements, reserved before the CLI starts."""

    def __init__(self, tracker, agent, **scope):
        self.tracker, self.agent = tracker, agent
        self.store = getattr(tracker, 'accounting', None)
        # Test doubles and old integrations keep their record_tokens interface.
        if not isinstance(self.store, AgentUsage):
            self.store = None
        self.scope = dict(scope)
        self.model = scope.get("model")
        self.id = self.store.start(agent, **scope) if self.store else None
        self.tokens = self.usd = None
        self.complete = False
        self.usd_complete = False
        self._additive_tokens_complete = self._additive_usd_complete = True
        self.result = False
        self.failed = False
        self.finished = False

    def observe(self, event):
        if event.type not in ('usage', 'result'):
            self.failed |= event.type == 'error' or event.is_error
            if getattr(event, "model", None):
                self.model = event.model
            return
        tokens, complete = token_measurement(event.usage)
        if getattr(event, 'usage_complete', None) is not None:
            complete = complete and event.usage_complete
        # Normalized adapter usage describes a run total; result may repeat
        # the usage frame. Cache breakdown is never added to the input total.
        if tokens is not None and (self.tokens is None or tokens >= self.tokens):
            self.tokens, self.complete = tokens, complete
        elif getattr(event, 'usage_complete', None) is False:
            self.complete = False
        if valid_cost(event.cost_usd) and (self.usd is None or event.cost_usd >= self.usd):
            self.usd = float(event.cost_usd)
            self.usd_complete = getattr(event, 'cost_complete', None) is not False
        elif getattr(event, 'cost_complete', None) is False:
            self.usd_complete = False
        if getattr(event, "model", None):
            self.model = event.model
        self.result |= event.type == 'result'
        self.failed |= event.is_error
        self.save()

    def add_usage(self, tokens=None, usd=None, complete=False):
        """Additive measurements across independent requests in one run."""
        if tokens is not None:
            self.tokens = (self.tokens or 0) + tokens
        self._additive_tokens_complete &= tokens is not None and complete
        self.complete = self._additive_tokens_complete
        if valid_cost(usd):
            self.usd = (self.usd or 0.0) + float(usd)
        self._additive_usd_complete &= valid_cost(usd)
        self.usd_complete = self._additive_usd_complete
        self.save()

    def save(self, state="running"):
        if self.store:
            self.store.update(self.id, self.tokens, self.usd, self.complete and self.result,
                              self.usd_complete and self.result, state=state, model=self.model)

    def finish(self, interrupted=False):
        if self.finished:
            return
        self.finished = True
        if interrupted:
            self.result = False
        self.save("interrupted" if interrupted else ("error" if self.failed else "done"))
        if self.tracker is not None:
            if self.store:
                self.tracker._record_window(self.agent, self.tokens or 0, usd=self.usd)
            else:
                self.tracker.record_tokens(self.agent, self.tokens or 0, usd=self.usd)


@contextmanager
def usage_run(tracker, agent, **scope):
    run = UsageRun(tracker, agent, **scope)
    try:
        yield run
    except (asyncio.CancelledError, TimeoutError, KeyboardInterrupt):
        run.finish(interrupted=True)
        raise
    except Exception:
        run.failed = True
        run.finish()
        raise
    else:
        run.finish()


# The context closes the iterator even if its consumer breaks or is cancelled.
# Accounting belongs to an execution attempt, never a websocket subscription.
@asynccontextmanager
async def metered_stream(adapter, prompt, *, tracker=None, agent, session_id=None, **scope):
    with usage_run(tracker, agent, **scope) as measurement:
        async def events():
            async with aclosing(adapter.run_stream(prompt, session_id=session_id)) as frames:
                async for event in frames:
                    measurement.observe(event)
                    yield event
        async with aclosing(events()) as stream:
            yield stream
        # A consumer that breaks out early leaves an unfinished attempt: keep
        # its partial data and mark it interrupted rather than "done".
        if not measurement.result and not measurement.failed:
            measurement.finish(interrupted=True)
