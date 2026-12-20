"use client";

import { Fragment, useState } from "react";
import { ChevronDownIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import CallChip from "@/components/react-bits/CallChip";
import LatticeLoader from "@/components/react-bits/LatticeLoader";
import type { MessageBlock, ToolEvent } from "@/hooks/useChatSocket";
import { formatDuration, toolSummary } from "@/lib/tool-display";
import { Reasoning } from "@/components/reasoning";

const VERDICT_LABEL: Record<string, string> = {
  allow: "허용",
  deny: "거부",
  pending: "대기",
};

/** The one line under a call's name: who decided it was allowed to run.
 *
 *  Cursor and OpenCode have no hook for ANA's gate, so their calls are
 *  recorded after the fact, with `cli:<agent>` in place of a rule. Showing
 *  that as a plain "허용" would read as a decision ANA made, which is the one
 *  wrong thing to take from these rows. */
function decisionLine(tool: ToolEvent): string {
  const verdict = VERDICT_LABEL[tool.verdict] ?? tool.verdict;
  if (tool.decided_by?.startsWith("cli:")) {
    return `${tool.decided_by.slice(4)} CLI가 자체 실행 · ANA 게이트 미경유`;
  }
  return `${verdict} · ${tool.decided_by}${tool.rule_id ? ` · ${tool.rule_id}` : ""}`;
}

export type WorkBlock = Extract<MessageBlock, { kind: "tool" | "tool_run" | "reasoning" }>;

/** One card for adjacent tools and thoughts, in transcript order. */
export function ToolCalls({
  work,
  defaultOpen,
  loadFullInput,
  loadRuns,
  active = false,
  toolActive = active,
  startedAt,
  durationMs,
}: {
  work: WorkBlock[];
  /** Overrides the length heuristic — the in-flight turn keeps its card open so
   *  you can watch what the agent is doing. */
  defaultOpen?: boolean;
  /** Fetches a restored call's whole arguments. History pages carry only the
   *  label-sized part of them — a long conversation's transcript is mostly
   *  tool arguments — so the dialog asks for the rest when it opens. */
  loadFullInput?: (toolUseId: string) => Promise<Record<string, unknown> | null>;
  /** Fetches the raw tool runs for the summarized history entries. */
  loadRuns?: () => Promise<ToolEvent[][]>;
  active?: boolean;
  toolActive?: boolean;
  startedAt?: number;
  durationMs?: number;
}) {
  const [selected, setSelected] = useState<ToolEvent | null>(null);
  // toolUseId -> the arguments as stored, once fetched.
  const [fullInputs, setFullInputs] = useState<Record<string, Record<string, unknown>>>({});
  const [loadingInput, setLoadingInput] = useState(false);
  // The rows of a restored run, once they have been asked for.
  const [fetched, setFetched] = useState<ToolEvent[][] | null>(null);
  const [loadingRows, setLoadingRows] = useState(false);
  const { toolCount, thoughtCount, denied, pending } = work.reduce((counts, block) => {
    if (block.kind === "tool_run") {
      counts.toolCount += block.run.count;
      counts.denied += block.run.denied;
      counts.pending += block.run.pending;
    } else if (block.kind === "tool") {
      counts.toolCount += 1;
      if (block.tool.verdict === "deny") counts.denied += 1;
      if (block.tool.verdict === "pending") counts.pending += 1;
    } else if (block.text.trim()) {
      counts.thoughtCount += 1;
    }
    return counts;
  }, { toolCount: 0, thoughtCount: 0, denied: 0, pending: 0 });
  const hasTools = toolCount > 0;
  const Summary = hasTools ? "button" : "div";
  const count = toolCount + thoughtCount;
  const [open, setOpen] = useState(defaultOpen ?? false);
  const elapsed = !active && typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs >= 0
    ? durationMs / 1000 : undefined;

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (!next || !loadRuns || fetched || loadingRows || !work.some((block) => block.kind === "tool_run")) return;
    setLoadingRows(true);
    void loadRuns()
      .then((loaded) => setFetched(loaded))
      .finally(() => setLoadingRows(false));
  };

  const show = (tool: ToolEvent) => {
    setSelected(tool);
    const id = tool.tool_use_id;
    if (!tool.input_truncated || !loadFullInput || !id || fullInputs[id]) return;
    setLoadingInput(true);
    void loadFullInput(id)
      .then((input) => {
        if (input) setFullInputs((current) => ({ ...current, [id]: input }));
      })
      .finally(() => setLoadingInput(false));
  };

  const shownInput = (tool: ToolEvent): Record<string, unknown> =>
    (tool.tool_use_id ? fullInputs[tool.tool_use_id] : undefined) ?? tool.input ?? {};

  if (count === 0) return null;

  const firstTool = hasTools ? work.findIndex((block) => block.kind !== "reasoning") : work.length;
  const lastTool = work.findLastIndex((block) => block.kind !== "reasoning");
  const thought = (block: WorkBlock, index: number) => block.kind === "reasoning" && (
    <Reasoning key={index} text={block.text} streaming={toolActive && index === work.length - 1} showTimer={false} />
  );

  return (
    <>
      <div className="flex min-w-0 flex-col" data-tool-active={active}>
        {work.slice(0, firstTool).map(thought)}
        <Summary
          type={hasTools ? "button" : undefined}
          onClick={hasTools ? toggle : undefined}
          aria-expanded={hasTools ? open : undefined}
          aria-label={hasTools ? `작업 ${count}회${active ? " · 실행 중" : ""}` : undefined}
          className={cn("flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 rounded-lg py-2 text-left text-base text-muted-foreground", hasTools && "workspace-action workbench-touch cursor-pointer hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring")}
        >
          {hasTools && <ChevronDownIcon
            className={cn("size-4 shrink-0 motion-safe:transition-transform", !open && "-rotate-90")}
          />}
          <LatticeLoader
            label={`작업 ${count}회 · 실행 중`}
            doneLabel={`작업 ${count}회`}
            errorLabel={`작업 ${count}회 · 거부됨`}
            status={active ? "working" : denied > 0 ? "error" : "done"}
            showTimer={active ? startedAt != null : elapsed != null}
            startedAt={startedAt}
            elapsed={elapsed}
            cellSize={4}
            fontSize={14}
          />
          {denied > 0 && <span className="shrink-0 text-destructive">거부 {denied}</span>}
          {pending > 0 && <span className="shrink-0">승인 대기 {pending}</span>}
        </Summary>

        {hasTools && open && loadingRows && (
          <p className="px-3 py-2 text-sm text-muted-foreground">불러오는 중…</p>
        )}

        {hasTools && (
          <div className={cn("flex min-w-0 flex-col gap-0.5", open && "workbench-expand max-h-72 overflow-y-auto py-1.5")}>
            {work.slice(firstTool, lastTool + 1).map((block, index) => {
              if (block.kind === "reasoning") return thought(block, firstTool + index);
              if (!open) return null;
              const rows = block.kind === "tool" ? [block.tool] : fetched?.[block.run.index] ?? [];
              return (
                <Fragment key={firstTool + index}>
                  {rows.map((tool, rowIndex) => {
                    const isDeny = tool.verdict === "deny";
                    const summary = toolSummary(tool.tool_name, tool.input);
                    const running = toolActive && firstTool + index === lastTool && rowIndex === rows.length - 1
                      && tool.started_at_ms != null && tool.ended_at_ms == null && tool.verdict === "allow";
                    const icon = summary.icon === "read" ? "file" : summary.icon === "tool" ? "terminal" : summary.icon;
                    return (
                      <button
                        key={tool.tool_use_id ?? rowIndex}
                        type="button"
                        onClick={() => show(tool)}
                        className={cn(
                          "workspace-action workbench-touch flex w-full cursor-pointer items-start gap-2 rounded-md px-2 py-2 text-left text-base text-muted-foreground hover:bg-accent",
                          "focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
                        )}
                        data-verdict={tool.verdict}
                      >
                        <CallChip
                          icon={icon}
                          name={tool.tool_name}
                          argument={tool.started_at_ms != null && tool.ended_at_ms != null && tool.ended_at_ms - tool.started_at_ms >= 10_000
                            ? `${summary.label} · ${formatDuration(tool.ended_at_ms - tool.started_at_ms)}` : summary.label}
                          status={isDeny ? "error" : running ? "running" : tool.verdict === "pending" ? "idle" : "done"}
                          showTimer={running && startedAt == null}
                          surfaceColor="var(--card)"
                          size={34}
                          className="max-w-full"
                        />
                        {tool.verdict !== "allow" ? (
                          <Badge variant={isDeny ? "destructive" : "outline"} className="shrink-0">
                            {VERDICT_LABEL[tool.verdict] ?? tool.verdict}
                          </Badge>
                        ) : null}
                      </button>
                    );
                  })}
                </Fragment>
              );
            })}
          </div>
        )}
        {hasTools && work.slice(lastTool + 1).map((block, index) => thought(block, lastTool + 1 + index))}
      </div>

      {/* The row is a one-line summary of a call that may carry a page of
          arguments; the title attribute it used to rely on could not show
          them. */}
      <Dialog open={selected !== null} onOpenChange={(isOpen) => !isOpen && setSelected(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle className="font-mono text-sm">{selected?.tool_name}</DialogTitle>
            <DialogDescription>
              {selected ? decisionLine(selected) : ""}
            </DialogDescription>
          </DialogHeader>
          {selected ? (
            <>
              <pre className="max-h-[60vh] overflow-auto rounded-md bg-muted p-3 font-mono text-xs whitespace-pre-wrap break-all">
                {JSON.stringify(shownInput(selected), null, 2)}
              </pre>
              {selected.input_truncated &&
              !(selected.tool_use_id && fullInputs[selected.tool_use_id]) ? (
                <p className="text-xs text-muted-foreground">
                  {loadingInput
                    ? "전체 인자를 불러오는 중…"
                    : "요약된 인자입니다. 전체 기록은 도구 로그에 있습니다."}
                </p>
              ) : null}
            </>
          ) : null}
        </DialogContent>
      </Dialog>
    </>
  );
}
