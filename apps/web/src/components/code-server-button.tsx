"use client";

import { useEffect, useRef, useState } from "react";
import { LoaderCircleIcon } from "lucide-react";
import { WorkspaceAction } from "@/components/workbench-controls";
import { ApiError } from "@/lib/api";
import { dev } from "@/lib/development";
import { cn } from "@/lib/utils";

function CodeServerIcon({ className }: { className?: string }) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" className={cn("size-4", className)}>
    <path d="M23.15 2.587 18.21.21a1.494 1.494 0 0 0-1.705.29l-9.46 8.63-4.12-3.128a.999.999 0 0 0-1.276.057L.327 7.261A1 1 0 0 0 .326 8.74L3.899 12 .326 15.26a1 1 0 0 0 .001 1.479L1.65 17.94a.999.999 0 0 0 1.276.057l4.12-3.128 9.46 8.63a1.492 1.492 0 0 0 1.704.29l4.942-2.377A1.5 1.5 0 0 0 24 20.06V3.939a1.5 1.5 0 0 0-.85-1.352Zm-5.146 14.861L10.826 12l7.178-5.448v10.896Z" />
  </svg>;
}

function codeServerError(cause: unknown) {
  if (cause instanceof ApiError) {
    if (cause.detail) return cause.detail;
    if (cause.status === 503) return "code-server를 시작하지 못했습니다. 서버 설정을 확인하세요.";
    return `VS Code를 열지 못했습니다. (HTTP ${cause.status})`;
  }
  return "VS Code를 열지 못했습니다. 네트워크 연결을 확인한 뒤 다시 시도하세요.";
}

function closeTab(tab: Window | null) {
  if (!tab) return;
  try {
    if (!tab.closed) tab.close();
  } catch {
    // A tab that has already navigated away cannot be touched again.
  }
}

function validLaunchUrl(value: string) {
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : "";
  } catch {
    return "";
  }
}

function omitReferrer(tab: Window) {
  try {
    const document = tab.document;
    if (!document?.head) return;
    const meta = document.createElement("meta");
    meta.name = "referrer";
    meta.content = "no-referrer";
    document.head.appendChild(meta);
  } catch {
    // The blank tab may already be gone or inaccessible.
  }
}

export function useCodeServerLauncher(workspaceId: string) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fallbackUrl, setFallbackUrl] = useState("");
  const requestSeq = useRef(0);
  const pendingRef = useRef(false);
  const pendingTabRef = useRef<Window | null>(null);

  useEffect(() => () => {
    requestSeq.current += 1;
    closeTab(pendingTabRef.current);
    pendingTabRef.current = null;
    pendingRef.current = false;
  }, [workspaceId]);

  const fail = (message: string) => {
    closeTab(pendingTabRef.current);
    pendingTabRef.current = null;
    pendingRef.current = false;
    setBusy(false);
    setFallbackUrl("");
    setError(message);
  };

  const launch = () => {
    if (pendingRef.current) return;
    const targetWorkspace = workspaceId;
    const seq = ++requestSeq.current;
    pendingRef.current = true;
    setBusy(true);
    setError("");
    setFallbackUrl("");

    // Open the tab inside the user gesture so popup blockers allow it, then
    // navigate it once the server has prepared the one-time launch URL. Passing
    // noopener as a window feature would make window.open return null, so sever
    // the opener and opt out of the Referer header before navigating instead.
    try {
      const tab = window.open("about:blank", "_blank");
      if (tab) {
        try {
          tab.opener = null;
        } catch {
          // The opener may already be unavailable in hardened browsers.
        }
        omitReferrer(tab);
        pendingTabRef.current = tab;
      }
    } catch {
      pendingTabRef.current = null;
    }

    void dev<{ url: string }>(targetWorkspace, "/code-server", { method: "POST" })
      .then((result) => {
        if (seq !== requestSeq.current) return;
        const url = typeof result?.url === "string" ? validLaunchUrl(result.url) : "";
        if (!url) {
          fail("VS Code 실행 주소를 받지 못했습니다.");
          return;
        }

        const currentTab = pendingTabRef.current;
        pendingTabRef.current = null;
        if (currentTab && !currentTab.closed) {
          try {
            currentTab.location.href = url;
            pendingRef.current = false;
            setBusy(false);
            setError("");
            setFallbackUrl("");
            return;
          } catch {
            // Fall through to the visible fallback link below.
            closeTab(currentTab);
          }
        }

        pendingRef.current = false;
        setBusy(false);
        setError("");
        setFallbackUrl(url);
      })
      .catch((cause) => {
        if (seq !== requestSeq.current) return;
        fail(codeServerError(cause));
      });
  };

  return { busy, error, fallbackUrl, launch };
}

export function CodeServerButton({ busy, onClick }: { busy: boolean; onClick: () => void }) {
  return <WorkspaceAction caption="VS Code에서 열기 (code-server)" aria-label="VS Code에서 열기"
    aria-busy={busy || undefined} variant="ghost" size="icon-sm" className="size-8"
    disabled={busy} onClick={onClick}>
    {busy
      ? <LoaderCircleIcon className="motion-safe:animate-spin" />
      : <CodeServerIcon />}
  </WorkspaceAction>;
}
