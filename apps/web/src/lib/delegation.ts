import type { SubagentTask } from "@/hooks/useChatSocket";
import type { TaskState } from "@/lib/development";
import { isOlderTaskUpdate } from "./task-progress.ts";

const PHASE_LABEL: Record<string, string> = {
  queued: "실행 대기", dependency_wait: "선행 작업 대기", preparing: "작업 공간 준비 중",
  running: "실행 중", awaiting_input: "입력 대기", verifying: "검증 중",
  revising: "요구사항 반영 중", preparing_integration: "통합 준비 중", ready: "통합 준비 완료",
};
const STATUS_LABEL: Record<string, string> = {
  queued: "실행 대기", waiting: "입력 대기", running: "실행 중", done: "완료", integrated: "통합 완료",
  error: "실패", timeout: "시간 초과", blocked: "선행 작업 차단", cancelled: "취소됨",
  interrupted: "중단됨", superseded: "이전 요구사항", unknown: "상태 확인 중",
};
const MERGE_FAILED = new Set(["conflict", "failed", "dirty", "moved"]);
const STOPPED_BY_USER = /^(작업이 취소|하위 작업이 중지|사용자가 중지)/;
const ACTIVE = new Set(["queued", "waiting", "running"]);
const ACTIVE_PHASES = new Set(["queued", "dependency_wait", "preparing", "running", "awaiting_input", "verifying", "revising", "preparing_integration"]);

export type DelegationKind = "running" | "queued" | "waiting" | "failed" | "review" | "cancelled" | "interrupted" | "done" | "unknown";

export type PlanTaskRef = { task: SubagentTask; turnId?: number };

export type DelegationItem = {
  id: string;
  title: string;
  status: string;
  kind: DelegationKind;
  statusLabel: string;
  detail: string;
  /** Why it needs attention, when the record says. */
  note?: string;
  commit?: string;
  verification?: string;
  color: string;
  branch?: string;
  workspaceId?: string;
  /** False for a merged or empty branch (it is gone, so opening it would be a
   *  dead link) and for a task with nowhere to open. */
  openable: boolean;
  plan?: PlanTaskRef;
};

export type Delegation = {
  items: DelegationItem[];
  running: number;
  queued: number;
  waiting: number;
  done: number;
  total: number;
  /** Stopped with an error, failed its check, or could not be merged. */
  failed: number;
  /** Finished fine; only the branch merge is left. */
  review: number;
  cancelled: number;
  interrupted: number;
};

/** Join live/replayed cards and durable coordinator state by task id. Deleted
 * branch work stays hidden; branchless and pre-checkout assignments stay visible. */
export function buildDelegation({ live, finished, durable, visibleWorkspaceIds }: {
  live: PlanTaskRef[];
  finished: PlanTaskRef[];
  durable: TaskState[];
  visibleWorkspaceIds: readonly string[];
}): Delegation {
  const visible = new Set(visibleWorkspaceIds);
  const liveIds = new Set(live.map((ref) => ref.task.id));
  const plans = new Map<string, PlanTaskRef>();
  for (const ref of [...finished, ...live]) {
    const previous = plans.get(ref.task.id);
    if (!previous || !isOlderTaskUpdate(previous.task, ref.task)) plans.set(ref.task.id, ref);
  }
  const records = new Map<string, TaskState>();
  // The endpoint returns newest first for legacy rows without sequence metadata.
  for (const task of durable) if (!records.has(task.id)) records.set(task.id, task);

  const items: DelegationItem[] = [];
  for (const id of new Set([...records.keys(), ...plans.keys()])) {
    const record = records.get(id);
    const plan = plans.get(id);
    const task = record && plan
      ? isOlderTaskUpdate(record, plan.task) ? record : isOlderTaskUpdate(plan.task, record) ? plan.task : liveIds.has(id) ? plan.task : record
      : record ?? plan?.task;
    if (!task || task.status === "superseded") continue;
    // A saved CLI card can say done before the assignment's check finishes.
    // Its versioned coordinator phase is the evidence for relay completion.
    const status = task.status === "done" && task.progress && ACTIVE_PHASES.has(task.progress.phase)
      ? task.progress.phase === "awaiting_input" ? "waiting"
        : task.progress.phase === "queued" || task.progress.phase === "dependency_wait" ? "queued" : "running" : task.status;
    const workspaceId = record?.workspace_id ?? plan?.task.workspace_id ?? undefined;
    const merge = record?.merge;
    const mergeStatus = merge?.status ?? (merge?.empty ? "empty" : merge?.merged ? "merged" : "");
    const retired = mergeStatus === "merged" || mergeStatus === "empty";
    if (retired || (workspaceId && !visible.has(workspaceId))) continue;
    if (!workspaceId && !plan && !task.read_only && !task.progress) continue;
    const active = ACTIVE.has(status);
    const check = task.verification;
    const checkFailed = Boolean(check) && (check?.failed === true || check?.status === "failed" || check?.status === "error"
      || (check?.exit_code != null && check.exit_code !== 0) || (check?.passed === false && check?.ran !== false));
    const error = task.error;
    const cancelled = status === "cancelled" || (status === "error" && STOPPED_BY_USER.test(error ?? ""));
    const waiting = status === "waiting" || (active && task.progress?.phase === "awaiting_input");
    const ready = status === "done" && Boolean(workspaceId) && !task.read_only;
    const mergeFailed = !active && (MERGE_FAILED.has(mergeStatus) || Boolean(task.integration_error));
    const kind: DelegationKind = status === "interrupted" ? "interrupted" : cancelled ? "cancelled" : waiting ? "waiting"
      : status === "queued" ? "queued" : status === "running" ? "running"
      : status === "error" || status === "timeout" || status === "blocked" || checkFailed || mergeFailed ? "failed"
      : ready ? "review" : status === "done" || status === "integrated" ? "done" : "unknown";
    const phase = task.progress?.phase;
    const label = cancelled ? STATUS_LABEL[status === "error" ? "cancelled" : status]
      : active ? PHASE_LABEL[phase ?? ""] ?? STATUS_LABEL[status]
      : status === "integrated" && task.read_only ? "조사 완료"
      : kind === "failed" && status === "done" ? checkFailed ? "검증 실패" : "통합 실패"
      : ready ? task.preparation?.status === "ready" || task.preparation?.status === "empty" ? "통합 준비 완료" : "완료 · 통합 대기"
      : STATUS_LABEL[status] ?? STATUS_LABEL.unknown;
    const branch = record?.branch ?? plan?.task.branch ?? undefined;
    const agent = [task.agent ?? plan?.task.agent, task.model ?? plan?.task.model].filter(Boolean).join("/");
    const revision = task.revision && task.revision > 1 ? `요구사항 v${task.revision}` : undefined;
    const retry = task.progress?.attempt && task.progress.attempt > 1 ? `검증 재시도 ${task.progress.attempt - 1}` : undefined;
    const verification = check ? check.ran === false ? `검증 미실행${check.reason ? ` · ${check.reason}` : ""}`
      : `검증 ${check.passed === true ? "통과" : checkFailed ? "실패" : "결과 확인 필요"}${check.command ? ` · ${check.command}` : ""}` : undefined;
    items.push({
      id, title: task.title || plan?.task.title || id, status, kind, statusLabel: label,
      detail: [label, revision, retry, task.read_only ? "읽기 전용" : undefined, agent, branch].filter(Boolean).join(" · "),
      note: active ? [revision, retry].filter(Boolean).join(" · ") || undefined
        : task.integration_error || merge?.detail || merge?.reason || task.preparation?.detail || error || undefined,
      commit: (task.commit || merge?.commit)?.slice(0, 12),
      verification: active ? undefined : verification,
      color: kind === "failed" ? "var(--destructive)" : kind === "running" ? "var(--primary)" : "var(--muted-foreground)",
      branch, workspaceId, openable: Boolean(plan || workspaceId), plan,
    });
  }
  const order: DelegationKind[] = ["waiting", "running", "queued", "failed", "review", "cancelled", "interrupted", "done", "unknown"];
  items.sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
  const count = (kind: DelegationKind) => items.filter((item) => item.kind === kind).length;
  return {
    items, running: count("running"), queued: count("queued"), waiting: count("waiting"),
    done: count("done") + count("review"), total: items.length,
    failed: count("failed"), review: count("review"), cancelled: count("cancelled"), interrupted: count("interrupted"),
  };
}
