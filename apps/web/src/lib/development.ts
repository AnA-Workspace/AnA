import { api, ApiError } from "@/lib/api";
import type { TaskProgressMetadata } from "@/lib/task-progress";

export type TaskState = TaskProgressMetadata & {
  id: string; client_id: string; thread_id: string; title: string; status: string;
  agent?: string; model?: string; branch?: string; workspace_id?: string; error?: string;
  merge?: { status?: string; merged?: boolean; empty?: boolean; commit?: string; detail?: string; reason?: string };
};
export type PendingRequest = { id: string; thread_id: string; workspace: string; kind: "approval" | "question" };

export function dev<T>(id: string, suffix = "", options?: RequestInit) {
  return api<T>(`/workspaces/${encodeURIComponent(id)}/development${suffix}`, options);
}

export function devWrite<T>(id: string, suffix: string, body: object, method = "POST") {
  return dev<T>(id, suffix, {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function pullErrorMessage(cause: unknown) {
  return cause instanceof ApiError && cause.detail ? cause.detail : String(cause);
}

export function pendingRequests(signal?: AbortSignal) {
  return api<{ requests: PendingRequest[] }>("/development/pending", { signal });
}
