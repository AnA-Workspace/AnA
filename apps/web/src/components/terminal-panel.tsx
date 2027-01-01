"use client";

import dynamic from "next/dynamic";

const WorkspaceTerminal = dynamic(() => import("@/components/workspace-terminal").then((module) => module.WorkspaceTerminal), {
  ssr: false,
  loading: () => <p role="status" className="px-3 py-2 text-xs text-muted-foreground">터미널 불러오는 중…</p>,
});

const MIN_SIZE = 20;
const MAX_SIZE = 75;
const clamp = (value: number) => Math.round(Math.min(MAX_SIZE, Math.max(MIN_SIZE, value)));

/** One workspace's terminal under the page. Hidden rather than unmounted when
 *  collapsed, so its socket and scrollback survive. */
export function TerminalPanel({ id, workspaceId, name, visible, focusRequest, size, onResize, onClose }: {
  id: string; workspaceId: string; name: string; visible: boolean; focusRequest: number;
  /** Height as a percentage of the area the page and the panel share. */
  size: number; onResize: (size: number) => void; onClose: () => void;
}) {
  return <section id={id} data-slot="terminal-panel" data-workspace={workspaceId} aria-label={`${name} 터미널`} hidden={!visible}
    className="relative flex max-h-[75%] min-h-40 shrink-0 flex-col border-t bg-background" style={{ height: `${size}%` }}>
    <div role="separator" tabIndex={0} aria-label="터미널 높이 조절" aria-orientation="horizontal"
      aria-valuemin={MIN_SIZE} aria-valuemax={MAX_SIZE} aria-valuenow={size}
      className="absolute inset-x-0 -top-1.5 z-10 h-3 cursor-row-resize touch-none outline-none after:absolute after:inset-x-0 after:top-1 after:h-1 hover:after:bg-primary/60 focus-visible:after:bg-primary"
      onPointerDown={(event) => {
        event.preventDefault();
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={(event) => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
        const area = event.currentTarget.parentElement?.parentElement?.getBoundingClientRect();
        if (area) onResize(clamp(((area.bottom - event.clientY) / area.height) * 100));
      }}
      onKeyDown={(event) => {
        const next = { ArrowUp: size + 5, ArrowDown: size - 5, Home: MIN_SIZE, End: MAX_SIZE }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        onResize(clamp(next));
      }} />
    <WorkspaceTerminal workspaceId={workspaceId} name={name} focusRequest={focusRequest} onClose={onClose} />
  </section>;
}
