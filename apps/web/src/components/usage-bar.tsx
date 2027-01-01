"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { ChevronDownIcon, CircleDotIcon, RefreshCwIcon } from "lucide-react";
import {
  ClaudeIcon,
  CursorIcon,
  KimiIcon,
  OpenAIIcon,
  OpenCodeIcon,
  AiRouteIcon,
} from "@/components/agent-icons";
import {
  fetchUsage,
  fetchUsageReport,
  syncUsage,
  type UsageReport,
  type UsageSnapshot,
  type UsageWindow,
} from "@/lib/api";
import { agentName, budgetLabel, compactTokens, usdLabel } from "@/lib/agent-usage";
import { cn } from "@/lib/utils";
import { notify } from "@/lib/notify";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

/** How often the bar re-asks while the tab is open. Fast enough that a window
 *  filling up during a long turn is visible, slow enough that it is not a
 *  request every few seconds for a number that moves in percents. */
const POLL_SECONDS = 20;

/** One mark per CLI. The row is a glance at how much room is left, not a
 *  legend — the name is one hover away, and three spelled-out names crowded
 *  out the bars they were labelling. */
type AgentIconProps = { className?: string; "aria-label"?: string; mono?: boolean };

const AGENT_ICON: Record<string, (props: AgentIconProps) => React.ReactElement> = {
  claude: ClaudeIcon,
  codex: OpenAIIcon,
  kimi: KimiIcon,
  tapie: AiRouteIcon,
  cursor: CursorIcon,
  opencode: OpenCodeIcon,
};

/** "$12.50 / $50" for a plan capped in dollars, "" for one capped in tokens:
 *  a dollar figure is the thing you actually watch on a metered key, and a
 *  token count against a guessed budget is not worth the room. */
function spentLabel(window: UsageWindow): string {
  if (window.unit !== "usd" || !window.budget) return "";
  return `$${window.usd.toFixed(2)} / $${Math.round(window.budget)}`;
}

function percent(value: number | null): string {
  return value === null ? "—" : `${Math.round(value * 100)}%`;
}

/** "14:30" for a reset later today, "9/28 14:30" when it is another day —
 *  a weekly window resets on a date, and the date is the useful half. */
function resetLabel(epochSeconds: number | null): string | null {
  if (epochSeconds === null) return null;
  const at = new Date(epochSeconds * 1000);
  if (Number.isNaN(at.getTime())) return null;
  const clock = at.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false });
  const sameDay = at.toDateString() === new Date().toDateString();
  return sameDay ? clock : `${at.getMonth() + 1}/${at.getDate()} ${clock}`;
}

/** How close each CLI is to its limits, at the foot of the sidebar.
 *
 *  Closed, it is one row with the fullest window. Open, the details grow
 *  upward from that row and scroll past a fixed height, so the toggle stays
 *  under the pointer and the project list keeps its room. */
export function UsageBar({
  refreshKey = 0,
  totalCostUsd = 0,
  totalTokens = 0,
  failingAgents = {},
}: {
  refreshKey?: number;
  /** What the conversation on screen has spent. Left out on a page that is
   *  not a conversation — the limits below belong to the installation, the
   *  two figures beside them do not. */
  totalCostUsd?: number;
  totalTokens?: number;
  /** agent -> what its last attempt said. Its mark turns red until the agent
   *  answers again. */
  failingAgents?: Record<string, string>;
}) {
  // Nothing spent means this is not a conversation's bar, so the two
  // per-conversation figures are left off rather than reading "$0.00 · 0 tok"
  // on every settings page.
  const spent = totalCostUsd > 0 || totalTokens > 0;
  const [usage, setUsage] = useState<UsageSnapshot | null>(null);
  const [report, setReport] = useState<UsageReport | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [syncing, setSyncing] = useState(false);
  // Closed by default: this is reference, not something being watched.
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const loadState = useRef({ mounted: false, request: 0 });

  const refresh = useCallback(() => {
    const request = ++loadState.current.request;
    return fetchUsage().then(
      (agents) => {
        if (loadState.current.mounted && loadState.current.request === request) {
          setUsage(agents);
          setLoadFailed(false);
        }
      },
      () => {
        // Said only inside the open details, and only while there are no
        // earlier figures to keep showing.
        if (loadState.current.mounted && loadState.current.request === request) {
          setLoadFailed(true);
        }
      },
    );
  }, []);

  useEffect(() => {
    const state = loadState.current;
    state.mounted = true;
    void refresh();
    return () => {
      state.mounted = false;
      state.request++;
    };
  }, [refresh, refreshKey]);

  // The windows move while a turn runs, and a turn runs for minutes. Without
  // this the bar only changed when the next prompt was sent, which is what
  // made it look stale. Paused while the tab is hidden: nobody is reading a
  // status bar they cannot see, and the poll keeps a CLI log being re-read on
  // the server side.
  useEffect(() => {
    const tick = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    const timer = setInterval(tick, POLL_SECONDS * 1000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [refresh]);

  // The monthly ledger is only needed while the bar is expanded, and changes
  // when a turn ends — not on every window poll.
  useEffect(() => {
    if (!open) return;
    let active = true;
    void fetchUsageReport()
      .then((value) => { if (active) setReport(value); })
      .catch(() => {});
    return () => { active = false; };
  }, [open, refreshKey]);

  // Claude only states its windows while a turn runs, so "now" costs one short
  // turn (see apps/server/app/usage_sync.py). A button, therefore, and not part
  // of the poll above.
  const sync = async () => {
    setSyncing(true);
    try {
      const results = await syncUsage();
      await refresh();
      const stale = results.filter((result) => !result.refreshed);
      if (stale.length === 0) {
        notify.success("사용량 동기화됨", "공급자가 보고한 실제 수치입니다.");
      } else {
        // Named rather than swallowed: the number on screen is still the old
        // one for those agents, and the probe may have cost something anyway.
        notify.info(
          "일부만 동기화됨",
          stale.map((result) => `${agentName(result.agent)}: ${result.reason ?? "갱신 없음"}`).join(" · "),
        );
      }
    } catch (e) {
      notify.error("동기화 실패", e instanceof Error ? e.message : String(e));
    } finally {
      setSyncing(false);
    }
  };

  const agents = Object.entries(usage ?? {});
  // The fullest window across the CLIs: the one figure that decides whether
  // the row is worth opening at all.
  const tightest = agents.reduce((highest, [, data]) => {
    const value = data.windows.reduce(
      (most, window) => Math.max(most, window.utilization ?? 0),
      0
    );
    return Math.max(highest, value);
  }, 0);

  return (
    <section
      aria-label="사용량"
      className="flex shrink-0 flex-col border-t border-sidebar-border pt-1 text-xs text-muted-foreground"
    >
      {open && (
        <div
          id={detailsId}
          role="group"
          aria-label="사용량 상세"
          tabIndex={0}
          className="flex max-h-[min(18rem,30svh)] flex-col gap-3 overflow-y-auto overscroll-contain rounded-md px-2 py-2 focus-visible:ring-2 focus-visible:ring-sidebar-ring focus-visible:outline-none focus-visible:ring-inset"
        >
          {agents.length === 0 ? (
            <p>
              {usage ? "아직 집계된 사용량이 없습니다"
                : loadFailed ? "사용량을 불러오지 못했습니다"
                : "사용량을 불러오는 중…"}
            </p>
          ) : (
            agents.map(([agent, data]) => {
              // The short window first, then whatever the plan's long one is:
              // a week for Claude and Codex, the calendar month for Kimi and
              // old TAPIE plan. Reading the second one by name assumed every plan had the
              // same shape.
              const fiveHour = data.windows.find((w) => w.key === "five_hour") ?? data.windows[0];
              const longer = data.windows.find((w) => w.key !== fiveHour?.key);
              const Icon = AGENT_ICON[agent] ?? CircleDotIcon;
              const failure = failingAgents[agent];
              return (
                <div key={agent} className="flex flex-col gap-1">
                  <div className="flex items-center gap-1.5 text-sidebar-foreground">
                    <Icon className={cn("size-3.5 shrink-0", failure && "text-destructive")} aria-hidden="true" mono={!!failure} />
                    <span>{agentName(agent)}</span>
                  </div>
                  {/* A CLI with no window to read, such as OpenCode, which
                      exposes no quota API. It is still routable, so it is
                      listed, without a meter ANA would have had to invent. */}
                  {!fiveHour && <span>한도 정보 없음</span>}
                  {[fiveHour, longer].map((window) => window && (
                    <div key={window.key} className="flex flex-wrap items-center gap-x-1.5 tabular-nums">
                      <span>{window.label} {percent(window.utilization)}</span>
                      {window.utilization !== null && <progress className="workbench-meter w-10"
                        value={Math.min(1, Math.max(0, window.utilization))} max={1}
                        aria-label={`${agentName(agent)} ${window.label} 한도 사용량`} />}
                      {resetLabel(window.resets_at) && <span className="ml-auto">초기화 {resetLabel(window.resets_at)}</span>}
                      {spentLabel(window) && <span className="w-full">{spentLabel(window)}</span>}
                    </div>
                  ))}
                  {failure && <span className="wrap-anywhere text-destructive">직전 호출 실패: {failure}</span>}
                </div>
              );
            })
          )}

          {/* Monthly ledger: what ANA actually measured, separate from the
              provider's rolling windows above. Unknown cost says "미확인" rather
              than claiming a measured zero. */}
          {report && (
            <div className="flex flex-col gap-1 border-t border-sidebar-border pt-2">
              <span className="text-sidebar-foreground">이번 달 집계</span>
              {Object.entries(report.agents)
                .filter(([, data]) => data.runs > 0 || data.budget.tokens !== null || data.budget.usd !== null)
                .map(([agent, data]) => (
                  <span key={agent} className="wrap-anywhere tabular-nums">
                    {agentName(agent)} {compactTokens(data.tokens)} tok · {usdLabel(data.usd)}
                    {(data.budget.tokens !== null || data.budget.usd !== null) &&
                      ` / ${budgetLabel(data.budget.tokens, data.budget.usd)}`}
                    {data.blocked_reason && (
                      <span className="text-destructive"> · {data.blocked_reason}</span>
                    )}
                  </span>
                ))}
            </div>
          )}
        </div>
      )}

      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          aria-expanded={open}
          aria-controls={open ? detailsId : undefined}
          className="workbench-touch flex min-h-8 min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1 text-left transition-colors hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring focus-visible:outline-none max-md:min-h-11 pointer-coarse:min-h-11"
        >
          <ChevronDownIcon aria-hidden="true" className={cn("size-3.5 shrink-0", !open && "rotate-180")} />
          <span className="flex min-w-0 flex-1 flex-wrap justify-between gap-x-2 tabular-nums">
            <span>{agents.length === 0 ? "사용량" : `사용량 한도 ${percent(tightest)}`}</span>
            {/* This conversation, in two figures. */}
            {spent && (
              <span>${totalCostUsd.toFixed(2)} · {compactTokens(totalTokens)} tok</span>
            )}
          </span>
        </button>
        <Tooltip>
          <TooltipTrigger
            render={
              <button
                type="button"
                onClick={() => void sync()}
                disabled={syncing}
                aria-label="사용량 즉시 동기화"
                className="workbench-touch grid size-8 shrink-0 place-items-center rounded-md transition-colors hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring focus-visible:outline-none disabled:opacity-50"
              >
                <RefreshCwIcon aria-hidden="true" className={cn("size-3.5", syncing && "motion-safe:animate-spin")} />
              </button>
            }
          />
          <TooltipContent>
            사용량 즉시 동기화 · 각 CLI 계정의 한도 API를 다시 읽습니다
          </TooltipContent>
        </Tooltip>
      </div>
    </section>
  );
}
