"use client";

import { useEffect, useState, type ComponentProps } from "react";
import Link from "next/link";
import { useTheme } from "next-themes";
import {
  ArchiveIcon,
  ArrowDownIcon,
  ArrowUpIcon,
  ChevronDownIcon,
  ClockIcon,
  GitBranchIcon,
  GripVerticalIcon,
  LockIcon,
  MoonIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
  Settings2Icon,
  SunIcon,
  TerminalIcon,
} from "lucide-react";
import {
  fetchWorkspaceCapabilities,
  type WorkspaceSummary,
} from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { Skeleton } from "@/components/ui/skeleton";
import { Logo } from "@/components/logo";
import { useTabs } from "@/components/tabs";
import { UsageBar } from "@/components/usage-bar";
import { WorkspaceIcon } from "@/components/workspace-icon";
import { WorkspaceCreateForm } from "@/components/workspace-create-form";
import { WorkspaceEditor } from "@/components/workspace-editor";
import { refreshWorkspaces, useWorkspaces } from "@/hooks/use-workspaces";
import { useProjectOrder } from "@/hooks/use-project-order";
import {
  PROJECT_ORDER_MIME,
  moveVisibleProject,
  placeVisibleProject,
  reconcileProjectOrder,
} from "@/lib/project-order";
import { publishWorkspaceChange } from "@/lib/workspace-changes";
import { cn } from "@/lib/utils";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupAction,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar";

/** Filtering only appears once the list is long enough to need it: a search box
 *  above three rows is furniture. */
const FILTER_THRESHOLD = 7;

/** Workspaces are what the user manages: one folder, one lead agent, one
 *  ongoing conversation. Selecting one opens its conversation — the workspace
 *  id *is* the thread id, so its CLI sessions, history and directory all line
 *  up behind the same name.
 *
 *  A project can hold feature branches, which are workspaces with a parent:
 *  their own checkout, their own lead agent, their own conversation. They are
 *  selected beneath their project. The project row opens its conversation. */
export function SessionSidebar({ usage }: { usage?: ComponentProps<typeof UsageBar> }) {
  const { activeHref, workspaceId, switchWorkspace, open: openTab, close: closeTab } = useTabs();
  const { setOpenMobile } = useSidebar();
  const { workspaces, loadError } = useWorkspaces();
  const { resolvedTheme, setTheme } = useTheme();
  const [selfWorkspaceId, setSelfWorkspaceId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [archiveToggle, setArchiveToggle] = useState<{ projectId: string | undefined; open: boolean } | null>(null);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const { order: savedOrder, save: saveProjectOrder } = useProjectOrder();
  const [dragId, setDragId] = useState<string | null>(null);
  const [dropHint, setDropHint] = useState<{ id: string; after: boolean } | null>(null);
  const [reorderingId, setReorderingId] = useState<string | null>(null);
  const [orderNotice, setOrderNotice] = useState("");

  const editing = workspaces?.find((item) => item.id === editingId);
  const selected = workspaces?.find((item) => item.id === workspaceId);
  const current = selected?.conversation_of
    ? workspaces?.find((item) => item.id === selected.conversation_of)
    : selected;
  const projectId = current?.parent_id ?? current?.id;
  const href = (id: string) => `/${encodeURIComponent(id)}`;
  const onOpenWorkspace = (workspace: WorkspaceSummary | null) => {
    setOpenMobile(false);
    if (!workspace) return openTab("/");
    const project = workspaces?.find((item) => item.id === workspace.parent_id) ?? workspace;
    switchWorkspace(workspace.id, { title: project.name, icon: project.icon, detail: workspace.branch });
  };

  useEffect(() => {
    let active = true;
    void fetchWorkspaceCapabilities().then((caps) => {
      if (active) setSelfWorkspaceId(caps.self_workspace);
    });
    return () => { active = false; };
  }, []);

  const visible = (() => {
    const items = (workspaces ?? []).filter((item) => !item.conversation_of);
    const needle = filter.trim().toLowerCase();
    if (!needle) return items;
    const hit = (item: WorkspaceSummary) =>
      item.name.toLowerCase().includes(needle) ||
      item.id.toLowerCase().includes(needle) ||
      item.path.toLowerCase().includes(needle) ||
      item.branch.toLowerCase().includes(needle);
    const matched = items.filter(hit);
    // A branch is only findable under its project, so a project whose branch
    // matched comes along even when its own name did not.
    const parents = new Set(matched.map((item) => item.parent_id).filter(Boolean));
    return items.filter((item) => hit(item) || parents.has(item.id));
  })();

  const topIds = (workspaces ?? [])
    .filter((item) => !item.conversation_of && item.parent_id === null)
    .map((item) => item.id);
  const orderedIds = reconcileProjectOrder(savedOrder, topIds);
  const rank = new Map(orderedIds.map((id, index) => [id, index]));
  const bySavedOrder = (items: WorkspaceSummary[]) =>
    [...items].sort((a, b) =>
      (rank.get(a.id) ?? Number.MAX_SAFE_INTEGER) - (rank.get(b.id) ?? Number.MAX_SAFE_INTEGER));

  const projects = visible.filter((item) => item.parent_id === null);
  const active = bySavedOrder(projects.filter((item) => !item.archived));
  const archived = bySavedOrder(projects.filter((item) => item.archived));
  const archiveExpanded = archiveToggle && archiveToggle.projectId === projectId
    ? archiveToggle.open
    : archived.some((item) => item.id === projectId);

  const groupFor = (id: string) => active.some((item) => item.id === id) ? active : archived;
  const announceMove = (id: string, index: number, persisted: boolean) => {
    const name = workspaces?.find((item) => item.id === id)?.name ?? "프로젝트";
    setOrderNotice(`${name} ${index + 1}번째로 이동했습니다${persisted ? "" : ". 이 브라우저에 순서를 저장할 수 없습니다"}.`);
  };
  const commitOrder = (next: string[], id: string, index: number) =>
    announceMove(id, index, saveProjectOrder(next));
  const moveStep = (id: string, delta: number) => {
    const slots = groupFor(id).map((item) => item.id);
    const from = slots.indexOf(id);
    const to = from + delta;
    if (from < 0 || to < 0 || to >= slots.length) return;
    commitOrder(moveVisibleProject(orderedIds, slots, id, to), id, to);
  };

  const openAddedWorkspace = (workspace: Pick<WorkspaceSummary, "id" | "name" | "path" | "icon">) => {
    setAdding(false);
    setOpenMobile(false);
    openTab(href(workspace.id), { title: workspace.name, icon: workspace.icon });
  };

  const afterDelete = async (deletedId: string) => {
    setEditingId(null);
    const remaining = (await refreshWorkspaces({ afterMutation: true }) ?? workspaces ?? [])
      .filter((item) => item.id !== deletedId);
    closeTab(href(deletedId));
    if (deletedId === workspaceId) {
      onOpenWorkspace(remaining.find((item) => item.id === projectId)
        ?? remaining.find((item) => !item.parent_id && !item.archived)
        ?? remaining[0] ?? null);
    }
  };

  const projectRows = (project: WorkspaceSummary, group: WorkspaceSummary[]) => {
    const branches = visible.filter((item) => item.parent_id === project.id);
    const showBranches = Boolean(filter.trim()) || (expanded[project.id] ?? project.id === projectId);
    const index = group.findIndex((item) => item.id === project.id);
    const reordering = reorderingId === project.id;
    const dropPosition = dropHint?.id === project.id ? (dropHint.after ? "after" : "before") : undefined;
    return <SidebarMenu key={project.id}>
      <SidebarMenuItem
        className={cn(
          "flex items-center rounded-md",
          reordering && "max-md:flex-wrap",
          dragId === project.id && "opacity-50",
          dropPosition === "before" && "shadow-[inset_0_2px_0_0_var(--color-sidebar-primary)]",
          dropPosition === "after" && "shadow-[inset_0_-2px_0_0_var(--color-sidebar-primary)]",
        )}
        data-project-row={project.id}
        data-project-group={project.archived ? "archived" : "active"}
        data-dragging={dragId === project.id || undefined}
        data-drag-over={dropPosition}
        onDragOver={(event) => {
          if (!dragId || dragId === project.id || !group.some((item) => item.id === dragId)) return;
          if (!event.dataTransfer.types.includes(PROJECT_ORDER_MIME)) return;
          const rect = event.currentTarget.getBoundingClientRect();
          const after = event.clientY > rect.top + rect.height / 2;
          event.preventDefault();
          event.stopPropagation();
          event.dataTransfer.dropEffect = "move";
          setDropHint((current) => current?.id === project.id && current.after === after
            ? current : { id: project.id, after });
        }}
        onDragLeave={(event) => {
          if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) {
            setDropHint((current) => current?.id === project.id ? null : current);
          }
        }}
        onDrop={(event) => {
          const source = event.dataTransfer.getData(PROJECT_ORDER_MIME);
          if (!dragId || source !== dragId || source === project.id) return;
          const slots = group.map((item) => item.id);
          if (!slots.includes(source)) return;
          const rect = event.currentTarget.getBoundingClientRect();
          const after = event.clientY > rect.top + rect.height / 2;
          event.preventDefault();
          event.stopPropagation();
          const next = placeVisibleProject(orderedIds, slots, source, project.id, after);
          const destination = next.filter((item) => slots.includes(item)).indexOf(source);
          setDragId(null);
          setDropHint(null);
          if (destination >= 0 && destination !== slots.indexOf(source)) {
            commitOrder(next, source, destination);
          }
        }}
        onKeyDown={(event) => {
          if (event.key !== "Escape" || !reordering) return;
          event.preventDefault();
          event.stopPropagation();
          event.currentTarget.querySelector<HTMLButtonElement>("[data-project-handle]")?.focus();
          setReorderingId(null);
        }}
      >
        <div data-project-target data-active={!project.archived && current?.id === project.id}
          className={cn(
            "group/project flex min-w-0 flex-1 items-center rounded-md hover:bg-sidebar-accent data-[active=true]:bg-sidebar-accent",
            reordering && "max-md:basis-full",
          )}>
        {group.length > 1 && <button type="button" draggable
          aria-label={`${project.name} 순서 변경`} aria-pressed={reordering}
          aria-keyshortcuts="ArrowUp ArrowDown" title="끌거나 방향키로 순서 변경"
          data-project-handle={project.id} data-reordering={reordering || undefined}
          className="group/handle workbench-touch relative grid size-7 shrink-0 cursor-grab place-items-center rounded text-muted-foreground opacity-0 hover:bg-sidebar-accent hover:text-foreground focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring group-hover/project:opacity-100 group-focus-within/project:opacity-100 pointer-coarse:opacity-100 max-md:opacity-100 data-[reordering]:opacity-100 active:cursor-grabbing"
          onClick={(event) => {
            event.stopPropagation();
            setReorderingId((current) => current === project.id ? null : project.id);
          }}
          onKeyDown={(event) => {
            if (event.key === "ArrowUp" || event.key === "ArrowDown") {
              event.preventDefault();
              event.stopPropagation();
              moveStep(project.id, event.key === "ArrowUp" ? -1 : 1);
            }
          }}
          onDragStart={(event) => {
            event.stopPropagation();
            setReorderingId(null);
            setDragId(project.id);
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData(PROJECT_ORDER_MIME, project.id);
          }}
          onDragEnd={(event) => {
            event.stopPropagation();
            setDragId(null);
            setDropHint(null);
          }}>
          <GripVerticalIcon aria-hidden="true" className="size-3.5" strokeWidth={1.5} />
        </button>}
        <button type="button" aria-label={`${project.name} 브랜치`} aria-expanded={showBranches}
          className="group/disclosure workbench-touch relative grid size-7 shrink-0 place-items-center rounded text-muted-foreground hover:bg-sidebar-accent focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => setExpanded((value) => ({ ...value, [project.id]: !showBranches }))}>
          <span data-project-icon aria-hidden="true" className="grid size-4 place-items-center group-hover/project:opacity-0 group-focus-visible/disclosure:opacity-0">
            <WorkspaceIcon icon={project.icon} />
          </span>
          <ChevronDownIcon aria-hidden="true" className={cn("absolute size-3.5 opacity-0 group-hover/project:opacity-100 group-focus-visible/disclosure:opacity-100 motion-safe:transition-transform", !showBranches && "-rotate-90")} />
        </button>
        <SidebarMenuButton
          isActive={!project.archived && current?.id === project.id}
          aria-current={!project.archived && current?.id === project.id ? "page" : undefined}
          onClick={() => {
            setExpanded((value) => ({ ...value, [project.id]: true }));
            onOpenWorkspace(project);
          }}
          title={project.path}
        >
          <span className="truncate">{project.name}</span>
        </SidebarMenuButton>
        </div>
        {reordering && group.length > 1 ? (
          <div role="group" aria-label={`${project.name} 순서 변경`} className="flex shrink-0 items-center gap-0.5 pr-1 max-md:basis-full max-md:justify-end max-md:gap-2">
            <button type="button" aria-label={`${project.name} 위로`} title="위로" aria-disabled={index <= 0}
              onClick={(event) => { event.stopPropagation(); moveStep(project.id, -1); }}
              className="workbench-touch grid size-7 place-items-center rounded text-muted-foreground hover:bg-sidebar-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring aria-disabled:opacity-40">
              <ArrowUpIcon aria-hidden="true" className="size-3.5" strokeWidth={1.5} />
            </button>
            <button type="button" aria-label={`${project.name} 아래로`} title="아래로" aria-disabled={index >= group.length - 1}
              onClick={(event) => { event.stopPropagation(); moveStep(project.id, 1); }}
              className="workbench-touch grid size-7 place-items-center rounded text-muted-foreground hover:bg-sidebar-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring aria-disabled:opacity-40">
              <ArrowDownIcon aria-hidden="true" className="size-3.5" strokeWidth={1.5} />
            </button>
          </div>
        ) : (
          <SidebarMenuAction showOnHover aria-label={`${project.name} 설정`} title="프로젝트 설정" onClick={() => setEditingId(project.id)}>
            <SettingsIcon strokeWidth={1.5} />
          </SidebarMenuAction>
        )}
      </SidebarMenuItem>
      {showBranches && branches.map((branch) => <SidebarMenuItem key={branch.id} className="ml-5 border-l border-sidebar-border pl-2 motion-safe:animate-[workbench-enter_150ms_ease-out]">
        <SidebarMenuButton isActive={current?.id === branch.id} aria-current={current?.id === branch.id ? "page" : undefined}
          onClick={() => onOpenWorkspace(branch)} title={`${branch.name} · ${branch.branch}`}>
          <GitBranchIcon strokeWidth={1.5} className="text-muted-foreground" />
          <span className="truncate">{branch.name}</span>
        </SidebarMenuButton>
        <SidebarMenuAction showOnHover aria-label={`${branch.name} 설정`} title={`${branch.name} 설정`} onClick={() => setEditingId(branch.id)}>
          <SettingsIcon strokeWidth={1.5} />
        </SidebarMenuAction>
      </SidebarMenuItem>)}
    </SidebarMenu>;
  };

  return (
    <>
    {/* The plain variant: one border between the sidebar and the content and
        nothing else. The inset variant floated the content as a rounded panel
        on a second background, which cost a margin on all four sides and drew
        two edges where the eye only needs one. */}
    <Sidebar>
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            {/* The product mark opens the start page. */}
            <SidebarMenuButton
              size="lg"
              isActive={activeHref === "/"}
              render={<Link href="/" />}
            >
              <div className="flex aspect-square size-10 items-center justify-center rounded-lg bg-sidebar-primary text-sidebar-primary-foreground">
                {/* size-6! because the menu button sizes every descendant svg
                    to 16px, and that descendant rule outranks a plain class. */}
                <Logo className="size-6!" />
              </div>
              <div className="grid flex-1 text-left leading-tight">
                <span className="truncate font-heading text-base font-semibold">AnA</span>

              </div>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        {/* Above the workspaces because it is not one of them: a schedule
            belongs to the installation and picks its workspace per job. */}
        <SidebarGroup>
          <SidebarGroupContent>
            {loadError && (
              <div role="alert" className="mx-2 mb-2 rounded-md border border-border p-2 text-xs">
                <p>워크스페이스를 불러오지 못했습니다. 연결을 확인해 주세요.</p>
                <button type="button" className="mt-1 underline underline-offset-2 focus-visible:outline-2" onClick={() => void refreshWorkspaces()}>다시 시도</button>
              </div>
            )}
            <SidebarMenu>
              <SidebarMenuItem>
                <SidebarMenuButton
                  isActive={activeHref === "/automation"}
                  render={<Link href="/automation" />}
                >
                  <ClockIcon strokeWidth={1.5} />
                  자동화
                </SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        <SidebarGroup>
          <SidebarGroupLabel>프로젝트</SidebarGroupLabel>
          <SidebarGroupAction title="워크스페이스 추가" onClick={() => setAdding(true)}>
            <PlusIcon strokeWidth={1.5} />
          </SidebarGroupAction>
          <SidebarGroupContent>
            {(workspaces?.length ?? 0) >= FILTER_THRESHOLD && (
              <div className="px-2 pb-1.5">
                <InputGroup>
                  <InputGroupAddon>
                    <SearchIcon />
                  </InputGroupAddon>
                  <InputGroupInput
                    value={filter}
                    onChange={(event) => setFilter(event.target.value)}
                    placeholder="이름 또는 경로"
                    aria-label="워크스페이스 검색"
                  />
                </InputGroup>
              </div>
            )}

            {workspaces === null && loadError ? null : workspaces === null ? (
              <div className="flex flex-col gap-2 px-2">
                <Skeleton className="h-8 w-full" />
                <Skeleton className="h-8 w-full" />
              </div>
            ) : workspaces.length === 0 ? (
              <Empty className="py-6">
                <EmptyHeader>
                  <EmptyTitle>워크스페이스 없음</EmptyTitle>
                  <EmptyDescription>폴더를 하나 등록하면 대장 에이전트가 거기서 일합니다.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : visible.length === 0 ? (
              <p className="px-2 py-3 text-xs text-muted-foreground">
                「{filter}」와 맞는 워크스페이스 없음
              </p>
            ) : active.length === 0 ? (
              // Everything left is archived, so the list is not empty — it is
              // just all under the heading below.
              <p className="px-2 py-3 text-xs text-muted-foreground">
                모두 보관함에 있음
              </p>
            ) : (
              <div className="flex flex-col gap-1">
                {active.map((project) => projectRows(project, active))}
              </div>
            )}

          </SidebarGroupContent>
        </SidebarGroup>

        {/* Open automatically for an archived selection until the user toggles
            it. A manual close takes precedence for that project. */}
        {archived.length > 0 && (
          <SidebarGroup className="mt-auto">
            <SidebarGroupContent>
              <button
                type="button"
                onClick={() => setArchiveToggle({ projectId, open: !archiveExpanded })}
                aria-expanded={archiveExpanded}
                className="flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-medium text-sidebar-foreground/70 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
              >
                <ChevronDownIcon
                  className={cn(
                    "size-3.5 shrink-0 transition-transform",
                    !archiveExpanded && "-rotate-90"
                  )}
                />
                <ArchiveIcon strokeWidth={1.5} className="size-3.5 shrink-0" />
                <span>보관함</span>
                <span className="ml-auto tabular-nums opacity-70">{archived.length}</span>
              </button>

              {archiveExpanded && (
                <div className="flex flex-col gap-1 pt-1">
                  {archived.map((project) => projectRows(project, archived))}
                </div>
              )}
            </SidebarGroupContent>
          </SidebarGroup>
        )}
      </SidebarContent>

      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton isActive={activeHref === "/settings"} render={<Link href="/settings" />}>
              <Settings2Icon strokeWidth={1.5} />
              설정
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton isActive={activeHref === "/tools"} render={<Link href="/tools" />}>
              <TerminalIcon strokeWidth={1.5} />
              도구 로그
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton isActive={activeHref === "/secrets"} render={<Link href="/secrets" />}>
              <LockIcon strokeWidth={1.5} />
              시크릿
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            {/* Both icons render and CSS picks one, so the row does not change
                between the server and the client render. */}
            <SidebarMenuButton
              onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}
            >
              <SunIcon strokeWidth={1.5} className="dark:hidden" />
              <MoonIcon strokeWidth={1.5} className="hidden dark:block" />
              <span className="dark:hidden">라이트</span>
              <span className="hidden dark:inline">다크</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
        {usage && <UsageBar {...usage} />}
      </SidebarFooter>
    </Sidebar>

    <Dialog open={adding} onOpenChange={setAdding}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader><DialogTitle>워크스페이스 추가</DialogTitle></DialogHeader>
        <WorkspaceCreateForm
          idPrefix="ws"
          onOpen={openAddedWorkspace}
          onCreated={(workspace) => {
            publishWorkspaceChange({ list: true });
            openAddedWorkspace(workspace);
          }}
        />
      </DialogContent>
    </Dialog>

    <Dialog open={Boolean(editing)} onOpenChange={(open) => { if (!open) setEditingId(null); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>워크스페이스 설정</DialogTitle>
        </DialogHeader>
        {editing && (
          <>
            <WorkspaceEditor
              key={editing.id}
              workspace={editing}
              isSelf={editing.id === selfWorkspaceId}
              onSaved={async () => {
                await refreshWorkspaces({ afterMutation: true });
              }}
              onDeleted={() => afterDelete(editing.id)}
            />
            <Link
              href={`/workspaces/${encodeURIComponent(editing.id)}`}
              onClick={() => { setEditingId(null); setOpenMobile(false); }}
              className="text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground"
            >
              전체 페이지에서 열기
            </Link>
          </>
        )}
      </DialogContent>
    </Dialog>
    <div role="status" aria-live="polite" data-order-notice className="sr-only">{orderNotice}</div>
    </>
  );
}
