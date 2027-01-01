"use client";

import { useEffect, useEffectEvent, useRef, useState, type ComponentProps, type ComponentType, type ReactNode } from "react";
import { BellIcon, PanelRightCloseIcon, PanelRightOpenIcon, SearchIcon, SquareTerminalIcon } from "lucide-react";
import { WorkspaceCommandMenu } from "@/components/workspace-command-menu";
import { PendingList } from "@/components/workspace-task-status";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { pendingRequests, type PendingRequest } from "@/lib/development";
import { PaneHost } from "@/components/pane-host";
import { SessionSidebar } from "@/components/session-sidebar";
import { useTabs } from "@/components/tabs";
import { WorkspaceFilesSidebar, useExplorerDocked, type ExplorerView } from "@/components/workspace-files-sidebar";
import { WorkspaceIcon } from "@/components/workspace-icon";
import { useShellMeta } from "@/components/shell-meta";
import { TerminalPanel } from "@/components/terminal-panel";
import type { UsageBar } from "@/components/usage-bar";
import { WorkspaceAction } from "@/components/workbench-controls";
import { SidebarInset, SidebarProvider, SidebarTrigger } from "@/components/ui/sidebar";
import { usePaneMode } from "@/hooks/use-pane-mode";
import { useWorkspaces } from "@/hooks/use-workspaces";
import { shortPath } from "@/lib/format";
import { findLeaf } from "@/lib/panes";

const Sidebar: ComponentType<{ usage?: ComponentProps<typeof UsageBar> }> = SessionSidebar;
const SHELL_SHORTCUT = "ana:shell-shortcut";

function shellShortcut(event: KeyboardEvent): "terminal" | "search" | undefined {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "k") return "search";
  // By position: Korean keyboards type ₩ on this key.
  if (event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey && event.code === "Backquote") return "terminal";
}

function WorkspaceWindow({ children }: { children: ReactNode }) {
  const meta = useShellMeta();
  const { activeHref, workspaceId, open, describeWorkspaces, tabs, panes, focusedPane } = useTabs();
  const { workspaces } = useWorkspaces();
  const docked = useExplorerDocked();
  const [desktopOpen, setDesktopOpen] = useState(true);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [view, setView] = useState<ExplorerView>("files");
  const selection = workspaces?.find((item) => item.id === workspaceId);
  const workspace = selection?.conversation_of
    ? workspaces?.find((item) => item.id === selection.conversation_of)
    : selection;
  const [searchOpen, setSearchOpen] = useState(false);
  const [pendingOpen, setPendingOpen] = useState(false);
  const [pending, setPending] = useState<PendingRequest[]>([]);
  // Per workspace: opening one starts a shell there, so a switch must not.
  const [terminals, setTerminals] = useState<Record<string, { open: boolean; opened: number }>>({});
  const [terminalSize, setTerminalSize] = useState(40);
  const terminalButton = useRef<HTMLButtonElement>(null);
  const terminalOpen = Boolean(workspace && terminals[workspace.id]?.open);

  const toggleTerminal = () => {
    if (!workspace) return;
    // The collapsed panel would otherwise take the keyboard focus with it.
    if (terminalOpen && document.activeElement?.closest('[data-slot="terminal-panel"]')) terminalButton.current?.focus();
    setTerminals((current) => {
      const { open = false, opened = 0 } = current[workspace.id] ?? {};
      return { ...current, [workspace.id]: { open: !open, opened: open ? opened : opened + 1 } };
    });
  };
  const onTerminalShortcut = useEffectEvent(toggleTerminal);

  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      const action = shellShortcut(event);
      if (!action) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      if (action === "terminal") onTerminalShortcut();
      else setSearchOpen((open) => !open);
    };
    const fromPane = (event: MessageEvent) => {
      if (event.origin !== window.location.origin || event.data?.type !== SHELL_SHORTCUT) return;
      const knownPane = [...document.querySelectorAll<HTMLIFrameElement>('[data-slot="pane-frame"]')]
        .some((frame) => frame.contentWindow === event.source);
      if (!knownPane) return;
      if (event.data.action === "terminal") onTerminalShortcut();
      else if (event.data.action === "search") setSearchOpen((open) => !open);
    };
    // Capture before xterm consumes keys.
    window.addEventListener("keydown", shortcut, true);
    window.addEventListener("message", fromPane);
    return () => {
      window.removeEventListener("keydown", shortcut, true);
      window.removeEventListener("message", fromPane);
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      if (document.visibilityState === "visible") {
        void pendingRequests(controller.signal).then(({ requests }) => setPending(requests)).catch(() => {});
      }
    };
    refresh();
    const timer = window.setInterval(refresh, 6500);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  const project = workspace?.parent_id ? workspaces?.find((item) => item.id === workspace.parent_id) : workspace;
  const explorerOpen = docked ? desktopOpen : mobileOpen;
  const setExplorerOpen = docked ? setDesktopOpen : setMobileOpen;
  const explorerLabel = explorerOpen ? "프로젝트 탐색기 닫기" : "프로젝트 탐색기 열기";

  useEffect(() => {
    if (!workspaces) return;
    const byId = new Map(workspaces.map((item) => [item.id, item]));
    const baseBranches = new Map(workspaces.filter((item) => item.parent_id && item.base_branch)
      .map((item) => [item.parent_id, item.base_branch]));
    describeWorkspaces(workspaces.map((item) => {
      const checkout = item.conversation_of ? byId.get(item.conversation_of) : item;
      const root = checkout?.parent_id ? byId.get(checkout.parent_id) : checkout;
      return { id: item.id, scopeId: checkout?.id, name: item.conversation_of ? item.name : root?.name ?? item.name,
        icon: root?.icon ?? item.icon,
        detail: checkout?.branch || baseBranches.get(item.id) || shortPath(item.path) };
    }));
  }, [workspaces, describeWorkspaces]);

  const chatHref = workspace && `/${encodeURIComponent(selection?.id ?? workspace.id)}`;
  // The conversation's own tab already names the workspace. Mid-navigation the
  // tabs are a step ahead of the address, so nothing is decided until they agree.
  const chatClosed = findLeaf(panes, focusedPane)?.active === activeHref && !tabs.some((tab) => tab.href === chatHref);

  const leading = <>
    <SidebarTrigger aria-label="프로젝트 목록 열기 또는 닫기" className="workbench-touch size-9 shrink-0 max-md:min-w-9" />
    {project && chatHref && chatClosed && <button type="button" onClick={() => open(chatHref)}
      aria-label={`${project.name} 대화 열기`} title={`${project.name} 대화 열기`}
      className="workspace-action workbench-touch flex h-8 min-w-0 items-center justify-center gap-1.5 rounded-md px-1.5 text-sm font-medium hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-md:min-w-9">
      <WorkspaceIcon icon={project.icon} className="size-4 shrink-0" />
      <span className="hidden max-w-40 truncate md:inline">{project.name}</span>
    </button>}
  </>;

  const trailing = <div className="flex items-center sm:gap-0.5" role="group" aria-label="작업 공간 바로가기">
    <WorkspaceAction caption="빠른 이동" shortcut="Ctrl/⌘ K" variant="ghost" size="icon" className="max-md:min-w-9"
      onClick={() => setSearchOpen(true)}><SearchIcon /></WorkspaceAction>
    {pending.length > 0 && <WorkspaceAction caption={`입력 대기 ${pending.length}건`} variant="secondary" size="icon" className="max-md:min-w-9"
      onClick={() => setPendingOpen(true)}><BellIcon className="motion-safe:origin-top motion-safe:animate-[workbench-enter_160ms_ease-out]" /></WorkspaceAction>}
    {workspace && <>
      <WorkspaceAction ref={terminalButton} caption={terminalOpen ? "터미널 닫기" : "터미널 열기"} shortcut="Ctrl `"
        variant={terminalOpen ? "secondary" : "ghost"} size="icon" className="max-md:min-w-9"
        aria-expanded={terminalOpen} aria-controls={terminalOpen ? `terminal-${workspace.id}` : undefined}
        onClick={toggleTerminal}><SquareTerminalIcon /></WorkspaceAction>
      <WorkspaceAction caption={explorerLabel} variant={explorerOpen ? "secondary" : "ghost"} size="icon" className="max-md:min-w-9"
        aria-expanded={explorerOpen} onClick={() => setExplorerOpen(!explorerOpen)}>
        {explorerOpen ? <PanelRightCloseIcon /> : <PanelRightOpenIcon />}
      </WorkspaceAction>
    </>}
  </div>;

  return <SidebarProvider className="h-svh overflow-hidden">
    <Sidebar usage={{
      refreshKey: meta.usage?.refreshKey ?? 0,
      totalCostUsd: meta.usage?.totalCostUsd ?? 0,
      totalTokens: meta.usage?.totalTokens ?? 0,
      failingAgents: meta.usage?.failingAgents,
    }} />
    <SidebarInset className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <PaneHost leading={leading} trailing={trailing} actions={meta.barActions}>{children}</PaneHost>
      {workspaces?.filter((item) => terminals[item.id]).map((item) => <TerminalPanel key={item.id} id={`terminal-${item.id}`}
        workspaceId={item.id} name={item.branch || item.name} visible={item.id === workspace?.id && terminals[item.id].open}
        focusRequest={terminals[item.id].opened} size={terminalSize} onResize={setTerminalSize} onClose={toggleTerminal} />)}
    </SidebarInset>
    <WorkspaceFilesSidebar workspaceId={workspace?.id} open={explorerOpen} docked={docked}
      view={view} onViewChange={setView} onOpenChange={setExplorerOpen} />
    {searchOpen && <WorkspaceCommandMenu workspaceId={workspace?.id} visible onOpenChange={setSearchOpen} />}
    {pendingOpen && <Dialog open onOpenChange={setPendingOpen}>
      <DialogContent>
        <DialogHeader><DialogTitle>내 입력 필요</DialogTitle></DialogHeader>
        <PendingList requests={pending} onOpen={(id) => { setPendingOpen(false); open(`/${encodeURIComponent(id)}`); }} />
      </DialogContent>
    </Dialog>}
  </SidebarProvider>;
}

export function AppShell({ children }: { children: ReactNode }) {
  const pane = usePaneMode();
  useEffect(() => {
    if (!pane) return;
    const forward = (event: KeyboardEvent) => {
      const action = shellShortcut(event);
      if (!action) return;
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) window.parent.postMessage({ type: SHELL_SHORTCUT, action }, window.location.origin);
    };
    window.addEventListener("keydown", forward, true);
    return () => window.removeEventListener("keydown", forward, true);
  }, [pane]);
  return pane ? <>{children}</> : <WorkspaceWindow>{children}</WorkspaceWindow>;
}
