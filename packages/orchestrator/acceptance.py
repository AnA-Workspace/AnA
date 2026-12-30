"""Named acceptance items for a goal, judged from evidence ANA already recorded.

Nothing here runs a command: reading project state must stay free of side
effects. Goal completion runs the goal's own verify command and then asks again.
"""
import re

KINDS = ("tasks", "verify", "manual")
MAX_ITEMS = 20
MAX_DESCRIPTION_CHARS = 300
MAX_EVIDENCE_CHARS = 2000


class GoalIncomplete(ValueError):
    def __init__(self, unmet):
        self.unmet = unmet
        super().__init__("목표를 완료할 수 없습니다.\n" + "\n".join(
            f"- [{entry['id']}] {entry['reason']}" if entry["id"] else f"- {entry['reason']}"
            for entry in unmet))


def parse_items(raw, goal_id, tasks, clean):
    """Validated definitions, without evidence or revision."""
    if len(raw) > MAX_ITEMS:
        raise ValueError(f"완료 조건은 최대 {MAX_ITEMS}개입니다.")
    items = {}
    for entry in raw:
        item_id = entry.get("id")
        if not isinstance(item_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", item_id):
            raise ValueError("완료 조건 id는 영문·숫자·_·- 1~64자여야 합니다.")
        if item_id in items:
            raise ValueError(f"완료 조건 id가 중복됩니다: {item_id}")
        description = entry.get("description")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"완료 조건 설명이 필요합니다: {item_id}")
        if len(description) > MAX_DESCRIPTION_CHARS:
            raise ValueError(f"완료 조건 설명은 최대 {MAX_DESCRIPTION_CHARS}자입니다: {item_id}")
        kind = entry.get("kind")
        if kind not in KINDS:
            raise ValueError(f"완료 조건 kind는 {', '.join(KINDS)} 중 하나여야 합니다: {item_id}")
        task_ids = entry.get("task_ids") or []
        if not isinstance(task_ids, list) or (task_ids and kind != "tasks"):
            raise ValueError(f"task_ids는 tasks 조건에만 목록으로 지정할 수 있습니다: {item_id}")
        for task_id in task_ids:
            if not isinstance(task_id, str) or tasks.get(task_id, {}).get("goal_id") != goal_id:
                raise ValueError(f"이 목표의 작업이 아닙니다: {task_id}")
        items[item_id] = {"id": item_id, "description": clean(description.strip()), "kind": kind,
                          **({"task_ids": task_ids} if task_ids else {})}
    return list(items.values())


def parse_evidence(raw, items, clean):
    kinds = {item["id"]: item["kind"] for item in items}
    evidence = {}
    for entry in raw:
        item_id, text = entry.get("id"), entry.get("evidence")
        if not isinstance(item_id, str) or kinds.get(item_id) != "manual":
            raise ValueError(f"수동 근거는 manual 완료 조건에만 기록할 수 있습니다: {item_id}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"확인한 근거 내용이 필요합니다: {item_id}")
        if len(text) > MAX_EVIDENCE_CHARS:
            raise ValueError(f"근거는 최대 {MAX_EVIDENCE_CHARS}자입니다: {item_id}")
        evidence[item_id] = clean(text.strip())
    return evidence


def definition(item):
    return {key: item[key] for key in ("id", "description", "kind", "task_ids") if key in item}


def task_revisions(state, goal):
    return {task["id"]: task["revision"] for task in state["tasks"].values()
            if task["goal_id"] == goal["id"] and not task.get("parent_task_id")}


def task_snapshot(state, goal):
    """What a goal check ran against. Lists, so it compares equal after a reload."""
    return {task["id"]: [task["revision"], task["status"], task.get("commit", "")]
            for task in state["tasks"].values() if task["goal_id"] == goal["id"] and not task.get("parent_task_id")}


def blockers(state, goal):
    """What stops any goal from finishing, with or without acceptance items."""
    found = []
    if any(task["goal_id"] == goal["id"] and not task.get("parent_task_id") and task["status"] not in ("integrated", "cancelled", "superseded")
           for task in state["tasks"].values()):
        found.append(_unmet("", "goal_tasks_open", "미통합 또는 진행 중인 작업이 있습니다."))
    if any(question["goal_id"] == goal["id"] and question["status"] == "waiting"
           for question in state["questions"].values()):
        found.append(_unmet("", "question_waiting", "답변을 기다리는 워커 질문이 있습니다."))
    return found


def unmet_items(state, goal, clean, *, skip_verify=False):
    found = []
    for item in goal.get("acceptance", []):
        if item["revision"] != goal["revision"]:
            found.append(_unmet(item["id"], "definition_stale",
                                "목표가 변경되었습니다. 완료 조건을 검토해 acceptance로 다시 제출하세요."))
        elif item["kind"] == "tasks":
            found.extend(_check_tasks(state, goal, item, clean))
        elif item["kind"] == "manual":
            found.extend(_check_manual(state, goal, item))
        elif not skip_verify:
            found.extend(_check_verify(state, goal, item))
    return found


def report(state, goal, clean):
    """Machine-readable progress for project_state."""
    if goal["status"] == "done" and "acceptance_check" in goal:
        # Later work may supersede this goal's tasks; that does not undo it.
        return goal["acceptance_check"]
    items = goal.get("acceptance", [])
    unmet = unmet_items(state, goal, clean)
    return {"revision": goal["revision"], "total": len(items), "met": len(items) - len(unmet),
            "unmet": blockers(state, goal) + unmet}


def _unmet(item_id, code, reason, **extra):
    return {"id": item_id, "code": code, "reason": reason, **extra}


def _current_task(state, task):
    """The task of the same goal that took over a superseded one's branch, if any.

    Another goal may resume the branch too, but its result proves nothing here."""
    if task["status"] != "superseded" or not task.get("workspace_id"):
        return task
    return next((other for other in state["tasks"].values()
                 if other.get("workspace_id") == task["workspace_id"] and other["goal_id"] == task["goal_id"]
                 and other["status"] != "superseded"), task)


def _passed(task, checked, clean):
    # Workers record the command stripped and masked; the task keeps it as given.
    return (checked.get("ran") and checked.get("passed")
            and clean(checked.get("command") or "") == clean(task["verify"].strip()))


def _check_tasks(state, goal, item, clean):
    """At most one entry per item, so the report stays small."""
    task_ids = item.get("task_ids") or list(task_revisions(state, goal))
    if not task_ids:
        return [_unmet(item["id"], "no_tasks", "이 조건을 충족할 작업이 아직 없습니다.")]
    for task_id in task_ids:
        task = _current_task(state, state["tasks"][task_id])
        checked = task.get("verification") or {}
        if task["status"] == "cancelled":
            code, reason = "task_cancelled", "필요한 작업이 취소되었습니다. 대체 작업을 task_ids로 지정하세요."
        elif task["status"] == "superseded":
            code, reason = "task_superseded", "이전 요구사항의 작업 결과입니다. 대체 작업을 task_ids로 지정하세요."
        elif task["status"] != "integrated":
            code, reason = "task_not_integrated", f"작업이 아직 통합되지 않았습니다 (상태: {task['status']})."
        elif checked.get("ran") and not checked.get("passed"):
            code, reason = "verification_failed", "작업 검증에 실패했습니다."
        elif (task.get("verify") or "").strip() and not _passed(task, checked, clean):
            code, reason = "verification_missing", "현재 작업 검증 명령을 통과한 기록이 없습니다."
        else:
            continue
        return [_unmet(item["id"], code, reason, task_id=task["id"])]
    return []


def _check_manual(state, goal, item):
    evidence = item.get("evidence")
    if not evidence:
        return [_unmet(item["id"], "evidence_missing", "직접 확인한 근거를 evidence로 기록해야 합니다.")]
    if evidence["revision"] != goal["revision"] or evidence["tasks"] != task_revisions(state, goal):
        return [_unmet(item["id"], "evidence_stale", "근거 기록 후 목표나 작업이 변경되었습니다. 다시 확인해 기록하세요.")]
    return []


def _check_verify(state, goal, item):
    command = (goal.get("verify") or "").strip()
    checked = goal.get("verification") or {}
    if not command:
        code, reason = "verify_not_configured", "목표 검증 명령(verify)이 설정되지 않았습니다."
    elif (checked.get("command") != command or checked.get("revision") != goal["revision"]
          or checked.get("tasks") != task_snapshot(state, goal)):
        code, reason = "verification_missing", "현재 목표의 검증 기록이 없습니다. 완료 요청 시 실행됩니다."
    elif not checked.get("ran") or not checked.get("passed"):
        code, reason = "verification_failed", "목표 완료 검증에 실패했습니다."
    else:
        return []
    return [_unmet(item["id"], code, reason)]
