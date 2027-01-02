"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { CopyIcon, ExternalLinkIcon } from "lucide-react";
import { ApiError, cancelCodexLogin, fetchCodexLoginStatus, startCodexLogin } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { remainingLabel, safeMessage, trustedVerificationUrl } from "@/lib/codex-login";
import { notify } from "@/lib/notify";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button, buttonVariants } from "@/components/ui/button";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

const POLL_MS = 2000;
const POLL_TIMEOUT_MS = 10_000;

type Pending = { phase: "pending"; id: string; url: string; code: string; deadline: number };
type Login =
  | { phase: "idle"; cancelled?: boolean }
  | { phase: "starting" }
  | Pending
  | { phase: "ended"; title: string; message: string };

const EXPIRED: Login = {
  phase: "ended",
  title: "코드가 만료되었습니다",
  message: "다시 시도하면 새 코드를 받습니다.",
};

const failed = (message: string): Login => ({
  phase: "ended",
  title: "로그인하지 못했습니다",
  message,
});

/** One ChatGPT device login at a time.
 *
 *  The code and login id live only in this component. Leaving the screen
 *  cancels the attempt, because nothing would be left to finish it. */
export function CodexLoginForm({
  onCompleted,
  onCancelled,
}: {
  onCompleted: (label: string) => void;
  onCancelled: () => void;
}) {
  const [label, setLabel] = useState("");
  const [login, setLogin] = useState<Login>({ phase: "idle" });
  // `turn` tells a late answer that its attempt was already given up.
  const attempt = useRef<{ turn: number; id: string | null }>({ turn: 0, id: null });

  const input = useRef<HTMLInputElement>(null);

  const abandon = useCallback(() => {
    const id = attempt.current.id;
    attempt.current = { turn: attempt.current.turn + 1, id: null };
    return id ? cancelCodexLogin(id) : Promise.resolve();
  }, []);

  useEffect(() => {
    const leave = () => {
      void abandon().catch(() => {});
      setLogin({ phase: "idle" });
    };
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      void abandon().catch(() => {});
    };
  }, [abandon]);

  const start = async () => {
    const name = label.trim();
    if (!name) return;
    const turn = ++attempt.current.turn;
    setLogin({ phase: "starting" });
    try {
      const started = await startCodexLogin(name);
      if (attempt.current.turn !== turn) {
        void cancelCodexLogin(started.login_id).catch(() => {});
        return;
      }
      attempt.current.id = started.login_id;
      const url = trustedVerificationUrl(started.verification_url);
      if (!url) {
        void abandon().catch(() => {});
        setLogin(failed("인증 주소가 OpenAI 주소가 아니어서 로그인을 중단했습니다."));
        return;
      }
      setLogin({
        phase: "pending",
        id: started.login_id,
        url,
        code: started.user_code,
        deadline: Date.now() + started.expires_in * 1000,
      });
    } catch (e) {
      if (attempt.current.turn !== turn) return;
      setLogin(failed(safeMessage(
        e instanceof ApiError ? e.detail : null,
        "로그인을 시작하지 못했습니다. 서버 연결을 확인하고 다시 시도하세요.",
      )));
    }
  };

  const cancel = async () => {
    setLogin({ phase: "idle", cancelled: true });
    input.current?.focus();
    try {
      await abandon();
    } catch {
      notify.error("취소 요청을 보내지 못했습니다", "코드는 만료 시간이 지나면 쓸 수 없습니다.");
    }
    // Approval may have landed just before the cancel did.
    onCancelled();
  };

  const settle = (next: Login, cancelRemote: boolean) => {
    if (cancelRemote) void abandon().catch(() => {});
    else attempt.current.id = null;
    setLogin(next);
  };

  const complete = () => {
    settle({ phase: "idle" }, false);
    setLabel("");
    onCompleted(label.trim());
  };

  if (login.phase === "pending") {
    return (
      <PendingLogin
        key={login.id}
        login={login}
        label={label.trim()}
        onCancel={() => void cancel()}
        onComplete={complete}
        onExpire={() => settle(EXPIRED, true)}
        onFail={(message) => settle(failed(message), true)}
      />
    );
  }

  const starting = login.phase === "starting";
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        void start();
      }}
    >
      {login.phase === "ended" ? (
        <Alert variant="destructive">
          <AlertTitle>{login.title}</AlertTitle>
          <AlertDescription>{login.message}</AlertDescription>
        </Alert>
      ) : null}
      <Field>
        <FieldLabel htmlFor="codex-account-label">추가할 계정 이름</FieldLabel>
        <div className="flex flex-col gap-2 sm:flex-row">
          <Input
            ref={input}
            id="codex-account-label"
            // The pending view took the focused button with it.
            autoFocus={login.phase === "ended" || (login.phase === "idle" && login.cancelled)}
            className="h-10 sm:h-8 sm:max-w-xs"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            placeholder="예: 회사 계정"
            maxLength={40}
            autoComplete="off"
            readOnly={starting}
            aria-describedby="codex-account-label-help"
          />
          <Button type="submit" className="h-10 sm:h-8" disabled={starting || !label.trim()}>
            {starting ? "코드 받는 중…" : login.phase === "ended" ? "다시 시도" : "ChatGPT로 로그인"}
          </Button>
          {starting ? (
            <Button type="button" variant="outline" className="h-10 sm:h-8" onClick={() => void cancel()}>
              취소
            </Button>
          ) : null}
        </div>
        <FieldDescription id="codex-account-label-help">
          목록에서 계정을 구분하는 이름입니다.
        </FieldDescription>
      </Field>
    </form>
  );
}

function PendingLogin({
  login,
  label,
  onCancel,
  onComplete,
  onExpire,
  onFail,
}: {
  login: Pending;
  label: string;
  onCancel: () => void;
  onComplete: () => void;
  onExpire: () => void;
  onFail: (message: string) => void;
}) {
  const { id, deadline } = login;
  const [remaining, setRemaining] = useState(() => deadline - Date.now());
  const [unreachable, setUnreachable] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const handlers = useRef({ onComplete, onExpire, onFail });

  useEffect(() => {
    handlers.current = { onComplete, onExpire, onFail };
  });

  useEffect(() => heading.current?.focus(), []);

  useEffect(() => {
    const timer = setInterval(() => setRemaining(deadline - Date.now()), 1000);
    return () => clearInterval(timer);
  }, [deadline]);

  useEffect(() => {
    const stopped = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    const poll = async () => {
      // Read before asking, so an approval in the last second still counts.
      const last = Date.now() >= deadline;
      try {
        const signal = AbortSignal.any([stopped.signal, AbortSignal.timeout(POLL_TIMEOUT_MS)]);
        const { status, message } = await fetchCodexLoginStatus(id, signal);
        if (stopped.signal.aborted) return;
        setUnreachable(false);
        if (status === "completed") return handlers.current.onComplete();
        if (status === "expired") return handlers.current.onExpire();
        if (status === "failed") {
          return handlers.current.onFail(safeMessage(message, "ChatGPT 인증이 완료되지 않았습니다."));
        }
      } catch (e) {
        if (stopped.signal.aborted) return;
        if (e instanceof ApiError && e.status < 500) {
          return handlers.current.onFail(
            safeMessage(e.detail, "서버에서 이 로그인을 찾을 수 없습니다."),
          );
        }
        setUnreachable(true);
      }
      if (last) return handlers.current.onExpire();
      timer = setTimeout(poll, Math.min(POLL_MS, Math.max(0, deadline - Date.now())));
    };

    timer = setTimeout(poll, POLL_MS);
    return () => {
      stopped.abort();
      clearTimeout(timer);
    };
  }, [id, deadline]);

  const copy = async () => {
    if (await copyText(login.code)) notify.success("코드를 복사했습니다");
    else notify.error("코드를 복사하지 못했습니다", "화면의 코드를 직접 입력하세요.");
  };

  return (
    <section aria-labelledby="codex-login-title" className="flex flex-col gap-3 rounded-lg border border-border p-3">
      <h3 id="codex-login-title" ref={heading} tabIndex={-1} className="font-medium break-words outline-none">
        {label} 로그인
      </h3>
      <p className="text-muted-foreground">
        OpenAI 인증 페이지를 열고 ChatGPT에 로그인한 뒤 아래 코드를 입력하세요.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <code aria-label="기기 코드" className="rounded-md bg-muted px-3 py-1.5 font-mono text-lg tracking-wider break-all select-all">
          {login.code}
        </code>
        <Button variant="outline" className="h-10 sm:h-8" onClick={() => void copy()}>
          <CopyIcon data-icon="inline-start" />
          코드 복사
        </Button>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row">
        <a
          href={login.url}
          target="_blank"
          rel="noopener noreferrer"
          className={buttonVariants({ className: "h-10 sm:h-8" })}
        >
          OpenAI 인증 페이지 열기
          <ExternalLinkIcon data-icon="inline-end" />
        </a>
        <Button variant="outline" className="h-10 sm:h-8" onClick={onCancel}>
          로그인 취소
        </Button>
      </div>
      <div className="flex flex-wrap gap-x-3 text-muted-foreground">
        <span role="status">
          {unreachable ? "서버에 연결할 수 없어 다시 확인하는 중입니다." : "인증을 기다리는 중입니다."}
        </span>
        <span className="tabular-nums">남은 시간 {remainingLabel(remaining)}</span>
      </div>
      <p className="text-xs text-muted-foreground">
        코드를 다른 사람에게 알려주지 마세요. 인증이 끝날 때까지 이 설정 화면을 열어 두세요. 다른
        화면으로 이동하거나 새로고침하면 로그인이 취소됩니다.
      </p>
    </section>
  );
}
