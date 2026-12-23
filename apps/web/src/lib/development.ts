import { api, ApiError } from "@/lib/api";

export type DevPanel = "changes" | "run" | "links" | "terminal" | "activity";
export const developmentHref = (id: string, panel: DevPanel) =>
  `/development/${encodeURIComponent(id)}/${panel}`;

export type Command = { name: string; command: string; port: number | null };
export type DevSettings = { preview?: string; issue?: number | null; pull?: number | null; commands?: Command[] };
export type GitChange = { path: string; index: string; working: string };
export type ChangeMode = "working" | "base" | "staged";
export type CheckoutOptions = {
  branch: string | null;
  refs: { ref: string; name: string; commit: string }[];
  worktrees: { path: string; commit: string; branch: string }[];
};
export type TaskState = {
  id: string; client_id: string; thread_id: string; title: string; status: string;
  agent?: string; branch?: string; workspace_id?: string; error?: string;
  merge?: { status?: string; merged?: boolean; empty?: boolean; commit?: string; detail?: string; reason?: string };
  verification?: { command?: string; ran?: boolean; passed?: boolean; failed?: boolean; status?: string; output?: string; reason?: string; exit_code?: number };
};
export type PendingRequest = { id: string; thread_id: string; workspace: string; kind: "approval" | "question" };
export type Activity = {
  id: number; kind: string; created_at: string;
  data: { status?: string; path?: string; line?: number; side?: string; text?: string;
    message?: string; detail?: string; exit_code?: number; commit?: string; command?: string; name?: string;
    log?: string; branch?: string; number?: number; url?: string; port?: number };
};
export type ProcessView = { name: string; running: boolean; exit_code: number | null; port: number | null; ready?: boolean; log?: string };
export type Development = {
  settings: DevSettings; activity: Activity[]; tasks: TaskState[]; processes: ProcessView[];
};
type LinkItem = { number: number; title: string; url: string; state: string; body: string };
export type GitHubView = {
  repo: string; issue: LinkItem | null;
  pull: (LinkItem & { head: string; base: string; branch: string }) | null;
  checks: { name: string; status: string; url?: string }[];
  comments: { author: string; body: string; url?: string; path?: string; line?: number; state?: string }[];
  partial: boolean;
};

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

export function serviceAddress(port: number) {
  const url = new URL(window.location.href);
  url.protocol = "http:";
  url.port = String(port);
  url.pathname = "/";
  url.search = "";
  url.hash = "";
  return url.href;
}
