"use client";

import { useCallback, useEffect, useState } from "react";
import {
  acknowledgeUsageBudget,
  ApiError,
  fetchUsageReport,
  saveUsageBudget,
  type UsageReport,
} from "@/lib/api";
import { agentName, budgetLabel, compactTokens, parseBudgetInput, periodLabel, usdLabel } from "@/lib/agent-usage";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

/** Monthly accounting and per-agent token/USD caps.
 *
 *  Kept separate from the rolling-window estimate editor above it: those
 *  percentages steer routing, while these budgets gate new runs. */
export function UsageBudgetEditor() {
  const [report, setReport] = useState<UsageReport | null>(null);
  const [tokensInput, setTokensInput] = useState<Record<string, string>>({});
  const [usdInput, setUsdInput] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const apply = useCallback((next: UsageReport) => {
    setReport(next);
    setTokensInput(Object.fromEntries(Object.entries(next.agents).map(([agent, data]) =>
      [agent, data.budget.tokens === null ? "" : String(data.budget.tokens)])));
    setUsdInput(Object.fromEntries(Object.entries(next.agents).map(([agent, data]) =>
      [agent, data.budget.usd === null ? "" : String(data.budget.usd)])));
  }, []);

  useEffect(() => {
    let active = true;
    void fetchUsageReport()
      .then((next) => { if (active) apply(next); })
      .catch((cause) => { if (active) setError(String(cause)); });
    return () => { active = false; };
  }, [apply]);

  const save = async (agent: string) => {
    setError(null);
    setMessage(null);
    try {
      const tokens = parseBudgetInput(tokensInput[agent] ?? "", "tokens");
      const usd = parseBudgetInput(usdInput[agent] ?? "", "usd");
      apply(await saveUsageBudget({ agent, tokens, usd }));
      setMessage(`${agentName(agent)} 예산을 저장했습니다.`);
    } catch (cause) {
      const detail = cause instanceof ApiError ? cause.detail : null;
      setError(detail ?? (cause instanceof Error ? cause.message : String(cause)));
    }
  };

  const acknowledge = async (agent: string) => {
    setError(null);
    setMessage(null);
    try {
      const next = await acknowledgeUsageBudget(agent);
      apply(next);
      setMessage(`${agentName(agent)}의 미확인 보고 ${next.acknowledged}건을 확인 처리했습니다. 누락된 비용은 추정하지 않습니다.`);
    } catch (cause) {
      const detail = cause instanceof ApiError ? cause.detail : null;
      setError(detail ?? (cause instanceof Error ? cause.message : String(cause)));
    }
  };

  return (
    <FieldGroup>
      <Field>
        <FieldLabel>에이전트별 월간 사용량과 예산</FieldLabel>
        <FieldDescription>
          {report
            ? `집계 기간: ${periodLabel(report.starts_at, report.resets_at)}. 매월 1일 00:00 UTC에 초기화됩니다.`
            : "월간 집계를 불러오는 중…"}
        </FieldDescription>
        <FieldDescription>
          실행마다 CLI가 보고한 토큰과 비용을 에이전트·작업별로 기록합니다. 예산은 보고된 사용량을
          기준으로 새 실행과 재시도 전에 검사하며, 이미 시작한 실행이 초과할 수는 있습니다. 값을
          비우면 제한이 없습니다. 보고가 없거나 일부만 보고된 항목은 0으로 추정하지 않고 미확인으로
          남기며, 해당 예산이 설정된 에이전트의 다음 실행을 막습니다.
        </FieldDescription>
      </Field>

      {report && (
        <div className="grid gap-3">
          {Object.entries(report.agents).map(([agent, data]) => {
            const incomplete = data.tokens_unacknowledged > 0 || data.usd_unacknowledged > 0;
            return (
              <div key={agent} className="rounded-lg border border-border p-3">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <span className="font-medium">{agentName(agent)}</span>
                  <span className="tabular-nums text-muted-foreground">
                    {data.runs}회 · {compactTokens(data.tokens)} tok · {usdLabel(data.usd)}
                    {" · 예산 "}
                    {budgetLabel(data.budget.tokens, data.budget.usd)}
                  </span>
                </div>
                {(incomplete || data.active_runs > 0) && (
                  <FieldDescription>
                    {data.active_runs > 0 && `진행 중 ${data.active_runs}회 · `}
                    {data.tokens_incomplete > 0 && `토큰 미확인 ${data.tokens_incomplete}회 · `}
                    {data.usd_incomplete > 0 && `USD 미확인 ${data.usd_incomplete}회`}
                  </FieldDescription>
                )}
                {data.blocked_reason && (
                  <Alert variant="destructive" className="mt-2">
                    <AlertDescription>{data.blocked_reason}</AlertDescription>
                  </Alert>
                )}
                <div className="mt-2 flex flex-wrap items-end gap-2">
                  <Field>
                    <FieldLabel htmlFor={`budget-tokens-${agent}`}>토큰 예산</FieldLabel>
                    <Input
                      id={`budget-tokens-${agent}`}
                      type="number"
                      min="0"
                      step="1"
                      placeholder="제한 없음"
                      value={tokensInput[agent] ?? ""}
                      onChange={(event) => setTokensInput((current) => ({ ...current, [agent]: event.target.value }))}
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor={`budget-usd-${agent}`}>USD 예산</FieldLabel>
                    <Input
                      id={`budget-usd-${agent}`}
                      type="number"
                      min="0"
                      step="0.01"
                      placeholder="제한 없음"
                      value={usdInput[agent] ?? ""}
                      onChange={(event) => setUsdInput((current) => ({ ...current, [agent]: event.target.value }))}
                    />
                  </Field>
                  <Button size="sm" onClick={() => void save(agent)}>저장</Button>
                  {incomplete && (
                    <Button size="sm" variant="outline" onClick={() => void acknowledge(agent)}>
                      미확인 보고 확인
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {report && report.runs.length > 0 && (
        <Field>
          <FieldLabel>최근 실행 기록 (이번 달 {report.runs.length}건)</FieldLabel>
          <FieldDescription>
            재시도·페일오버·읽기 전용 실행도 각각 한 줄로 기록됩니다. 미확인 금액은 「-」로 표시합니다.
          </FieldDescription>
          <div className="divide-y divide-border rounded-lg border border-border text-xs">
            {report.runs.slice(0, 20).map((run) => (
              <div key={run.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                <span>
                  {agentName(run.agent)} · {run.kind} · {run.state}
                  {run.task_id ? ` · ${run.task_id}` : ""}
                  {run.model ? ` · ${run.model}` : ""}
                </span>
                <span className="tabular-nums text-muted-foreground">
                  {run.tokens === null ? "-" : compactTokens(run.tokens)} tok · {usdLabel(run.usd)}
                </span>
              </div>
            ))}
          </div>
        </Field>
      )}

      {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
      {message && <FieldDescription>{message}</FieldDescription>}
    </FieldGroup>
  );
}
