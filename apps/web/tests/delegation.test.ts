import assert from "node:assert/strict";
import { test } from "node:test";
import { buildDelegation } from "../src/lib/delegation.ts";
import { isOlderTaskUpdate, mergeTaskSnapshot } from "../src/lib/task-progress.ts";
import type { TaskState } from "../src/lib/development";
import type { SubagentTask } from "../src/hooks/useChatSocket";

const row = (status: string, extra: Partial<TaskState> = {}): TaskState => ({
  id: "native:routed:one", title: "작업", status, thread_id: "project", client_id: "turn",
  agent: "codex", revision: 1, ...extra,
});
const snapshot = (status: SubagentTask["status"], phase: string, sequence = 1, revision = 1): SubagentTask => ({
  id: "native:routed:one", title: "작업", agent: "codex", status, revision, progress: { phase, sequence, attempt: 1 },
});
const build = (durable: TaskState[], live: SubagentTask[] = [], finished: SubagentTask[] = []) => buildDelegation({
  durable, live: live.map((task) => ({ task })), finished: finished.map((task) => ({ task, turnId: 7 })), visibleWorkspaceIds: ["branch"],
});

test("all supported live phases are explicit, including pre-checkout and branchless work", () => {
  const phases = {
    queued: "실행 대기", dependency_wait: "선행 작업 대기", preparing: "작업 공간 준비 중",
    running: "실행 중", awaiting_input: "입력 대기", verifying: "검증 중",
    preparing_integration: "통합 준비 중", revising: "요구사항 반영 중",
  };
  for (const [phase, label] of Object.entries(phases)) {
    const status = phase === "queued" || phase === "dependency_wait" ? "queued" : phase === "awaiting_input" ? "waiting" : "running";
    const result = build([], [snapshot(status, phase)]);
    assert.equal(result.items[0].statusLabel, label);
    assert.equal(result.items[0].openable, true);
    assert.equal(result.failed, 0);
    assert.equal(result.waiting, phase === "awaiting_input" ? 1 : 0);
  }
});

test("retries ignore prior failed check until final failure and show revision", () => {
  const task = row("running", { workspace_id: "branch", revision: 3, progress: { phase: "verifying", sequence: 9, attempt: 2 },
    verification: { ran: true, passed: false, command: "check" } });
  const result = build([task]);
  assert.equal(result.failed, 0);
  assert.equal(result.items[0].statusLabel, "검증 중");
  assert.match(result.items[0].detail, /요구사항 v3 · 검증 재시도 1/);
  assert.equal(result.items[0].verification, undefined);
  assert.equal(build([{ ...task, status: "done", progress: { ...task.progress!, phase: "done" } }]).items[0].statusLabel, "검증 실패");
});

test("ready, legacy merge wait, integration, read-only completion and failure stay distinct", () => {
  assert.equal(build([row("done", { workspace_id: "branch", preparation: { status: "ready" } })]).items[0].statusLabel, "통합 준비 완료");
  assert.equal(build([row("done", { workspace_id: "branch" })]).items[0].statusLabel, "완료 · 통합 대기");
  assert.equal(build([row("integrated", { workspace_id: "branch" })]).items[0].statusLabel, "통합 완료");
  const readonly = build([row("integrated", { read_only: true })]);
  assert.equal(readonly.items[0].statusLabel, "조사 완료");
  assert.equal(readonly.items[0].openable, false);
  assert.equal(readonly.review, 0);
  assert.equal(build([row("done", { workspace_id: "branch", integration_error: "conflict" })]).items[0].statusLabel, "통합 실패");
  assert.equal(build([row("error", { read_only: true, error: "작업이 취소되었습니다." })]).cancelled, 1);
  assert.equal(build([row("interrupted", { read_only: true })]).items[0].statusLabel, "중단됨");
  assert.equal(build([row("blocked", { workspace_id: "branch" })]).items[0].statusLabel, "선행 작업 차단");
});

test("removed/retired branch rows and superseded assignments stay hidden", () => {
  for (const task of [row("done", { workspace_id: "removed" }), row("done", { workspace_id: "branch", merge: { status: "merged" } }),
    row("superseded", { read_only: true })]) assert.equal(build([task]).total, 0);
  // Whole-turn verification rows are not delegated workers.
  assert.equal(build([row("done", { id: "verification" })]).total, 0);
});

test("reconnect restores newest durable phase over old replay and history", () => {
  const current = row("waiting", { progress: { phase: "awaiting_input", sequence: 5, attempt: 1 }, revision: 2, read_only: true });
  const stale = snapshot("running", "running", 20, 1);
  const reconnect = build([current], [stale], [snapshot("done", "done", 21, 1)]);
  assert.equal(reconnect.items[0].statusLabel, "입력 대기");
  assert.equal(reconnect.waiting, 1);
  assert.equal(build([current], [snapshot("running", "verifying", 6, 2)]).items[0].statusLabel, "검증 중");
  assert.equal(build([row("integrated", { read_only: true, revision: 2, progress: { phase: "ready", sequence: 6 } })],
    [snapshot("running", "running", 6, 2)]).items[0].statusLabel, "조사 완료");
  assert.equal(build([], [], [snapshot("done", "verifying", 6, 2)]).items[0].statusLabel, "검증 중");
});

test("socket merge rejects stale revision/sequence and retains streamed content", () => {
  const current = snapshot("running", "verifying", 5, 2);
  assert.equal(mergeTaskSnapshot(current, snapshot("done", "done", 9, 1)), current);
  assert.equal(mergeTaskSnapshot(current, snapshot("running", "running", 4, 2)), current);
  const next = mergeTaskSnapshot(current, snapshot("running", "running", 6, 2));
  assert.equal(next.progress?.phase, "running");
  assert.equal(isOlderTaskUpdate(snapshot("done", "ready", 7, 2), snapshot("running", "running", 7, 2)), true);
  assert.equal(isOlderTaskUpdate(snapshot("done", "ready", 7, 2), snapshot("running", "revising", 8, 3)), false);
  const streamed = { ...current, blocks: [{ kind: "text" as const, text: "worker output" }] };
  assert.deepEqual(mergeTaskSnapshot(streamed, { ...next, blocks: [] }).blocks, streamed.blocks);
});

test("legacy snapshots keep known status without inventing verification", () => {
  const result = build([row("running", { workspace_id: "branch", revision: undefined })]);
  assert.equal(result.items[0].statusLabel, "실행 중");
  assert.equal(result.items[0].verification, undefined);
  assert.equal(build([row("done", { workspace_id: "branch", verification: { ran: false, passed: false, reason: "blocked" } })]).items[0].verification, "검증 미실행 · blocked");
  assert.equal(build([row("future-state", { workspace_id: "branch" })]).items[0].statusLabel, "상태 확인 중");
  // The legacy planner can name a later turn's task t1 again.
  const legacy = { id: "t1", title: "new run", agent: "codex", workspace_id: "branch" };
  assert.equal(build([row("done", { id: "t1", revision: undefined, workspace_id: "branch" })],
    [{ ...legacy, status: "running" }], [{ ...legacy, status: "done" }]).items[0].statusLabel, "실행 중");
});
