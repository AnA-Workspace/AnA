"use client";

import { useEffect, useImperativeHandle, useRef, useState, useSyncExternalStore, type ReactNode, type Ref, type SetStateAction } from "react";
import { Attachment01Icon } from "@hugeicons/core-free-icons";
import { FileIcon, QuoteIcon, XIcon } from "lucide-react";
import Link from "next/link";
import ContextMeter from "@/components/react-bits/ContextMeter";
import PromptBar, { type PromptBarModel, type PromptBarSendDetail } from "@/components/react-bits/PromptBar";
import { Command, CommandDialog, CommandEmpty, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Button } from "@/components/ui/button";
import { AGENTS, AGENT_LABELS, type AgentChoice } from "@/components/ui/agent-toggle";
import { useWorkspacePaths } from "@/hooks/use-workspace-paths";
import { COMPOSER_ROUTING_CHANGED, fetchComposerRouting, type ComposerRouting, type ConversationContext } from "@/lib/api";
import { readChatDraft, subscribeStagedChatDraft, writeChatDraft } from "@/lib/chat-draft";
import { cn } from "@/lib/utils";

const PROMPT_RADIUS = 22;
const FILE_SOURCES = [{
  key: "files", name: "파일 경로 삽입", description: "워크스페이스 파일 검색",
  icon: Attachment01Icon, attach: true,
}];
const COMMANDS = [{
  key: "summarize", name: "/summarize",
  description: "이 대화를 요약하는 요청을 입력합니다",
  prompt: "지금까지 대화에서 결정된 내용과 남은 작업을 요약해줘.",
}];

type Recognition = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  abort: () => void;
};

function getRecognition() {
  const browser = window as Window & { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition };
  const recognition = browser.SpeechRecognition ?? browser.webkitSpeechRecognition;
  return recognition ?? null;
}

const noSubscription = () => () => {};
const noRecognition = () => null;

export type ComposerHandle = {
  fill: (text: string) => void;
  quoteReply: (text: string) => void;
};

function buildPrompt(text: string, quote?: string, paths?: string) {
  const block = quote?.split("\n").map((line) => `> ${line}`).join("\n");
  return [block, text, paths].filter(Boolean).join("\n\n");
}

function isAgentChoice(agent: string | undefined): agent is AgentChoice {
  return agent === "auto" || AGENTS.some((name) => name === agent);
}

export function Composer({
  ref, sessionId, workspaceId, preferredAgent, connectionVersion, onRoutingTier, onSubmit,
  onCancel, streaming, connected, placeholder, context, pending,
}: {
  ref?: Ref<ComposerHandle>;
  sessionId: string;
  /** The checkout the explorer shows, which several conversations can share. */
  workspaceId: string;
  preferredAgent: AgentChoice;
  connectionVersion: number;
  onRoutingTier: (tier: string) => void;
  onSubmit: (text: string, agent: AgentChoice, tier: string) => Promise<boolean>;
  onCancel: () => void;
  streaming: boolean;
  connected: boolean;
  placeholder: string;
  context: ConversationContext | null;
  /** Requests waiting for the current turn, shown above the quote. */
  pending?: ReactNode;
}) {
  const [value, setValue] = useState(() => readChatDraft(sessionId));
  const [quote, setQuote] = useState<{ text: string } | null>(null);
  const draftRef = useRef(value);
  const tierStorageKey = `ana:chat-routing-tier:${sessionId}`;
  // The saved value cannot affect the initial markup: tiers load after hydration.
  const [savedTier, setSavedTier] = useState(() => {
    try { return localStorage.getItem(tierStorageKey); }
    catch { return null; }
  });
  const [routing, setRouting] = useState<ComposerRouting & { version: number }>();
  const [sendState, setSendState] = useState<"idle" | "sending" | "sent" | "failed">("idle");
  const [pickingFile, setPickingFile] = useState(false);
  const [voiceError, setVoiceError] = useState(false);
  const [fileQuery, setFileQuery] = useState("");
  const files = useWorkspacePaths(sessionId, fileQuery, pickingFile);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileSelection = useRef<((path?: string) => void) | null>(null);
  const recognition = useRef<Recognition>(null);
  const RecognitionClass = useSyncExternalStore(noSubscription, getRecognition, noRecognition);

  useEffect(() => {
    let active = true;
    let request = 0;
    const load = () => {
      const id = ++request;
      void fetchComposerRouting().then((data) => {
        if (active && id === request) setRouting({ ...data, version: connectionVersion });
      }).catch(() => {});
    };
    load();
    window.addEventListener(COMPOSER_ROUTING_CHANGED, load);
    window.addEventListener("focus", load);
    return () => {
      active = false;
      window.removeEventListener(COMPOSER_ROUTING_CHANGED, load);
      window.removeEventListener("focus", load);
    };
  }, [connectionVersion]);

  useEffect(() => () => {
    fileSelection.current?.();
    if (recognition.current) {
      recognition.current.onerror = null;
      recognition.current.abort();
    }
  }, []);

  useEffect(() => subscribeStagedChatDraft(sessionId, (draft) => {
    draftRef.current = draft;
    setValue(draft);
  }), [sessionId]);

  const setDraft = (update: SetStateAction<string>) => {
    const next = typeof update === "function" ? update(draftRef.current) : update;
    draftRef.current = next;
    setValue(next);
    writeChatDraft(sessionId, next);
    setSendState((state) => state === "failed" ? "idle" : state);
  };

  useImperativeHandle(ref, () => ({
    fill(text) {
      setDraft(text);
      textareaRef.current?.focus();
    },
    quoteReply(text) {
      setQuote({ text });
      setSendState((state) => state === "failed" ? "idle" : state);
      textareaRef.current?.focus({ preventScroll: true });
    },
  }));

  const routes = routing?.lead ?? [];
  const activeRequestTokens = context?.request_tokens ?? 0;
  const tiers = routing?.tiers ?? [];
  const configured = tiers.filter((tier) => routes.some((route) => route.tier === tier));
  const offeredTiers = configured.length ? tiers.slice(tiers.indexOf(configured[0])) : [];
  const defaultTier = configured.includes("Medium") ? "Medium" : configured[0];
  // Keep the picker visible during reconnect, but wait for fresh offers before replaying a choice.
  const explicitTier = routing?.version === connectionVersion && savedTier && offeredTiers.includes(savedTier)
    ? savedTier : null;
  useEffect(() => {
    if (connected && explicitTier) onRoutingTier(explicitTier);
  }, [connected, explicitTier, onRoutingTier]);

  const rememberTier = (tier: string) => {
    setSavedTier(tier);
    try { localStorage.setItem(tierStorageKey, tier); }
    catch { /* The selection still works when storage is unavailable. */ }
  };
  const agents = AGENTS.filter((agent) => (routing?.agents ?? AGENTS).includes(agent));
  const adapters = [
    { key: "auto", name: "자동 CLI" },
    ...agents.map((agent) => ({ key: agent, name: AGENT_LABELS[agent] })),
  ];

  const describeRoute = (adapter: PromptBarModel | undefined, effort: string) => {
    const fallback = tiers.slice(0, tiers.indexOf(effort) + 1).reverse();
    for (const tier of fallback) {
      const options = routes.filter((route) => route.tier === tier);
      const route = (tier === effort ? options.find((item) => item.agent === adapter?.key) : undefined) ?? options[0];
      if (!route) continue;
      const agent = isAgentChoice(route.agent) && route.agent !== "auto" ? AGENT_LABELS[route.agent] : route.agent;
      return [tier === effort ? "우선 후보" : tier, agent, route.model ?? "기본 모델", route.effort].filter(Boolean).join(" · ");
    }
    return "설정에서 이 단계의 CLI를 지정하세요";
  };

  const pickFile = () => new Promise<string | undefined>((resolve) => {
    fileSelection.current = resolve;
    setFileQuery("");
    setPickingFile(true);
  });

  const closeFiles = (path?: string) => {
    fileSelection.current?.(path);
    fileSelection.current = null;
    setPickingFile(false);
  };

  const dictate = () => new Promise<string | undefined>((resolve) => {
    if (!RecognitionClass) return resolve(undefined);
    const instance = new RecognitionClass();
    recognition.current = instance;
    setVoiceError(false);
    instance.lang = "ko-KR";
    instance.continuous = false;
    instance.interimResults = false;
    instance.onresult = (event) => resolve(event.results[0]?.[0]?.transcript);
    instance.onerror = () => { setVoiceError(true); resolve(undefined); };
    instance.onend = () => {
      if (recognition.current === instance) recognition.current = null;
      resolve(undefined);
    };
    try { instance.start(); } catch { instance.onerror?.(); }
  });

  const submit = async (text: string, { attachments, model, effort }: PromptBarSendDetail) => {
    const agent = isAgentChoice(model?.key) ? model.key : preferredAgent;
    const tier = configured.length ? effort ?? "" : "";
    const paths = attachments.map((path) => `@${/\s/.test(path) ? JSON.stringify(path) : path}`);
    const message = buildPrompt(text, quote?.text, paths.join(" "));
    setSendState("sending");
    try {
      const accepted = await onSubmit(message, agent, tier);
      if (accepted && quote) setQuote((current) => current === quote ? null : current);
      setSendState(accepted ? "sent" : "failed");
      return accepted;
    } catch {
      setSendState("failed");
      return false;
    }
  };

  const hasPanel = Boolean(pending || quote);

  return (
    // With a panel the column may shrink, so a short pane scrolls the panel
    // instead of pushing the input off screen. pt-11 keeps the meter in view.
    <div className={cn("conversation-column flex flex-col pb-[max(0.875rem,env(safe-area-inset-bottom))]",
      hasPanel ? "min-h-0" : "shrink-0", hasPanel && context ? "pt-11" : "pt-3")}>
      <div className={cn("relative flex flex-col", hasPanel && "min-h-0")}>
        {context && (
          <ContextMeter
            title="대화 컨텍스트 예산"
            items={[
              { label: "최근 대화", tokens: context.recent_tokens },
              { label: "압축된 대화", tokens: context.summary_tokens },
              { label: "작성 중인 메시지", tokens: Math.ceil(new TextEncoder().encode(
                buildPrompt(value.trim(), quote?.text),
              ).length / 3) },
              ...(activeRequestTokens > 0 ? [{ label: "처리 중인 메시지", tokens: activeRequestTokens }] : []),
            ]}
            limit={context.limit}
            color="var(--popover-foreground)"
            surfaceColor="var(--popover)"
            radius={12}
            className="absolute bottom-full right-0 z-10 bg-background/95"
          />
        )}
        {hasPanel && (
          <div data-slot="composer-panel" className="relative z-10 flex min-h-0 flex-col border border-b-0 bg-muted"
            style={{
              borderRadius: `${PROMPT_RADIUS}px ${PROMPT_RADIUS}px 0 0`,
              marginBottom: -PROMPT_RADIUS,
              paddingBottom: PROMPT_RADIUS,
            }}>
            <div className="min-h-0 divide-y overflow-y-auto px-4 py-1">
              {pending}
              {quote && (
                <figure aria-label="답변 인용" className="flex min-w-0 items-start gap-2 py-1">
                  <QuoteIcon aria-hidden="true" className="mt-3.5 size-4 shrink-0 text-muted-foreground" />
                  <blockquote tabIndex={0} className="my-1 max-h-[min(6rem,20dvh)] min-w-0 flex-1 overflow-auto py-1.5 text-sm whitespace-pre-wrap wrap-anywhere">
                    {quote.text}
                  </blockquote>
                  <Button type="button" size="icon" variant="ghost" className="-mr-2 size-11 shrink-0" aria-label="인용 제거"
                    onClick={() => {
                      setQuote(null);
                      textareaRef.current?.focus({ preventScroll: true });
                    }}>
                    <XIcon aria-hidden="true" />
                  </Button>
                </figure>
              )}
            </div>
          </div>
        )}
        <PromptBar
          className="prompt-bar--ana z-20 shrink-0"
          radius={PROMPT_RADIUS}
          draft={value}
          setDraft={setDraft}
          inputRef={textareaRef}
          placeholder={placeholder}
          sources={FILE_SOURCES}
          commands={COMMANDS}
          models={adapters}
          defaultModel={preferredAgent}
          efforts={offeredTiers}
          defaultEffort={defaultTier}
          effort={savedTier}
          onEffortChange={rememberTier}
          describeRoute={describeRoute}
          connected={connected}
          hasQuote={quote !== null}
          busy={streaming}
          onSend={submit}
          onStop={onCancel}
          pathDropWorkspace={workspaceId}
          onAttach={pickFile}
          onDictate={RecognitionClass ? dictate : undefined}
          onCancelDictate={() => {
            if (recognition.current) {
              recognition.current.onerror = null;
              recognition.current.abort();
            }
          }}
          background="var(--card)"
          color="var(--card-foreground)"
          menuBackground="var(--popover)"
          sparkEffect
          maxRows={5}
        />
      </div>
      <p role="status" className="mt-1 min-h-4 shrink-0 px-2 text-xs text-muted-foreground">
        {!connected ? "연결 중 · 초안 저장됨" : sendState === "sending" ? "보내는 중…" :
          sendState === "failed" ? "전송 실패 · 다시 보내기" :
          voiceError ? "음성 인식을 시작하지 못했습니다. 마이크 권한과 브라우저 설정을 확인하세요." :
          streaming ? "현재 작업이 끝나면 이어서 보냅니다" : routing && !configured.length ?
            <Link href="/settings" className="underline underline-offset-2">단계별 CLI 설정</Link>
            : context?.compacted ? "오래된 대화는 압축해서 이어갑니다." : ""}
      </p>
      {pickingFile && <CommandDialog open onOpenChange={(open) => { if (!open) closeFiles(); }}
        title="파일 경로 삽입" description="작업 공간에서 파일을 찾아 메시지에 경로를 추가합니다.">
        <Command shouldFilter={false} label="메시지에 파일 경로 삽입" className="workbench-command">
          <CommandInput value={fileQuery} onValueChange={setFileQuery} placeholder="삽입할 파일 검색" />
          <CommandList>
            <CommandEmpty>{files.loading ? "검색 중…" : files.error ? "파일을 검색하지 못했습니다." :
              fileQuery.trim() ? "검색 결과가 없습니다." : "파일 이름이나 경로를 입력하세요."}</CommandEmpty>
            {files.paths.map((path) => (
              <CommandItem key={path} value={path} className="workbench-touch" onSelect={() => closeFiles(path)}>
                <FileIcon /><span className="min-w-0 truncate font-mono text-xs">{path}</span>
              </CommandItem>
            ))}
          </CommandList>
        </Command>
      </CommandDialog>}
    </div>
  );
}
