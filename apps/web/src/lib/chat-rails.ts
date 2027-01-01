import type { ChatMessage, PlanState, SubagentTask } from "@/hooks/useChatSocket";
import type { TaskState } from "@/lib/development";
import { isOlderTaskUpdate, type TaskProgressMetadata } from "./task-progress.ts";

/** One real thing the user said, tied to its position in the transcript.
 *  Keyed by index rather than text so identical prompts stay distinct. */
export type PromptEntry = { index: number; message: ChatMessage };

/** Only the person's own utterances: internal system turns and worker-result
 *  aggregation are never part of "what I said". Delegated branch turns are
 *  removed upstream, before they reach `messages`. */
export function collectPromptIndex(messages: readonly ChatMessage[]): PromptEntry[] {
  const result: PromptEntry[] = [];
  for (let index = 0; index < messages.length; index++) {
    const message = messages[index];
    if (message.role !== "user" || message.internal) continue;
    result.push({ index, message });
  }
  return result;
}

export type ChecklistStatus = "pending" | "running" | "completed" | "failed" | "cancelled";

export type ChecklistItem = {
  id: string;
  title: string;
  status: ChecklistStatus;
  label: string;
};

type TaskRecord = TaskProgressMetadata & Pick<TaskState, "title" | "status" | "error" | "merge">;

const PHASE_LABEL: Record<string, string> = {
  queued: "실행 대기",
  dependency_wait: "선행 작업 대기",
  preparing: "작업 공간 준비 중",
  running: "실행 중",
  awaiting_input: "입력 대기",
  verifying: "검증 중",
  revising: "요구사항 반영 중",
  preparing_integration: "통합 준비 중",
  ready: "통합 준비 완료",
};
const STATUS_LABEL: Record<string, string> = {
  queued: "실행 대기",
  waiting: "입력 대기",
  running: "실행 중",
  done: "완료",
  integrated: "통합 완료",
  error: "실패",
  timeout: "시간 초과",
  blocked: "선행 작업 차단",
  cancelled: "취소됨",
  interrupted: "중단됨",
};
const PENDING_PHASES = new Set(["queued", "dependency_wait", "awaiting_input"]);
const ACTIVE_PHASES = new Set(["preparing", "running", "verifying", "revising", "preparing_integration"]);
const MERGE_FAILED = new Set(["conflict", "failed", "dirty", "moved"]);
const STOPPED_BY_USER = /^(작업이 취소|하위 작업이 중지|사용자가 중지)/;

function verificationFailed(task: TaskRecord): boolean {
  const check = task.verification;
  return Boolean(check) && (
    check?.failed === true
    || check?.status === "failed"
    || check?.status === "error"
    || (check?.exit_code != null && check.exit_code !== 0)
    || (check?.passed === false && check?.ran !== false)
  );
}

/** Checklist states from the task record; superseded entries are omitted. */
function classify(task: TaskRecord): { status: ChecklistStatus; label: string } | null {
  if (task.status === "superseded") return null;
  const phase = task.progress?.phase;
  const mergeStatus = task.merge?.status;
  if (task.status === "cancelled" || task.status === "interrupted"
    || (task.status === "error" && STOPPED_BY_USER.test(task.error ?? ""))) {
    return { status: "cancelled", label: task.status === "interrupted" ? "중단됨" : "취소됨" };
  }
  if (task.status === "error" || task.status === "timeout" || task.status === "blocked") {
    return { status: "failed", label: STATUS_LABEL[task.status] ?? "실패" };
  }
  // A worker can report completion before its coordinator finishes verification.
  if (task.status !== "integrated" && phase) {
    if (PENDING_PHASES.has(phase)) return { status: "pending", label: PHASE_LABEL[phase] };
    if (ACTIVE_PHASES.has(phase)) return { status: "running", label: PHASE_LABEL[phase] };
  }
  if (task.status === "done" || task.status === "integrated") {
    const checkFailed = verificationFailed(task);
    if (checkFailed || MERGE_FAILED.has(mergeStatus ?? "") || task.integration_error) {
      return {
        status: "failed",
        label: checkFailed ? "검증 실패" : "통합 실패",
      };
    }
    return {
      status: "completed",
      label: task.status === "integrated" && task.read_only ? "조사 완료"
        : task.status === "done" && phase === "ready" ? PHASE_LABEL.ready : STATUS_LABEL[task.status],
    };
  }
  return { status: task.status === "running" ? "running" : "pending", label: STATUS_LABEL[task.status] ?? "상태 확인 중" };
}

/** The tasks of the current turn only, joining the live plan, the finished plan
 *  carried by the transcript, and durable coordinator rows. Older turns' plans
 *  and coordinator rows for other prompts never leak into this checklist. */
export function collectTaskChecklist({
  plan,
  messages,
  taskStates,
}: {
  plan: PlanState | null;
  messages: readonly ChatMessage[];
  taskStates: readonly TaskState[];
}): ChecklistItem[] {
  const lastPrompt = messages.findLastIndex((message) => message.role === "user" && !message.internal);
  if (lastPrompt < 0) return [];
  const promptId = messages[lastPrompt].clientId;
  const nextTurn = messages.findIndex((message, index) => index > lastPrompt && message.role === "user");
  const live = nextTurn === -1 ? plan : null;
  const finished = messages.slice(lastPrompt + 1, nextTurn === -1 ? undefined : nextTurn)
    .findLast((message) => message.plan?.tasks.length)?.plan;
  const currentTasks: SubagentTask[] = live?.tasks ?? finished?.tasks ?? [];

  const byId = new Map<string, TaskRecord>();
  const awaitingStart = new Set<string>();
  for (const task of currentTasks) {
    // The socket's plan handler initializes newly planned tasks as running.
    // Plain plan entries have dependencies but no worker data yet. The
    // supervisor's first running update includes output and usage fields.
    const planned = live && task.status === "running" && task.needs && !task.progress
      && task.startedAt == null && task.output == null && task.cost_usd == null
      && !task.workspace_id && !task.tools?.length && !task.blocks?.length;
    if (planned) awaitingStart.add(task.id);
    byId.set(task.id, planned ? { ...task, status: "queued" } : task);
  }

  for (const task of taskStates) {
    const known = byId.get(task.id);
    // Legacy planners reuse task IDs across turns. A coordinator row without
    // a prompt ID may only enrich a known task, never introduce a new one.
    if (task.client_id ? task.client_id !== promptId : !known) continue;
    if (known && isOlderTaskUpdate(known, task)) continue;
    // Unversioned HTTP snapshots can trail the open socket. Keep its status
    // on a tie, but still use durable details when both report the same state.
    if (live && known && !awaitingStart.has(task.id) && known.status !== task.status
      && !isOlderTaskUpdate(task, known)) continue;
    byId.set(task.id, { ...known, ...task, title: task.title || known?.title || task.id });
  }

  const items: ChecklistItem[] = [];
  for (const [id, task] of byId) {
    const state = classify(task);
    if (!state) continue;
    items.push({ id, title: task.title || id, ...state });
  }
  return items;
}
