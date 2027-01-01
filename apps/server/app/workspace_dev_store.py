"""Durable settings and activity for the workspace development tools."""
from psycopg.types.json import Jsonb


async def read_settings(pool, workspace_id: str) -> dict:
    async with pool.connection() as conn:
        row = await (await conn.execute(
            "SELECT settings FROM workspace_development WHERE workspace_id = %s",
            (workspace_id,),
        )).fetchone()
    return row[0] if row else {}


async def update_settings(pool, workspace_id: str, patch: dict) -> dict:
    async with pool.connection() as conn:
        row = await (await conn.execute(
            """
            INSERT INTO workspace_development (workspace_id, settings) VALUES (%s, %s)
            ON CONFLICT (workspace_id) DO UPDATE
                SET settings = workspace_development.settings || EXCLUDED.settings
            RETURNING settings
            """, (workspace_id, Jsonb(patch)),
        )).fetchone()
    return row[0]


async def record_activity(pool, workspace_id: str, kind: str, data: dict) -> dict:
    async with pool.connection() as conn:
        row = await (await conn.execute(
            """INSERT INTO workspace_activity (workspace_id, kind, data)
               VALUES (%s, %s, %s) RETURNING id, created_at""",
            (workspace_id, kind, Jsonb(data)),
        )).fetchone()
    return {"id": row[0], "created_at": row[1].isoformat(), "kind": kind, "data": data}


async def recent_activity(pool, workspace_id: str) -> list[dict]:
    async with pool.connection() as conn:
        rows = await (await conn.execute(
            """SELECT id, kind, data, created_at FROM workspace_activity
               WHERE workspace_id = %s ORDER BY id DESC LIMIT 50""",
            (workspace_id,),
        )).fetchall()
    return [{"id": ident, "kind": kind, "data": data, "created_at": stamp.isoformat()}
            for ident, kind, data, stamp in rows]


async def persist_task(pool, thread_id: str, client_id: str, task: dict) -> None:
    payload = {key: task[key] for key in (
        "id", "title", "status", "agent", "model", "workspace_id", "branch",
        "error", "merge", "verification", "commit", "base_commit", "worker_base_commit",
        "execution", "preparation",
        "revision", "progress", "read_only", "needs", "runtime_id",
    ) if key in task}
    async with pool.connection() as conn:
        await conn.execute(
            """INSERT INTO workspace_task_state (thread_id, task_id, client_id, state)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (thread_id, client_id, task_id) DO UPDATE
                   SET state = workspace_task_state.state || EXCLUDED.state, updated_at = now()
               WHERE workspace_task_state.state IS DISTINCT FROM
                     workspace_task_state.state || EXCLUDED.state""",
            (thread_id, task["id"], client_id, Jsonb(payload)),
        )


async def recent_tasks(pool, workspace_id: str) -> list[dict]:
    async with pool.connection() as conn:
        rows = await (await conn.execute(
            """SELECT client_id, state, updated_at, thread_id FROM workspace_task_state
               WHERE thread_id = %s OR thread_id IN (
                   SELECT id FROM workspaces WHERE conversation_of = %s
               )
               ORDER BY updated_at DESC LIMIT 100""",
            (workspace_id, workspace_id),
        )).fetchall()
        projects = await (await conn.execute(
            """SELECT thread_id, state FROM project_orchestration
               WHERE thread_id = %s OR thread_id IN (
                   SELECT id FROM workspaces WHERE conversation_of = %s
               )""", (workspace_id, workspace_id),
        )).fetchall()
    records = {}
    for client_id, state, updated, thread_id in rows:
        task_id = state["id"]
        # Routed assignments have one coordinator identity; plan IDs are local to a prompt.
        key = (thread_id, task_id, None if task_id.startswith("native:routed:") else client_id)
        records.setdefault(key, {
            **state, "client_id": client_id, "updated_at": updated.isoformat(), "thread_id": thread_id,
        })
    # Questions, revision controls, recovery and integration update the
    # coordinator even when no turn is streaming. Overlay that authoritative
    # state without exposing prompts, questions or worker output here.
    for thread_id, project in projects:
        for task in project.get("tasks", {}).values():
            ident = f"native:routed:{task['id']}"
            key = (thread_id, ident, None)
            if key not in records and task["status"] not in ("queued", "running", "waiting"):
                continue
            previous = records.get(key, {})
            route = task.get("route") or {}
            records[key] = {
                **previous,
                **{field: task[field] for field in (
                    "title", "status", "workspace_id", "branch", "error", "commit", "preparation",
                    "execution", "verification", "revision", "progress", "read_only", "needs", "integration_error",
                ) if field in task},
                **{field: route[field] for field in ("agent", "model") if route.get(field)},
                "id": ident, "thread_id": thread_id, "client_id": previous.get("client_id", ""),
            }
    return list(records.values())
