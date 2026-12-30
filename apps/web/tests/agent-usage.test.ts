/**
 * Monthly per-agent accounting UI helpers and API calls, with fetch mocked.
 *
 * Run with `node --test apps/web/tests/agent-usage.test.ts` (Node 22+ strips
 * the types itself). On Node 20 with the web's local jiti:
 * `JITI_TSCONFIG_PATHS=apps/web/tsconfig.json node --import ./apps/web/node_modules/jiti/lib/jiti-register.mjs --test apps/web/tests/agent-usage.test.ts`
 */
import assert from "node:assert/strict";
import test from "node:test";

import {
  agentName,
  budgetLabel,
  compactTokens,
  parseBudgetInput,
  periodLabel,
  usdLabel,
} from "../src/lib/agent-usage.ts";

const report = {
  agents: {
    codex: {
      runs: 2, tokens: 1200, usd: null,
      tokens_incomplete: 0, usd_incomplete: 2,
      tokens_unacknowledged: 0, usd_unacknowledged: 2,
      active_runs: 0,
      budget: { tokens: 10000, usd: 5 },
      blocked_reason: "codex: 이번 달 USD 보고가 미확인 또는 부분 보고 상태여서 새 실행을 차단했습니다.",
    },
    claude: {
      runs: 1, tokens: 500, usd: 0.0,
      tokens_incomplete: 0, usd_incomplete: 0,
      tokens_unacknowledged: 0, usd_unacknowledged: 0,
      active_runs: 0,
      budget: { tokens: null, usd: null },
      blocked_reason: null,
    },
  },
  runs: [],
  period: "utc_calendar_month",
  starts_at: Date.UTC(2026, 11, 1) / 1000,
  resets_at: Date.UTC(2027, 0, 1) / 1000,
  tracking_since: Date.UTC(2026, 11, 1) / 1000,
};

test("unknown cost is distinct from an explicit zero", () => {
  assert.equal(usdLabel(report.agents.codex.usd), "미확인");
  assert.equal(usdLabel(report.agents.claude.usd), "$0.00");
  assert.equal(compactTokens(report.agents.codex.tokens), "1.2K");
  assert.equal(budgetLabel(10000, 5), "10.0K tok · $5");
  assert.equal(budgetLabel(null, null), "제한 없음");
  assert.equal(agentName("tapie"), "AI Route");
});

test("budget inputs clear on empty and reject negative or fractional tokens", () => {
  assert.equal(parseBudgetInput("", "tokens"), null);
  assert.equal(parseBudgetInput(" 250000 ", "tokens"), 250000);
  assert.equal(parseBudgetInput("2.5", "usd"), 2.5);
  assert.throws(() => parseBudgetInput("-1", "tokens"), /0 이상/);
  assert.throws(() => parseBudgetInput("1.5", "tokens"), /정수/);
  assert.throws(() => parseBudgetInput("abc", "usd"), /0 이상/);
});

test("period label states the UTC calendar month", () => {
  assert.equal(periodLabel(report.starts_at, report.resets_at), "2026-12-01 ~ 2027-01-01 (UTC)");
});

test("mocked usage report, budget save and acknowledgement calls", async () => {
  const calls: Array<{ url: string; method: string; body?: string }> = [];
  const originalFetch = globalThis.fetch;
  const originalWindow = (globalThis as { window?: unknown }).window;
  (globalThis as { window?: unknown }).window = { location: new URL("http://localhost:3005") };
  globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), method: init?.method ?? "GET", body: init?.body as string | undefined });
    return new Response(JSON.stringify({ ...report, acknowledged: 2 }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  try {
    // Dynamic import so the ApiError/detail path is exercised with the mock
    // already in place, on both Node 20 + jiti and Node 22 native stripping.
    type UsageApi = Pick<
      typeof import("../src/lib/api.ts"),
      "fetchUsageReport" | "saveUsageBudget" | "acknowledgeUsageBudget"
    >;
    const api = (await import("../src/lib/api.ts")) as unknown as { default?: UsageApi } & UsageApi;
    const client = (api.default ?? api) as UsageApi;

    const loaded = await client.fetchUsageReport();
    assert.equal(loaded.period, "utc_calendar_month");
    assert.equal(loaded.agents.codex.usd, null);
    assert.match(loaded.agents.codex.blocked_reason ?? "", /미확인/);

    await client.saveUsageBudget({ agent: "codex", tokens: 10000, usd: null });
    await client.acknowledgeUsageBudget("codex");

    assert.deepEqual(calls.map((c) => [c.method, c.url]), [
      ["GET", "http://localhost:8100/usage/report"],
      ["PUT", "http://localhost:8100/usage/budgets"],
      ["POST", "http://localhost:8100/usage/budgets/ack"],
    ]);
    assert.deepEqual(JSON.parse(calls[1].body ?? "{}"), { agent: "codex", tokens: 10000, usd: null });
    assert.deepEqual(JSON.parse(calls[2].body ?? "{}"), { agent: "codex" });
  } finally {
    globalThis.fetch = originalFetch;
    (globalThis as { window?: unknown }).window = originalWindow;
  }
});
