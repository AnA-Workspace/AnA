"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { dev } from "@/lib/development";

type Position = { line: number; column: number };
type Snapshot = {
  path: string;
  selection: { start: Position; end: Position; text: string } | null;
  diagnostics: { position: Position; severity: keyof typeof severityLabels; message: string }[];
};
type Lease = { code: string; receipt: string };
type Preview = { snapshot: Snapshot; path: boolean; selection: boolean; diagnostics: number[] };

const severityLabels = { error: "오류", warning: "경고", information: "정보", hint: "힌트" };
const positionLabel = ({ line, column }: Position) => `${line}:${column}`;
const rangeLabel = ({ start, end }: NonNullable<Snapshot["selection"]>) =>
  `${positionLabel(start)}–${positionLabel(end)}`;
const diagnosisLabel = ({ position, severity }: Snapshot["diagnostics"][number]) =>
  `${positionLabel(position)} · ${severityLabels[severity]}`;

function contextRequest<T>(sessionId: string, method: string, suffix: string, body: object, signal?: AbortSignal) {
  return dev<T>(sessionId, `/code-server/context${suffix}`, {
    method, signal, keepalive: method === "DELETE", cache: "no-store",
    headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
}

function revoke(sessionId: string, receipt: string) {
  void contextRequest(sessionId, "DELETE", "", { receipt }).catch(() => {});
}

export function useEditorContext(sessionId: string) {
  const [consent, setConsent] = useState(false);
  const [lease, setLease] = useState<Lease | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const activeLease = useRef<Lease | null>(null);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => {
    request.current?.abort();
    request.current = null;
    if (activeLease.current) revoke(sessionId, activeLease.current.receipt);
    activeLease.current = null;
  }, [sessionId]);

  const clear = () => {
    request.current?.abort();
    request.current = null;
    if (activeLease.current) revoke(sessionId, activeLease.current.receipt);
    activeLease.current = null;
    setLease(null);
    setPreview(null);
    setConsent(false);
    setError("");
    setBusy(false);
  };

  const capture = async () => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const current = activeLease.current;
    setBusy(true);
    setError("");
    try {
      if (current) {
        const snapshot = await contextRequest<Snapshot>(
          sessionId, "POST", "/preview", { receipt: current.receipt }, controller.signal,
        );
        if (controller.signal.aborted) return;
        activeLease.current = null;
        setLease(null);
        setConsent(false);
        setPreview({ snapshot, path: true, selection: false, diagnostics: [] });
      } else {
        const result = await contextRequest<Lease>(sessionId, "POST", "", {}, controller.signal);
        if (controller.signal.aborted) {
          revoke(sessionId, result.receipt);
          return;
        }
        activeLease.current = result;
        setLease(result);
      }
    } catch (cause) {
      if (controller.signal.aborted) return;
      if (cause instanceof ApiError && (cause.status === 410 || cause.status === 422)) {
        activeLease.current = null;
        setLease(null);
      }
      setError(cause instanceof ApiError && cause.detail ? cause.detail : "편집기 연결 요청에 실패했습니다.");
    } finally {
      if (request.current === controller) {
        request.current = null;
        setBusy(false);
      }
    }
  };

  return { consent, setConsent, lease, preview, setPreview, busy, error, capture, clear };
}

type EditorContextState = ReturnType<typeof useEditorContext>;

export function editorContextText(preview: Preview | null) {
  if (!preview?.path) return "";
  const { selection, diagnostics } = preview.snapshot;
  const quote = (text: string) => text.split(/\r\n|\r|\n/).map((line) => `> ${line}`).join("\n");
  const blocks = [];
  if (preview.selection && selection) {
    blocks.push(`VS Code 선택 영역 (${rangeLabel(selection)})\n${quote(selection.text)}`);
  }
  for (const index of preview.diagnostics) {
    const diagnostic = diagnostics[index];
    blocks.push(`VS Code 진단 (${diagnosisLabel(diagnostic)})\n${quote(diagnostic.message)}`);
  }
  return blocks.join("\n\n");
}

export function EditorContextControls({ state }: { state: EditorContextState }) {
  const { consent, setConsent, lease, preview, setPreview, busy, error, capture, clear } = state;
  const snapshot = preview?.snapshot;

  return <section aria-label="VS Code 컨텍스트" className="mb-2 text-sm">
    {!consent && !preview && <Button type="button" variant="ghost" size="sm" onClick={() => setConsent(true)}>
      VS Code 컨텍스트 첨부
    </Button>}
    {(consent || preview) && <div className="space-y-2 rounded-md border px-3 py-2">
      {consent && <>
        {!lease && <p>이 작업 공간의 VS Code에서 현재 파일 경로, 선택 영역과 진단을 가져오도록 허용합니다. 미리보기에서 고른 항목만 메시지에 포함됩니다.</p>}
        {lease && <>
          <p>첨부할 VS Code 창의 명령 팔레트에서 <strong>ANA: 현재 편집기 컨텍스트 보내기</strong>를 실행한 뒤 2분 안에 아래 코드를 입력하세요.</p>
          <input aria-label="편집기 연결 코드" readOnly value={lease.code}
            className="w-full rounded border bg-background px-2 py-1 font-mono" onFocus={(event) => event.currentTarget.select()} />
        </>}
        <Button type="button" variant="outline" size="sm" disabled={busy} aria-busy={busy}
          onClick={() => void capture()}>
          {lease ? "미리보기 가져오기" : "허용하고 연결 코드 받기"}
        </Button>
      </>}
      {snapshot && preview && <fieldset className="space-y-2">
        <legend className="font-medium">메시지에 포함할 VS Code 항목</legend>
        <label className="flex items-start gap-2">
          <input type="checkbox" checked={preview.path}
            onChange={(event) => setPreview({ ...preview, path: event.target.checked, selection: false, diagnostics: [] })} />
          <span className="min-w-0 wrap-anywhere">파일 경로 · {snapshot.path}</span>
        </label>
        <fieldset disabled={!preview.path} className="max-h-48 space-y-2 overflow-auto" aria-label="선택 영역과 진단">
          {snapshot.selection && <label className="block">
            <input type="checkbox" className="mr-2" checked={preview.path && preview.selection}
              onChange={(event) => setPreview({ ...preview, selection: event.target.checked })} />
            선택 영역 ({rangeLabel(snapshot.selection)})
            <pre tabIndex={0} className="ml-5 max-h-28 overflow-auto whitespace-pre-wrap wrap-anywhere text-xs">{snapshot.selection.text}</pre>
          </label>}
          {snapshot.diagnostics.map((item, index) => <label key={index} className="block wrap-anywhere">
            <input type="checkbox" className="mr-2" checked={preview.path && preview.diagnostics.includes(index)}
              onChange={(event) => setPreview({
                ...preview,
                diagnostics: event.target.checked
                  ? [...preview.diagnostics, index].sort((a, b) => a - b)
                  : preview.diagnostics.filter((value) => value !== index),
              })} />
            진단 · {diagnosisLabel(item)}
            <span className="ml-5 block whitespace-pre-wrap text-xs">{item.message}</span>
          </label>)}
        </fieldset>
      </fieldset>}
      {error && <p role="alert">{error}</p>}
      <Button type="button" variant="ghost" size="sm" onClick={clear}>
        {preview ? "VS Code 첨부 제거" : "편집기 연결 취소"}
      </Button>
    </div>}
  </section>;
}
