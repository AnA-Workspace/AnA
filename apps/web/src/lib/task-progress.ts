/** Additive metadata on routed subagent frames, history and durable task rows.
 * Older servers/CLI-native tasks may omit all of it. */
export type TaskProgressMetadata = {
  revision?: number;
  progress?: { phase: string; sequence: number; attempt?: number };
  read_only?: boolean;
  needs?: string[];
  preparation?: { status?: string; stage?: string; detail?: string; commit?: string };
  execution?: { status?: string; error?: string };
  verification?: { command?: string; ran?: boolean; passed?: boolean; failed?: boolean; status?: string; output?: string; reason?: string; exit_code?: number };
  commit?: string;
  integration_error?: string;
};

type Snapshot = TaskProgressMetadata & { status: string };
const terminal = new Set(["done", "integrated", "error", "timeout", "blocked", "cancelled", "interrupted", "superseded"]);

/** Replays and HTTP polls can arrive after a newer socket snapshot. A server
 * sequence is local to one task id; never compare clocks or different ids. */
export function isOlderTaskUpdate(current: Snapshot, incoming: Snapshot): boolean {
  const revision = (incoming.revision ?? 0) - (current.revision ?? 0);
  if (revision !== 0) return revision < 0;
  const sequence = (incoming.progress?.sequence ?? 0) - (current.progress?.sequence ?? 0);
  if (sequence !== 0) return sequence < 0;
  // Integration may be recorded by the branch service with no new relay event.
  if (current.status === "integrated" && incoming.status !== "integrated") return true;
  // Legacy planners reuse ids (t1, t2) in later turns. Without version
  // metadata, retain arrival order instead of freezing a new run at done.
  if (current.revision == null && incoming.revision == null && !current.progress && !incoming.progress) return false;
  return terminal.has(current.status) && !terminal.has(incoming.status);
}

export function mergeTaskSnapshot<T extends Snapshot & { tools?: unknown[]; blocks?: unknown[] }>(current: T, incoming: T): T {
  if (isOlderTaskUpdate(current, incoming)) return current;
  return {
    ...current, ...incoming,
    // Status-only frames carry empty arrays. Keep streamed transcript content.
    tools: incoming.tools?.length ? incoming.tools : current.tools,
    blocks: incoming.blocks?.length ? incoming.blocks : current.blocks,
  };
}
