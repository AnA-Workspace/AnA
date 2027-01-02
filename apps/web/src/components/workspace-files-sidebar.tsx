"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ChevronDownIcon, ChevronRightIcon, FolderIcon, GitBranchIcon, GitCommitHorizontalIcon, RefreshCwIcon, PlusIcon } from "lucide-react";
import { ExplorerFileMenu, isDismissingFileMenu } from "@/components/explorer-file-menu";
import { GitGraph } from "@/components/git-graph";
import { WorkspaceAction } from "@/components/workbench-controls";
import { ButtonGroup } from "@/components/ui/button-group";
import { Dialog, DialogContent, DialogTitle, DialogClose } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { fileDrafts } from "@/lib/file-drafts";
import { Button } from "@/components/ui/button";
import { devWrite, pullErrorMessage } from "@/lib/development";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { useTabs } from "@/components/tabs";
import { FileTypeIcon, FolderTypeIcon } from "@/components/file-type-icon";
import { ApiError, uploadWorkspaceFile, moveWorkspaceFile, deleteWorkspaceFile, fetchWorkspaceFiles, fetchWorkspaceGitHistory, type GitCommit, type WorkspaceFileEntry, type WorkspaceFileListing } from "@/lib/api";
import { activeFileDrag, isWorkspaceRelativePath, endFileDrag, fileDragType, startFileDrag } from "@/lib/file-drag";
import { fileHref } from "@/lib/workspace-routes";
import { cn } from "@/lib/utils";
import { listenForWorkspaceChanges, publishWorkspaceChange } from "@/lib/workspace-changes";
import { SlidingTabsIndicator, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

export type ExplorerView = "files" | "git";

function RemoteActions({ workspaceId }: { workspaceId: string }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState(false);
  async function run(action: "push" | "pull" | "fetch") {
    setBusy(true); setMessage(""); setError(false);
    try {
      await devWrite(workspaceId, "/git", { action });
      setMessage(`${action === "fetch" ? "원격 정보 갱신" : action === "pull" ? "Pull" : "Push"} 완료`);
      publishWorkspaceChange({ files: "all" });
    } catch (cause) {
      setError(true);
      setMessage(action === "pull" ? pullErrorMessage(cause) : String(cause));
    }
    finally { setBusy(false); }
  }
  return <div className="space-y-2 border-b px-3 py-2">
    <div className="flex flex-wrap gap-1">
      <Button size="sm" variant="outline" disabled={busy} onClick={() => void run("fetch")}>Fetch</Button>
      <ButtonGroup aria-label="원격 Git 동기화"><Button size="sm" variant="outline" disabled={busy} onClick={() => void run("pull")}>Pull</Button>
      <Button size="sm" variant="outline" disabled={busy} onClick={() => void run("push")}>Push</Button></ButtonGroup>
    </div>
    {message && <p role={error ? "alert" : "status"} className={cn("break-words text-xs", error && "text-destructive")}>{message}</p>}
  </div>;
}

const dockQuery = "(min-width: 1280px)";
function subscribeToDock(change: () => void) {
  const media = window.matchMedia(dockQuery);
  media.addEventListener("change", change);
  return () => media.removeEventListener("change", change);
}
export function useExplorerDocked() {
  return useSyncExternalStore(subscribeToDock, () => window.matchMedia(dockQuery).matches, () => false);
}

function gitLabel(status: string | null) {
  if (!status) return null;
  if (status === "!!") return null;
  if (status.includes("U") || status === "AA" || status === "DD") return { text: "U", title: "충돌", tone: "text-destructive" };
  if (status === "??" || status.includes("A")) return { text: "A", title: "새 파일", tone: "text-muted-foreground" };
  if (status.includes("D")) return { text: "D", title: "삭제", tone: "text-destructive" };
  if (status.includes("R")) return { text: "R", title: "이름 변경", tone: "text-muted-foreground" };
  if (status.includes("C")) return { text: "C", title: "복사", tone: "text-muted-foreground" };
  return { text: "M", title: status === "*" ? "변경 있음" : "수정", tone: "text-muted-foreground" };
}

function GitBadge({ entry }: { entry: WorkspaceFileEntry }) {
  const status = gitLabel(entry.git_status);
  if (!status) return null;
  return <span title={`Git 상태: ${status.title}`} className={cn("shrink-0 font-mono text-[11px] font-semibold", status.tone)}>{status.text}</span>;
}

function fileTitle(entry: WorkspaceFileEntry) {
  return entry.git_status === "!!"
    ? `${entry.path}\nGit에서 제외됨: ${entry.git_ignore_rule ?? "상위 폴더 규칙"}`
    : entry.path;
}

function GitHistory({ workspaceId, revision, git }: {
  workspaceId: string; revision: number; git: boolean | undefined;
}) {
  const [history, setHistory] = useState<GitCommit[] | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (!git) return;
    const controller = new AbortController();
    void fetchWorkspaceGitHistory(workspaceId, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setHistory(result.commits);
      setError(false);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [workspaceId, revision, git]);

  return <div className="min-h-0 flex-1 overflow-auto" aria-label="Git 이력">
    {git === false ? <p className="px-4 py-5 text-sm text-muted-foreground">이 폴더에 Git 저장소가 없습니다.</p>
      : error ? <p role="alert" className="px-4 py-5 text-sm text-destructive">Git 이력을 읽지 못했습니다.</p>
      : !history ? <p role="status" className="px-4 py-5 text-sm text-muted-foreground">이력을 불러오는 중…</p>
      : history.length === 0 ? <p className="px-4 py-5 text-sm text-muted-foreground">아직 커밋이 없습니다.</p>
      : <GitGraph commits={history} />}
  </div>;
}

function Folder({ workspaceId, listing, depth = 0, revision, onOpenFile, entry, expanded, toggleFolder, menuPath, dropTarget }: {
  menuPath: string | null;
  dropTarget: string | null;
  workspaceId: string;
  listing?: WorkspaceFileListing;
  depth?: number;
  revision: number;
  onOpenFile: () => void;
  entry?: WorkspaceFileEntry;
  expanded: ReadonlySet<string>;
  toggleFolder: (path: string) => void;
}) {
  const path = entry?.path;
  const open = !path || expanded.has(path);
  const [children, setChildren] = useState<WorkspaceFileListing | null>(null);
  const [error, setError] = useState(false);
  const { open: openTab, activeHref } = useTabs();
  useEffect(() => {
    if (!path || !open) return;
    const controller = new AbortController();
    void fetchWorkspaceFiles(workspaceId, path, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setChildren(result);
      setError(false);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [workspaceId, path, open, revision]);

  const entries = (entry ? children : listing)?.entries;
  const ignored = entry?.git_status === "!!";
  const status = gitLabel(entry?.git_status ?? null);
  return <div data-drop-folder={path ?? ""} data-drop-active={path && dropTarget === path ? "" : undefined}
    className={cn("min-w-0 overflow-hidden", path && dropTarget === path && "rounded-md outline-2 -outline-offset-2 outline-ring")}>
    {entry && <button type="button" onClick={() => toggleFolder(entry.path)} aria-expanded={open} title={fileTitle(entry)}
      className={cn("workbench-touch flex h-8 w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-md px-2 text-left text-[13px] hover:bg-accent", ignored && "text-muted-foreground/60")}
      style={{ paddingLeft: `${Math.min(depth, 10) * 14}px` }}>
      {open ? <ChevronDownIcon className="size-3 shrink-0" /> : <ChevronRightIcon className="size-3 shrink-0" />}
      <FolderTypeIcon name={entry.name} open={open} />
      <span className={cn("min-w-0 flex-1 truncate", status?.tone)}>{entry.name}</span>
      {entry && <GitBadge entry={entry} />}
    </button>}
    {open && <>
      {error && <p className="px-3 py-2 text-xs text-destructive">폴더를 읽지 못했습니다.</p>}
      {!entries && !error && <p role="status" className="px-4 py-2 text-xs text-muted-foreground">불러오는 중…</p>}
      {entries?.length === 0 && <p className="px-4 py-2 text-xs text-muted-foreground">빈 폴더</p>}
      {entries?.map((child) => {
        if (child.directory) return <Folder key={child.path} workspaceId={workspaceId} depth={depth + 1}
          revision={revision} onOpenFile={onOpenFile} entry={child} expanded={expanded} toggleFolder={toggleFolder} menuPath={menuPath} dropTarget={dropTarget} />;
        const status = gitLabel(child.git_status);
        return <button key={child.path} type="button" draggable data-file-path={child.path}
          // A touch drag would start on the same long press that opens the menu.
          onPointerDown={(event) => { event.currentTarget.draggable = event.pointerType !== "touch"; }}
          onKeyDown={(event) => {
            if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
            event.preventDefault();
            const box = event.currentTarget.getBoundingClientRect();
            event.currentTarget.dispatchEvent(new MouseEvent("contextmenu", {
              bubbles: true, cancelable: true, clientX: box.left + 24, clientY: box.bottom,
            }));
          }}
          onDragStart={(event) => {
            event.dataTransfer.setData(fileDragType(workspaceId), child.path);
            event.dataTransfer.effectAllowed = "copyMove";
            startFileDrag(workspaceId, child.path, event.currentTarget);
          }}
          onDragEnd={endFileDrag}
          onClick={() => { openTab(fileHref(workspaceId, child.path), { title: child.name, detail: child.path }); onOpenFile(); }}
          title={fileTitle(child)}
          className={cn("workbench-touch flex h-8 w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-md px-2 text-left text-[13px] hover:bg-accent",
            (activeHref === fileHref(workspaceId, child.path) || menuPath === child.path) && "bg-accent",
            child.git_status === "!!" && "text-muted-foreground/60")}
          style={{ paddingLeft: `${Math.min(depth + 1, 11) * 14 + 12}px` }}>
          <FileTypeIcon name={child.name} className={child.git_status === "!!" ? "grayscale opacity-50" : undefined} />
          <span className={cn("min-w-0 flex-1 truncate", status?.tone)}>{child.name}</span>
          <GitBadge entry={child} />
        </button>;
      })}
    </>}
  </div>;
}

function parentFolder(path: string) {
  return path.slice(0, Math.max(path.lastIndexOf("/"), 0));
}

function Explorer({ workspaceId, view, onViewChange, onOpenFile, expanded, toggleFolder }: {
  workspaceId: string;
  view: ExplorerView;
  onViewChange: (view: ExplorerView) => void;
  onOpenFile: () => void;
  expanded: ReadonlySet<string>;
  toggleFolder: (path: string) => void;
}) {
  const [listing, setListing] = useState<WorkspaceFileListing>();
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  const tabs = useTabs();
  const [dialog, setDialog] = useState<"add" | "rename" | "delete" | null>(null);
  const [selected, setSelected] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const row = useRef<HTMLElement>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [failures, setFailures] = useState<string[]>([]);
  const [target, setTarget] = useState<string | null>(null);
  useEffect(() => {
    const clear = () => setTarget(null);
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") clear(); };
    window.addEventListener("dragend", clear); window.addEventListener("keydown", escape);
    return () => { window.removeEventListener("dragend", clear); window.removeEventListener("keydown", escape); };
  }, []);
  const input = useRef<HTMLInputElement>(null);
  const operation = useRef<AbortController | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; operation.current?.abort(); };
  }, []);
  const problem = (cause: unknown) => cause instanceof ApiError
    ? cause.status === 409 ? "같은 경로가 이미 있습니다. 덮어쓰지 않았습니다."
      : cause.status === 413 ? "파일당 10 MiB까지 추가할 수 있습니다."
      : cause.status === 403 ? "이 경로를 변경할 권한이 없습니다."
      : cause.status === 404 ? "파일 또는 대상 폴더가 없습니다. 새로고침해 주세요."
      : "파일을 변경하지 못했습니다. 경로와 서버 상태를 확인해 주세요."
    : "연결 오류입니다. 새로고침으로 결과를 확인한 뒤 다시 시도해 주세요.";
  async function upload(files: File[], folder = "") {
    if (operation.current || !files.length) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy(true); setFailures([]); setNotice("파일 추가 중…");
    const errors: string[] = [];
    let count = 0;
    for (const file of files) {
      if (controller.signal.aborted) break;
      const path = folder ? `${folder}/${file.name}` : file.name;
      if (file.size > 10 * 1024 * 1024) { errors.push(`${path}: 파일당 10 MiB까지 추가할 수 있습니다.`); continue; }
      if (!isWorkspaceRelativePath(path)) { errors.push(`${path}: 올바른 상대 경로를 입력해 주세요.`); continue; }
      try { await uploadWorkspaceFile(workspaceId, path, file, controller.signal); count++; }
      catch (cause) { if (!controller.signal.aborted) errors.push(`${path}: ${problem(cause)}`); }
    }
    if (!alive.current) return;
    operation.current = null; setBusy(false); setFailures(errors);
    setNotice(`${count}개 파일 추가 완료`);
    publishWorkspaceChange({ files: workspaceId });
    if (!errors.length) setDialog(null);
  }
  async function mutate(path: string, destination?: string) {
    if (operation.current || destination === path) return;
    const href = fileHref(workspaceId, path);
    const release = fileDrafts().reserve(href);
    const releaseTarget = destination ? fileDrafts().reserve(fileHref(workspaceId, destination)) : () => {};
    if (!release || !releaseTarget) {
      release?.(); releaseTarget?.();
      setFailures(["미저장 초안 또는 저장 중인 파일이 있습니다. 먼저 저장하거나 초안을 정리해 주세요."]); return;
    }
    operation.current = new AbortController();
    setBusy(true); setFailures([]); setNotice("파일 변경 중…");
    try {
      if (destination) await moveWorkspaceFile(workspaceId, path, destination);
      else await deleteWorkspaceFile(workspaceId, path);
      // Do not navigate a workspace that was switched while the request was pending.
      tabs.changeFile(href, destination ? fileHref(workspaceId, destination) : undefined);
      if (alive.current) {
        setDialog(null); setNotice(destination ? "" : `${path} 삭제 완료`);
      }
      publishWorkspaceChange({ files: workspaceId });
    } catch (cause) { if (alive.current) { setFailures([`${path}: ${problem(cause)}`]); setNotice(""); } }
    finally { release(); releaseTarget(); operation.current = null; if (alive.current) setBusy(false); }
  }
  function attach(path: string) {
    const active = tabs.activeHref;
    const conversation = /^\/[^/]+$/.test(active) ? decodeURIComponent(active.slice(1)) : tabs.conversationFor(workspaceId);
    const pathname = `/${encodeURIComponent(conversation)}`;
    const windows = [window, ...Array.from(document.querySelectorAll<HTMLIFrameElement>('iframe[data-slot="pane-frame"]')).map(frame => frame.contentWindow)];
    const host = windows.find(host => host && host.location.pathname === pathname && host.document.querySelector('.prompt-bar__field'));
    if (!host) { setFailures(["현재 작업 공간의 대화 탭을 먼저 열어 주세요."]); return; }
    host.dispatchEvent(new CustomEvent("ana:attach-explorer-file", { detail: { workspaceId, path } }));
    setNotice(`${path} 대화 첨부 완료`);
  }
  /** The folder a drop lands in: the innermost folder group around the pointer, or the root. */
  function dropFolder(target: EventTarget) {
    const element = target instanceof Element ? target : (target as Node).parentElement;
    return element?.closest<HTMLElement>("[data-drop-folder]")?.dataset.dropFolder ?? "";
  }
  const lastRefresh = useRef(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    lastRefresh.current = Date.now();
    void fetchWorkspaceFiles(workspaceId, "", controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setListing(result);
      setError(false);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [workspaceId, revision]);

  useEffect(() => {
    const refreshIfStale = () => {
      if (document.visibilityState === "visible" && Date.now() - lastRefresh.current >= 20_000) refresh();
    };
    const stop = listenForWorkspaceChanges(({ files }) => {
      if (files === "all" || files === workspaceId) refresh();
    });
    const timer = window.setInterval(refreshIfStale, 20_000);
    document.addEventListener("visibilitychange", refreshIfStale);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshIfStale);
      stop();
    };
  }, [workspaceId, refresh]);

  const summary = listing?.summary;
  const changes = summary ? [
    summary.modified ? `수정 ${summary.modified}` : "",
    summary.staged ? `스테이징 ${summary.staged}` : "",
    summary.untracked ? `새 파일 ${summary.untracked}` : "",
    summary.conflicts ? `충돌 ${summary.conflicts}` : "",
  ].filter(Boolean).join(" · ") : "";

  return <Tabs value={view} onValueChange={onViewChange} className="min-h-0 flex-1 gap-0">
    <div className="workspace-header flex shrink-0 items-center justify-between border-b px-2.5">
      <TabsList variant="line" className="relative h-10! gap-1 bg-muted/70 p-1">
        <TabsTrigger value="files" className="workbench-touch z-10 gap-1.5 px-2.5 text-[13px] after:hidden"><FolderIcon />파일</TabsTrigger>
        <TabsTrigger value="git" className="workbench-touch z-10 gap-1.5 px-2.5 text-[13px] after:hidden"><GitCommitHorizontalIcon />Git 이력</TabsTrigger>
        <SlidingTabsIndicator className="pointer-events-none absolute top-[var(--active-tab-top)] left-0 h-[var(--active-tab-height)] w-[var(--active-tab-width)] translate-x-[var(--active-tab-left)] rounded-md border bg-card motion-safe:transition-[translate,width] motion-safe:duration-200" />
      </TabsList>
      <div className="flex shrink-0">{view === "files" && <WorkspaceAction caption="파일 추가" variant="ghost" size="icon-sm" disabled={busy} onClick={() => { row.current = null; setName(""); setFailures([]); setDialog("add"); }}><PlusIcon /></WorkspaceAction>}
      <WorkspaceAction caption="탐색기 새로고침" variant="ghost" size="icon-sm" onClick={refresh}><RefreshCwIcon /></WorkspaceAction></div>
    </div>
    {listing?.git && <div className="flex shrink-0 flex-col gap-1 border-b bg-muted/25 px-3 py-2.5">
      <div className="flex min-w-0 items-center gap-2 text-xs">
        <GitBranchIcon className="size-3.5 shrink-0 text-primary" />
        <span className="min-w-0 flex-1 truncate font-mono font-medium" title={listing.branch ?? "분리된 HEAD"}>{listing.branch ?? "분리된 HEAD"}</span>
      </div>
      {changes && <div className="text-[11px] text-muted-foreground">{changes}</div>}
    </div>}
    {error && <p role="alert" className="shrink-0 px-4 py-2 text-xs text-destructive">프로젝트 폴더를 읽지 못했습니다.</p>}
    <input ref={input} type="file" multiple className="hidden" aria-label="추가할 파일 선택" onChange={(event) => { const files = Array.from(event.target.files ?? []); event.target.value = ""; void upload(files); }} />
    {notice && <p role="status" className="break-words px-3 py-2 text-xs">{notice}</p>}
    {failures.length > 0 && !dialog && <div role="alert" className="break-words px-3 py-2 text-xs text-destructive">{failures.map((error, i) => <p key={i}>{error}</p>)}</div>}
    <Dialog open={dialog !== null} onOpenChange={(open) => { if (!open && !busy) setDialog(null); }}>
      <DialogContent showCloseButton={false} finalFocus={() => row.current?.isConnected ? row.current : true} className={dialog === null ? "hidden!" : undefined}>
        <DialogTitle>{dialog === "add" ? "파일 추가" : dialog === "rename" ? "이름 변경" : "파일 삭제"}</DialogTitle>
        {selected && dialog !== "add" && <p className="break-all text-sm">{selected}</p>}
        {(dialog === "add" || dialog === "rename") && <form className="space-y-3" onSubmit={(event) => {
          event.preventDefault();
          if (!isWorkspaceRelativePath(name)) { setFailures(["파일 이름 또는 기존 폴더를 포함한 상대 경로를 입력해 주세요."]); return; }
          if (dialog === "add") {
            const parts = name.split("/"); const filename = parts.pop()!;
            void upload([new File([], filename)], parts.join("/"));
          } else void mutate(selected, name);
        }}>
          <label className="space-y-1 block"><span>파일 경로</span><Input autoFocus required value={name} disabled={busy} onChange={event => setName(event.target.value)} placeholder="src/example.ts" /></label>
          <p className="text-xs text-muted-foreground">기존 폴더 안에 추가할 수 있습니다. 같은 경로는 덮어쓰지 않습니다.</p>
          <Button type="submit" disabled={busy || !name}>{dialog === "add" ? "빈 파일 만들기" : "변경"}</Button>
        </form>}
        {dialog === "add" && <Button variant="outline" disabled={busy} onClick={() => input.current?.click()}>파일 선택…</Button>}
        {dialog === "delete" && <><p>이 파일을 영구 삭제합니다. 되돌릴 수 없습니다.</p><Button variant="destructive" disabled={busy} onClick={() => void mutate(selected)}>영구 삭제</Button></>}
        {failures.length > 0 && <div role="alert" className="break-words text-xs text-destructive">{failures.map((error, i) => <p key={i}>{error}</p>)}</div>}
        <DialogClose render={<Button variant="ghost" disabled={busy} />}>취소</DialogClose>
      </DialogContent>
    </Dialog>
    <TabsContent value="files" aria-label="파일 영역" data-drop-active={target === "" ? "" : undefined} className={cn("min-h-0 overflow-auto", target === "" && "outline-solid outline-2 -outline-offset-2 outline-ring")}
      onDragOver={(event) => {
        const internal = event.dataTransfer.types.includes(fileDragType(workspaceId)) && activeFileDrag(workspaceId);
        if (!internal && !event.dataTransfer.types.includes("Files")) { setTarget(null); return; }
        event.preventDefault(); event.stopPropagation();
        const folder = dropFolder(event.target);
        // Moving a file into the folder it is already in would do nothing.
        if (busy || (internal && folder === parentFolder(internal))) { event.dataTransfer.dropEffect = "none"; setTarget(null); return; }
        event.dataTransfer.dropEffect = internal ? "move" : "copy";
        setTarget(folder);
      }}
      onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setTarget(null); }}
      onDrop={(event) => {
        setTarget(null);
        if (busy) { if (event.dataTransfer.types.includes("Files")) event.preventDefault(); return; }
        const folder = dropFolder(event.target);
        const path = activeFileDrag(workspaceId);
        if (path && event.dataTransfer.getData(fileDragType(workspaceId)) === path) {
          event.preventDefault(); event.stopPropagation(); endFileDrag();
          void mutate(path, folder ? `${folder}/${path.split("/").pop()}` : path.split("/").pop());
        } else if (event.dataTransfer.types.includes("Files")) {
          event.preventDefault(); event.stopPropagation();
          if (Array.from(event.dataTransfer.items).some(item => item.webkitGetAsEntry?.()?.isDirectory)) {
            setFailures(["폴더 업로드는 지원하지 않습니다. 파일을 선택해 주세요."]); return;
          }
          void upload(Array.from(event.dataTransfer.files), folder);
        }
      }}>
      {view === "files" && (listing || !error) &&
        <ExplorerFileMenu open={menuOpen} path={selected} row={row}
          onOpen={(path, element) => { row.current = element; setSelected(path); setMenuOpen(true); }}
          onClose={() => setMenuOpen(false)}
          onRename={() => { setName(selected); setFailures([]); setDialog("rename"); }}
          onAttach={() => { setFailures([]); attach(selected); }}
          onDelete={() => { setFailures([]); setDialog("delete"); }}>
          <div className="px-1.5 py-2"><Folder workspaceId={workspaceId} listing={listing} revision={revision}
            onOpenFile={onOpenFile} expanded={expanded} toggleFolder={toggleFolder}
            menuPath={menuOpen ? selected : null} dropTarget={target} /></div>
        </ExplorerFileMenu>}
    </TabsContent>
    <TabsContent value="git" className="flex min-h-0 flex-col data-[hidden]:hidden">
      {view === "git" && listing?.git && <RemoteActions key={workspaceId} workspaceId={workspaceId} />}
      {view === "git" && (listing || !error) &&
        <GitHistory workspaceId={workspaceId} revision={revision} git={listing?.git} />}
    </TabsContent>
  </Tabs>;
}

const emptyFolders: ReadonlySet<string> = new Set();

export function WorkspaceFilesSidebar({ workspaceId, open, docked, view, onViewChange, onOpenChange }: {
  workspaceId: string | undefined;
  open: boolean;
  docked: boolean;
  view: ExplorerView;
  onViewChange: (view: ExplorerView) => void;
  onOpenChange: (open: boolean) => void;
}) {
  const [expandedByWorkspace, setExpandedByWorkspace] = useState<Record<string, ReadonlySet<string>>>({});
  if (!workspaceId || !open) return null;

  const toggleFolder = (path: string) => {
    setExpandedByWorkspace((current) => {
      const expanded = new Set(current[workspaceId]);
      if (expanded.has(path)) expanded.delete(path);
      else expanded.add(path);
      return { ...current, [workspaceId]: expanded };
    });
  };
  const explorer = <Explorer key={workspaceId} workspaceId={workspaceId} view={view}
    onViewChange={onViewChange} onOpenFile={() => { if (!docked) onOpenChange(false); }}
    expanded={expandedByWorkspace[workspaceId] ?? emptyFolders} toggleFolder={toggleFolder} />;

  return docked ? (
    <aside aria-label="프로젝트 탐색기" className="flex min-h-0 w-[clamp(17rem,22vw,21rem)] shrink-0 flex-col overflow-hidden border-l bg-sidebar">
      {explorer}
    </aside>
  ) : (
    <Sheet open={open} onOpenChange={(next, details) => {
      // Dismissing the file menu must not take the explorer with it.
      if (!next && isDismissingFileMenu()) {
        details.cancel();
        details.allowPropagation();
      } else onOpenChange(next);
    }}>
      <SheetContent className="w-[min(90vw,24rem)]! min-w-0 gap-0 overflow-hidden bg-sidebar p-0 text-sidebar-foreground">
        <SheetTitle className="border-b px-4 py-4">프로젝트 탐색기</SheetTitle>
        {explorer}
      </SheetContent>
    </Sheet>
  );
}
