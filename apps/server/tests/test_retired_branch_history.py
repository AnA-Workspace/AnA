"""Lead transcript must not show conversations retired from delegated branches.

`finish_delegated_branch` (packages/orchestrator/branch_store.py:404) moves a
branch's turns under the parent thread id and marks them with
`meta.delegated_branch`. They stay for memory, auditing and usage totals, but
the browser redraws the lead chat from `/threads/{id}/turns` (and on every
reconnect / "이전 대화 더 보기"), so those queries have to exclude marked rows
*before* applying the page limit — otherwise retired turns crowd out visible
ones or create empty pages.

These tests use an in-memory SQLite table and a small async pool shim that
translates the handful of PostgreSQL expressions the history call path emits.
No Docker, live database or service is involved; the SQL predicates themselves
still run against real rows."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from apps.server.app import main
from packages.memory import conversation
from packages.memory.rag import thread_history, thread_turn, thread_totals


@dataclass(frozen=True)
class SeedTurn:
    prompt: str
    response: str = "answer"
    agent: str = "claude"
    cost_usd: float = 0.01
    meta: dict | None = None


class _Cursor:
    def __init__(self, rows):
        self._rows = list(rows)
        self._index = 0

    async def fetchall(self):
        return self._rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._index >= len(self._rows):
            raise StopAsyncIteration
        row = self._rows[self._index]
        self._index += 1
        return row


class _Connection:
    def __init__(self, db):
        self.db = db
        db.create_function("REGEXP", 2, self._regexp)
        db.create_function("left", 2, lambda text, n: (text or "")[:n])
        db.create_function("right", 2, lambda text, n: (text or "")[-n:] if n else "")

    @staticmethod
    def _regexp(pattern, value):
        return value is not None and bool(re.search(pattern, str(value)))

    @staticmethod
    def _translate(query: str) -> str:
        # PostgreSQL E'...' escape literals carry real newlines, which SQLite
        # does not interpret inside ordinary single-quoted strings.
        q = re.sub(
            r"E'((?:[^'\\]|\\.)*)'",
            lambda m: "'" + m.group(1).replace("\\n", "\n").replace("'", "''") + "'",
            query,
        )
        q = re.sub(r"::(?:bigint|text|jsonb|vector)", "", q)
        q = re.sub(r"meta->>'([^']+)'", r"json_extract(meta, '$.\1')", q)
        q = re.sub(r"meta->'([^']+)'", r"json_extract(meta, '$.\1')", q)
        q = re.sub(r"meta \? '([^']+)'", r"json_extract(meta, '$.\1') IS NOT NULL", q)
        q = re.sub(r"~ '([^']+)'", r"REGEXP '\1'", q)
        return q.replace("%s", "?")

    async def execute(self, query, params=()):
        cursor = self.db.execute(self._translate(query), params)
        columns = [col[0] for col in (cursor.description or ())]
        time_idx = columns.index("created_at") if "created_at" in columns else None
        json_indices = [
            i for i, col in enumerate(columns)
            if col == "meta" or col.startswith("json_extract(meta")
        ]
        rows = []
        for raw in cursor.fetchall():
            values = list(raw)
            if time_idx is not None and isinstance(values[time_idx], str):
                values[time_idx] = datetime.fromisoformat(values[time_idx])
            for i in json_indices:
                if isinstance(values[i], str):
                    values[i] = json.loads(values[i])
            rows.append(tuple(values))
        return _Cursor(rows)

    def cursor(self, *, name=None):
        return _CursorHandle(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.db.commit()


class _CursorHandle:
    def __init__(self, conn):
        self.conn = conn
        self._cursor = None

    async def __aenter__(self):
        self._cursor = _Cursor([])
        return self

    async def __aexit__(self, *_):
        self._cursor = None

    async def execute(self, query, params=()):
        self._cursor = await self.conn.execute(query, params)
        return self._cursor

    def __aiter__(self):
        return self._cursor


class _SqlitePool:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            """CREATE TABLE turns (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   thread_id TEXT,
                   session_id TEXT,
                   prompt TEXT,
                   response TEXT,
                   agent TEXT,
                   cost_usd REAL,
                   created_at TEXT,
                   meta TEXT
               )"""
        )
        self.db.execute(
            """CREATE TABLE audit_events (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   created_at TEXT,
                   thread_id TEXT,
                   agent TEXT,
                   tool_name TEXT,
                   tool_input TEXT,
                   rule_id TEXT,
                   category TEXT,
                   verdict TEXT,
                   decided_by TEXT,
                   reason TEXT,
                   tool_use_id TEXT
               )"""
        )

    def connection(self):
        return _Connection(self.db)

    def seed(self, thread_id: str, rows: list[SeedTurn]) -> list[int]:
        ids = []
        for offset, turn in enumerate(rows):
            stamp = datetime(2026, 1, 1, 0, 0, offset, tzinfo=timezone.utc).isoformat()
            cur = self.db.execute(
                """INSERT INTO turns (thread_id, session_id, prompt, response, agent,
                                      cost_usd, created_at, meta)
                   VALUES (?, 'sid', ?, ?, ?, ?, ?, ?)""",
                (thread_id, turn.prompt, turn.response, turn.agent, turn.cost_usd,
                 stamp, json.dumps(turn.meta) if turn.meta is not None else None),
            )
            ids.append(cur.lastrowid)
        self.db.commit()
        return ids

    def row_count(self, thread_id: str) -> int:
        return self.db.execute(
            "SELECT count(*) FROM turns WHERE thread_id = ?", (thread_id,)
        ).fetchone()[0]

    def close(self):
        self.db.close()


@pytest.fixture
def pool():
    pool = _SqlitePool()
    yield pool
    pool.close()


def _mixed_turns() -> list[SeedTurn]:
    """Interleave ordinary lead turns, internal aggregation and retired branch
    turns with the exact marker branch_store.py writes."""
    return [
        SeedTurn("lead 0", meta={"tokens": 7}),
        SeedTurn("retired a", meta={"delegated_branch": "lead--w1"}),
        SeedTurn("retired b", meta={"delegated_branch": "lead--w2", "internal_turn": True}),
        SeedTurn("lead 1", meta=None),
        SeedTurn("lead 2", meta={"client_id": "c2", "tokens": 11}),
        SeedTurn("retired c", meta={"delegated_branch": "lead--w3", "blocks": [{"kind": "text"}]}),
        SeedTurn("internal summary", meta={"internal_turn": True}),
        SeedTurn("retired d", meta={"delegated_branch": "lead--w4"}),
        SeedTurn("lead 3", meta={"client_id": "c3"}),
        SeedTurn("retired e", meta={"delegated_branch": "lead--w5"}),
    ]


def _endpoint_request(pool):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool)))


@pytest.mark.asyncio
async def test_thread_history_excludes_retired_turns_before_limit(pool):
    pool.seed("lead", _mixed_turns())

    turns = await thread_history(pool, thread_id="lead", limit=3)

    # The last three *visible* turns, not the last three stored rows — retired
    # turns on either side of them must not crowd the page out.
    assert [t["prompt"] for t in turns] == ["lead 2", "internal summary", "lead 3"]
    assert [t["meta"] for t in turns] == [
        {"client_id": "c2", "tokens": 11},
        {"internal_turn": True},
        {"client_id": "c3"},
    ]
    # Nothing was deleted or rewritten to make them disappear.
    assert pool.row_count("lead") == len(_mixed_turns())


@pytest.mark.asyncio
async def test_pagination_walks_past_blocks_of_retired_turns(pool):
    rows = [
        SeedTurn("V0"),
        SeedTurn("R1", meta={"delegated_branch": "b1"}),
        SeedTurn("R2", meta={"delegated_branch": "b2"}),
        SeedTurn("V1"),
        SeedTurn("V2"),
        SeedTurn("R3", meta={"delegated_branch": "b3"}),
        SeedTurn("R4", meta={"delegated_branch": "b4"}),
        SeedTurn("R5", meta={"delegated_branch": "b5"}),
        SeedTurn("V3"),
        SeedTurn("V4"),
        SeedTurn("R6", meta={"delegated_branch": "b6"}),
        SeedTurn("V5"),
    ]
    pool.seed("long-lead", rows)

    collected_pages = []
    before_id = None
    while True:
        page = await thread_history(pool, thread_id="long-lead", limit=2, before_id=before_id)
        if not page:
            break
        assert len(page) <= 2
        collected_pages.append([t["prompt"] for t in page])
        if len(page) < 2:
            break
        before_id = page[0]["id"]

    # All visible turns arrive before the cursor runs out: no retired-only gap
    # causes an early empty page (or leaves a visible turn stranded above one).
    # Pages walk from newest to oldest, while each page is itself oldest-first.
    assert [prompt for page in reversed(collected_pages) for prompt in page] == [
        "V0", "V1", "V2", "V3", "V4", "V5"
    ]
    assert len(collected_pages) == 3


@pytest.mark.asyncio
async def test_endpoint_history_and_detail_exclude_retired_turns(pool):
    rows = _mixed_turns()
    ids = pool.seed("lead", rows)
    retired_id = ids[1]
    visible_id = ids[0]
    request = _endpoint_request(pool)

    collected_pages = []
    before = None
    while True:
        body = await main.thread_turns(request, "lead", limit=2, before=before)
        assert body["turns"], "empty page during reconnect paging"
        collected_pages.append([turn["prompt"] for turn in body["turns"]])
        if not body["has_more"]:
            break
        before = body["oldest_id"]

    assert [prompt for page in reversed(collected_pages) for prompt in page] == [
        "lead 0", "lead 1", "lead 2", "internal summary", "lead 3"
    ]
    assert len(collected_pages) == 3
    # Usage totals and turn_count describe the whole stored thread, not just
    # the visible transcript; they still include the retired rows.
    assert body["turn_count"] == len(rows)
    assert body["totals"]["cost_usd"] == pytest.approx(0.01 * len(rows))

    # One turn's detail view (used to expand a collapsed tool card) must not
    # resurrect a retired branch turn either.
    assert await thread_turn(pool, thread_id="lead", turn_id=retired_id) is None
    with pytest.raises(HTTPException) as exc:
        await main.thread_turn_detail(request, "lead", retired_id)
    assert exc.value.status_code == 404
    detail = await main.thread_turn_detail(request, "lead", visible_id)
    assert detail["turn"]["prompt"] == "lead 0"


@pytest.mark.asyncio
async def test_existing_retirement_markers_stay_hidden_without_losing_stored_data(pool):
    """Reproduces branch_store.py:404's UPDATE for records retired before this
    fix, then checks transcript, memory context and usage."""
    lead = [SeedTurn("project prompt", meta={"tokens": 3})]
    worker = [
        SeedTurn("worker prompt", meta={"internal_turn": True, "client_id": "w1"}),
        SeedTurn("worker answer", meta=None),
    ]
    pool.seed("proj", lead)
    pool.seed("proj--w1", worker)

    # Same statement as branch_store.py:404-409, with SQLite's json_patch in
    # place of PostgreSQL's jsonb object concatenation.
    pool.db.execute(
        """UPDATE turns SET thread_id = ?,
                  meta = json_patch(coalesce(meta, '{}'), json_object('delegated_branch', ?))
           WHERE thread_id = ?""",
        ("proj", "proj--w1", "proj--w1"),
    )
    pool.db.commit()

    assert [t["prompt"] for t in await thread_history(pool, thread_id="proj")] == ["project prompt"]
    assert await thread_history(pool, thread_id="proj--w1") == []
    assert pool.row_count("proj") == 3
    stored = pool.db.execute(
        "SELECT prompt, meta FROM turns WHERE thread_id = ? ORDER BY id", ("proj",)
    ).fetchall()
    assert json.loads(stored[1]["meta"]) == {
        "internal_turn": True, "client_id": "w1", "delegated_branch": "proj--w1"
    }
    assert json.loads(stored[2]["meta"]) == {"delegated_branch": "proj--w1"}
    assert (await thread_totals(pool, thread_id="proj"))["turn_count"] == 3
    # Agent memory still reads the retained rows; only the transcript hides them.
    context = await conversation.load_conversation_context(pool, "proj")
    assert [turn_id for turn_id, _, _ in context.recent] == [1, 2, 3]
