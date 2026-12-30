/** Korean labels and input parsing shared by the status bar and the monthly
 *  budget editor. Pure functions so they can be checked without a browser. */

export const AGENT_NAME: Record<string, string> = {
  claude: "Claude Code",
  codex: "Codex",
  kimi: "Kimi Code",
  tapie: "AI Route",
  cursor: "Cursor",
  opencode: "OpenCode",
};

export function agentName(agent: string): string {
  return AGENT_NAME[agent] ?? agent;
}

/** "1.2M", "10.0K", "840" — the magnitude is what a budget cell is read for. */
export function compactTokens(tokens: number): string {
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`;
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}K`;
  return String(tokens);
}

/** Null means unknown, never zero: "$0.00" would claim a measured zero cost. */
export function usdLabel(usd: number | null): string {
  return usd === null ? "미확인" : `$${usd.toFixed(2)}`;
}

export function budgetLabel(tokens: number | null, usd: number | null): string {
  const parts: string[] = [];
  if (tokens !== null) parts.push(`${compactTokens(tokens)} tok`);
  if (usd !== null) parts.push(`$${usd}`);
  return parts.length ? parts.join(" · ") : "제한 없음";
}

/** Empty input clears the budget; anything else must be a finite nonnegative
 *  number. Returns null for "cleared", so callers can send an explicit null. */
export function parseBudgetInput(raw: string, unit: "tokens" | "usd"): number | null {
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  const value = Number(trimmed);
  if (!Number.isFinite(value) || value < 0) {
    throw new Error(`${unit === "tokens" ? "토큰" : "USD"} 예산은 0 이상의 숫자여야 합니다.`);
  }
  if (unit === "tokens" && !Number.isInteger(value)) {
    throw new Error("토큰 예산은 정수여야 합니다.");
  }
  return value;
}

export function periodLabel(startsAt: number, resetsAt: number): string {
  const format = (epoch: number) => {
    const at = new Date(epoch * 1000);
    return `${at.getUTCFullYear()}-${String(at.getUTCMonth() + 1).padStart(2, "0")}-${String(at.getUTCDate()).padStart(2, "0")}`;
  };
  return `${format(startsAt)} ~ ${format(resetsAt)} (UTC)`;
}
