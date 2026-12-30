"use client";

import { useState } from "react";
import { HistoryIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { api, ApiError } from "@/lib/api";
import { publishWorkspaceChange } from "@/lib/workspace-changes";

type Change = {
  id: string;
  path: string;
  action: "create" | "modify" | "delete";
  diff: string;
  truncated: boolean;
  metadata: boolean;
  conflict: string;
  hunks: { id: string; line: number; diff: string }[];
};

type Preview = { status: string; reason: string; omissions: string; changes: Change[] };

const restoreLabel = { create: "삭제된 파일 다시 만들기", modify: "파일 전체 되돌리기", delete: "새 파일 삭제" };

export function MessageCheckpointAction({ threadId, checkpointId, busy }: {
  threadId: string;
  checkpointId: string;
  busy: boolean;
}) {
  const path = "/threads/" + encodeURIComponent(threadId) + "/checkpoints/" + encodeURIComponent(checkpointId);
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState("");
  const [restored, setRestored] = useState(0);
  const [undo, setUndo] = useState<Set<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const selectable = (preview?.changes ?? []).filter((change) => change.id && !change.conflict);
  const wholeFiles = selectable.filter((change) => undo.has(change.id)).length;
  const partialFiles = selectable.filter((change) => change.hunks.some((hunk) => undo.has(hunk.id))).length;
  const hunkCount = undo.size - wholeFiles;

  function toggle(id: string, clear: string[] = []) {
    setUndo((previous) => {
      const next = new Set(previous);
      for (const other of clear) next.delete(other);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function load() {
    setLoading(true);
    setPreview(null);
    setError("");
    setRestored(0);
    setUndo(new Set());
    setConfirming(false);
    try {
      setPreview(await api<Preview>(path, { cache: "no-store" }));
    } catch (cause) {
      setError(cause instanceof ApiError && cause.detail ? cause.detail : "미리보기를 불러오지 못했습니다.");
    } finally {
      setLoading(false);
    }
  }

  async function restore() {
    if (busy || restoring || !undo.size || !confirming) return;
    setRestoring(true);
    setError("");
    try {
      const result = await api<{ restored: number }>(path + "/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirmed: true, undo: [...undo] }),
      });
      setRestored(result.restored);
    } catch (cause) {
      setError(cause instanceof ApiError && cause.detail ? cause.detail : "복원 결과를 확인하지 못했습니다. 미리보기를 다시 열어 상태를 확인하세요.");
    } finally {
      setPreview(null);
      setRestoring(false);
      publishWorkspaceChange({ files: "all" });
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => {
      if (restoring) return;
      setOpen(next);
      if (next && !loading) void load();
    }}>
      <DialogTrigger render={<Button variant="ghost" size="xs" className="text-muted-foreground" />}>
        <HistoryIcon aria-hidden="true" />
        코드 복원
      </DialogTrigger>
      <DialogContent className="max-h-[calc(100dvh-2rem)] min-w-0 grid-rows-[auto_minmax(0,1fr)_auto] sm:max-w-xl" showCloseButton={false}>
        <DialogHeader>
          <DialogTitle>이 메시지의 코드 복원</DialogTitle>
          <DialogDescription>
            되돌릴 파일이나 변경 조각을 선택하세요. 선택을 적용하면 나머지 변경은 유지되고 체크포인트는 사용 완료됩니다.
          </DialogDescription>
        </DialogHeader>
        <div className="min-w-0 space-y-2 overflow-auto px-1">
          {loading && <p role="status">변경 파일 확인 중…</p>}
          {restoring && <p role="status">파일 복원 중…</p>}
          {error && <p role="alert">{error}</p>}
          {restored > 0 && <p role="status">파일 {restored}개를 복원했습니다.</p>}
          {preview && (
            <>
              <p className="text-muted-foreground">{preview.omissions}</p>
              {preview.reason && (!preview.changes.length || !selectable.length) && <p role="status">{preview.reason}</p>}
              {preview.status === "ready" && !preview.changes.length && <p>복원할 파일 변경이 없습니다.</p>}
              {!!selectable.length && (
                <div className="flex flex-wrap items-center gap-2">
                  <Button variant="outline" size="sm" disabled={confirming}
                    onClick={() => setUndo(new Set(selectable.map((change) => change.id)))}>
                    복원 가능한 파일 모두 선택
                  </Button>
                  <p role="status">파일 {wholeFiles}개 전체, 파일 {partialFiles}개의 조각 {hunkCount}개 되돌리기</p>
                </div>
              )}
              {confirming && !restoring && (
                <p role="status">선택한 변경을 되돌릴까요? 아래 파일별 선택을 확인하세요.</p>
              )}
              {!!preview.changes.length && (
                <>
                  <p className="text-muted-foreground">미리보기에서 −는 복원 시 제거되는 줄, +는 복원 시 돌아오는 줄입니다.</p>
                  <ul className="divide-y border-y">
                    {preview.changes.map((change) => (
                      <li key={change.path} className="py-2">
                        <CheckpointFile change={change} undo={undo} disabled={confirming} toggle={toggle} />
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </>
          )}
        </div>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" disabled={restoring} />}>닫기</DialogClose>
          {(preview?.status === "pending" || preview?.status === "conflict" || error) && (
            <Button variant="outline" disabled={restoring} onClick={() => void load()}>다시 확인</Button>
          )}
          {!!selectable.length && (
            <>
              {confirming && <Button variant="outline" disabled={restoring} onClick={() => setConfirming(false)}>선택 수정</Button>}
              <Button variant={confirming ? "destructive" : "default"} disabled={busy || restoring || !undo.size}
                onClick={() => confirming ? void restore() : setConfirming(true)}>
                {confirming ? "선택한 변경 되돌리기" : "복원 선택 확인"}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function CheckpointFile({ change, undo, disabled, toggle }: {
  change: Change;
  undo: Set<string>;
  disabled: boolean;
  toggle: (id: string, clear?: string[]) => void;
}) {
  const whole = undo.has(change.id);
  const hunks = change.hunks ?? [];
  const count = hunks.filter(({ id }) => undo.has(id)).length;
  return (
    <details>
      <summary className="cursor-pointer wrap-anywhere">
        <span className="font-mono">{change.path}</span>
        <span className="text-muted-foreground">
          {" · "}{change.conflict ? "복원 차단" : whole ? restoreLabel[change.action] : count ? "조각 " + count + "개 되돌리기" : "유지"}
        </span>
      </summary>
      <div className="space-y-2 py-2">
        {change.conflict && <p>{change.conflict}</p>}
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={whole} disabled={disabled || !!change.conflict || !change.id}
            aria-label={change.path + " " + restoreLabel[change.action]}
            onChange={() => toggle(change.id, hunks.map(({ id }) => id))} />
          {restoreLabel[change.action]}
        </label>
        {change.metadata && <p className="text-muted-foreground">파일 권한 또는 그룹도 복원합니다.</p>}
        {hunks.length ? (
          <ul>
            {hunks.map(({ id, line, diff }, index) => (
              <li key={id} className="mt-2">
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={whole || undo.has(id)} disabled={disabled || whole || !!change.conflict}
                    aria-label={change.path + " 조각 " + (index + 1) + " 되돌리기"} onChange={() => toggle(id)} />
                  조각 {index + 1} 되돌리기 · 현재 {line}행 부근
                </label>
                <pre className="mt-1 overflow-x-auto bg-muted p-2 text-xs" tabIndex={0}>{diff}</pre>
              </li>
            ))}
          </ul>
        ) : (
          <>
            {change.diff && <pre className="overflow-x-auto bg-muted p-2 text-xs" tabIndex={0}>{change.diff}</pre>}
            {change.truncated && <p className="text-muted-foreground">미리보기 한도를 초과했습니다. 파일 전체만 되돌릴 수 있습니다.</p>}
            {!change.diff && !change.truncated && !change.metadata && <p className="text-muted-foreground">텍스트 줄 변경 없음</p>}
          </>
        )}
      </div>
    </details>
  );
}
