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

type Preview = {
  status: string;
  reason: string;
  omissions: string;
  changes: { path: string; action: "create" | "modify" | "delete"; diff: string; truncated: boolean }[];
};

const actionLabel = { create: "생성", modify: "수정", delete: "삭제" };

export function MessageCheckpointAction({ threadId, checkpointId, busy }: {
  threadId: string;
  checkpointId: string;
  busy: boolean;
}) {
  const path = `/threads/${encodeURIComponent(threadId)}/checkpoints/${encodeURIComponent(checkpointId)}`;
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState("");
  const [restored, setRestored] = useState(0);

  async function load() {
    setLoading(true);
    setPreview(null);
    setError("");
    setRestored(0);
    try {
      setPreview(await api<Preview>(path, { cache: "no-store" }));
    } catch (cause) {
      setError(cause instanceof ApiError && cause.detail ? cause.detail : "미리보기를 불러오지 못했습니다.");
    } finally {
      setLoading(false);
    }
  }

  async function restore() {
    setRestoring(true);
    setError("");
    try {
      const result = await api<{ restored: number }>(`${path}/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirmed: true }),
      });
      setRestored(result.restored);
      setPreview(null);
      publishWorkspaceChange({ files: "all" });
    } catch (cause) {
      setError(cause instanceof ApiError && cause.detail ? cause.detail : "복원 결과를 확인하지 못했습니다. 미리보기를 다시 열어 상태를 확인하세요.");
      setPreview(null);
      publishWorkspaceChange({ files: "all" });
    } finally {
      setRestoring(false);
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
      <DialogContent className="sm:max-w-xl" showCloseButton={false}>
        <DialogHeader>
          <DialogTitle>이 메시지의 코드 복원</DialogTitle>
          <DialogDescription>
            아래 파일의 내용을 이 메시지가 실행되기 직전으로 돌립니다. 이후 변경과 충돌하면 복원이 중단됩니다.
          </DialogDescription>
        </DialogHeader>
        {loading && <p role="status">변경 파일 확인 중…</p>}
        {restoring && <p role="status">파일 복원 중…</p>}
        {error && <p role="alert">{error}</p>}
        {restored > 0 && <p role="status">파일 {restored}개를 복원했습니다.</p>}
        {preview && (
          <>
            <p className="text-muted-foreground">{preview.omissions}</p>
            {preview.reason && <p role="status">{preview.reason}</p>}
            {preview.status === "ready" && !preview.changes.length && <p>복원할 파일 변경이 없습니다.</p>}
            {!!preview.changes.length && (
              <ul className="max-h-[48vh] min-w-0 space-y-2 overflow-auto rounded-md border p-3">
                {preview.changes.map((change) => (
                  <li key={change.path} className="min-w-0">
                    <details>
                      <summary className="cursor-pointer wrap-anywhere">
                        {actionLabel[change.action]} · <span className="font-mono">{change.path}</span>
                      </summary>
                      {change.diff && <pre className="my-2 overflow-x-auto rounded bg-muted p-2 text-xs">{change.diff}</pre>}
                      {change.truncated && <p className="text-muted-foreground">미리보기 길이 제한으로 일부가 생략되었습니다.</p>}
                      {!change.diff && !change.truncated && <p className="text-muted-foreground">텍스트 줄 변경 없음</p>}
                    </details>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
        <DialogFooter>
          <DialogClose render={<Button variant="outline" disabled={restoring} />}>닫기</DialogClose>
          {(preview?.status === "pending" || preview?.status === "conflict" || error) && (
            <Button variant="outline" onClick={() => void load()}>다시 확인</Button>
          )}
          {preview?.status === "ready" && !!preview.changes.length && (
            <Button variant="destructive" disabled={busy || restoring} onClick={() => void restore()}>
              전체 파일 변경 복원
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
