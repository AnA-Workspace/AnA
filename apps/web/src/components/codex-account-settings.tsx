"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  CODEX_HOST_ACCOUNT,
  fetchCodexAccounts,
  removeCodexAccount,
  selectCodexAccount,
  type CodexAccount,
  type CodexAccounts,
} from "@/lib/api";
import { safeMessage } from "@/lib/codex-login";
import { notify } from "@/lib/notify";
import { CodexLoginForm } from "@/components/codex-login-form";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FieldError } from "@/components/ui/field";
import { Skeleton } from "@/components/ui/skeleton";

const errorText = (e: unknown, fallback: string) =>
  safeMessage(e instanceof ApiError ? e.detail : null, fallback);

function accountNote(account: CodexAccount): string {
  const host = account.id === CODEX_HOST_ACCOUNT;
  if (account.available) return host ? "서버에 이미 있던 Codex 로그인" : "ChatGPT로 로그인됨";
  return host ? "서버에 Codex 로그인이 없습니다" : "로그인이 만료되었습니다. 연결 해제 후 다시 추가하세요";
}

/** Which ChatGPT account new Codex runs use. Loads and saves on its own, so a
 *  server without these endpoints costs this section and not the page. */
export function CodexAccountSettings() {
  const [data, setData] = useState<CodexAccounts | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [selecting, setSelecting] = useState<string | null>(null);
  const [target, setTarget] = useState<CodexAccount | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const request = useRef(0);
  const title = useRef<HTMLHeadingElement>(null);
  const removed = useRef(false);

  const load = useCallback(() => {
    const current = ++request.current;
    return fetchCodexAccounts().then(
      (next) => {
        if (request.current !== current) return null;
        setData(next);
        setLoadError(null);
        return next;
      },
      (e) => {
        if (request.current !== current) return null;
        setLoadError(errorText(e, "서버 연결을 확인하고 다시 시도하세요."));
        return null;
      },
    );
  }, []);

  useEffect(() => {
    const counter = request;
    void load();
    return () => {
      counter.current++;
    };
  }, [load]);

  // A finished login may have reloaded the list while a change was in flight;
  // neither answer is then known to be the newer one, so ask again.
  const apply = (next: CodexAccounts, current: number) => {
    if (request.current === current) setData(next);
    else void load();
  };

  const select = async (account: CodexAccount) => {
    setSelecting(account.id);
    setActionError(null);
    const current = ++request.current;
    try {
      const next = await selectCodexAccount(account.id);
      apply(next, current);
      title.current?.focus();
      notify.success(`${account.label} 계정으로 바꿨습니다`, "새로 시작하는 Codex 실행부터 적용됩니다.");
    } catch (e) {
      setActionError(errorText(e, "계정을 바꾸지 못했습니다. 다시 시도하세요."));
      void load();
    } finally {
      setSelecting(null);
    }
  };

  const remove = async () => {
    if (!target) return;
    setRemoving(true);
    setRemoveError(null);
    const current = ++request.current;
    try {
      const next = await removeCodexAccount(target.id);
      apply(next, current);
      removed.current = true;
      setConfirming(false);
      notify.success(`${target.label} 연결을 해제했습니다`);
    } catch (e) {
      setRemoveError(errorText(e, "연결을 해제하지 못했습니다. 다시 시도하세요."));
      void load();
    } finally {
      setRemoving(false);
    }
  };

  const completed = async (label: string) => {
    const before = new Set(data?.accounts.map((account) => account.id));
    title.current?.focus();
    const next = await load();
    const inUse = next !== null && !before.has(next.active_id);
    notify.success(
      `${label} 계정을 연결했습니다`,
      inUse ? "새로 시작하는 Codex 실행부터 이 계정을 씁니다." : "쓰려면 목록에서 선택하세요.",
    );
  };

  const busy = selecting !== null || removing;
  const active = data?.accounts.find((account) => account.id === data.active_id);

  return (
    <section aria-labelledby="codex-accounts-title" className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h2 id="codex-accounts-title" ref={title} tabIndex={-1} className="font-medium outline-none">
          Codex 계정
        </h2>
        <p className="text-muted-foreground">
          선택한 계정은 이 서버의 모든 프로젝트와 사용자에게 적용됩니다. 새로 시작하는 Codex 실행부터
          쓰며, 진행 중인 실행은 바뀌지 않습니다.
        </p>
      </div>

      {loadError ? (
        <Alert variant="destructive">
          <AlertTitle>Codex 계정을 불러오지 못했습니다</AlertTitle>
          <AlertDescription>{loadError}</AlertDescription>
          <Button variant="outline" size="sm" className="mt-2 h-10 w-fit sm:h-7" onClick={() => void load()}>
            다시 불러오기
          </Button>
        </Alert>
      ) : null}
      {actionError ? <FieldError>{actionError}</FieldError> : null}
      {active && !active.available ? (
        <FieldError>사용 중인 계정에 로그인되어 있지 않아 새 Codex 실행이 실패할 수 있습니다.</FieldError>
      ) : null}

      {data ? (
        <>
          <ul aria-label="Codex 계정 목록" className="divide-y divide-border rounded-lg border border-border">
            {data.accounts.map((account) => {
              const inUse = account.id === data.active_id;
              return (
                <li key={account.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5">
                  <div className="min-w-0 flex-1 basis-48">
                    <div className="font-medium break-words">{account.label}</div>
                    <div className="text-xs text-muted-foreground">{accountNote(account)}</div>
                  </div>
                  <div className="flex items-center gap-2">
                    {inUse ? <Badge variant="secondary">사용 중</Badge> : (
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-10 sm:h-7"
                        aria-label={`${account.label} 사용`}
                        disabled={busy || !account.available}
                        onClick={() => void select(account)}
                      >
                        {selecting === account.id ? "바꾸는 중…" : "사용"}
                      </Button>
                    )}
                    {!inUse && account.id !== CODEX_HOST_ACCOUNT ? (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-10 sm:h-7"
                        aria-label={`${account.label} 연결 해제`}
                        disabled={busy}
                        onClick={() => {
                          removed.current = false;
                          setTarget(account);
                          setRemoveError(null);
                          setConfirming(true);
                        }}
                      >
                        연결 해제
                      </Button>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>
          <p className="text-xs text-muted-foreground">
            사용 중인 계정은 다른 계정을 선택한 뒤에 연결 해제할 수 있습니다.
          </p>
          <CodexLoginForm onCompleted={(label) => void completed(label)} onCancelled={() => void load()} />
        </>
      ) : loadError ? null : (
        <div role="status" aria-label="Codex 계정을 불러오는 중">
          <Skeleton className="h-28 w-full" />
        </div>
      )}

      <AlertDialog open={confirming} onOpenChange={(open) => { if (!removing) setConfirming(open); }}>
        <AlertDialogContent finalFocus={() => (removed.current ? title.current : true)}>
          <AlertDialogHeader>
            <AlertDialogTitle className="max-w-full break-words">{target?.label} 연결을 해제할까요?</AlertDialogTitle>
            <AlertDialogDescription>
              이 서버에 저장된 로그인 정보를 지웁니다. 다시 쓰려면 ChatGPT로 로그인해야 합니다.
            </AlertDialogDescription>
          </AlertDialogHeader>
          {removeError ? <FieldError>{removeError}</FieldError> : null}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={removing}>취소</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={removing} onClick={() => void remove()}>
              {removing ? "해제하는 중…" : "연결 해제"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
