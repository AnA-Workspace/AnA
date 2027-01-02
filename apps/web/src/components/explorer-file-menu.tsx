"use client";

import { useEffect, useRef, type ReactNode, type RefObject } from "react";
import { ContextMenu } from "@base-ui/react/context-menu";
import { cn } from "@/lib/utils";

const itemClass = "workbench-touch flex cursor-default items-center rounded-md px-2 py-1.5 text-[13px] outline-hidden select-none data-highlighted:bg-accent data-highlighted:text-accent-foreground";

// A tap closes the menu on press, and its click then reaches whatever is underneath.
let openAtPress = false;
/** Whether the current press or key began with the menu open, so it only dismisses the menu. */
export const isDismissingFileMenu = () => openAtPress;

/** One menu for the whole tree: rows only carry `data-file-path`. */
export function ExplorerFileMenu({ open, path, row, onOpen, onClose, onRename, onAttach, onDelete, children }: {
  open: boolean;
  path: string | null;
  row: RefObject<HTMLElement | null>;
  onOpen: (path: string, row: HTMLElement) => void;
  onClose: () => void;
  onRename: () => void;
  onAttach: () => void;
  onDelete: () => void;
  children: ReactNode;
}) {
  // Rename and delete continue in a dialog, which takes the focus instead of the row.
  const dialogNext = useRef(false);
  useEffect(() => {
    const begin = () => { openAtPress = open; };
    const end = () => { setTimeout(() => { openAtPress = false; }); };
    const events = [["pointerdown", begin], ["keydown", begin], ["click", end], ["keyup", end]] as const;
    for (const [name, listener] of events) window.addEventListener(name, listener, true);
    return () => { for (const [name, listener] of events) window.removeEventListener(name, listener, true); };
  }, [open]);
  return <ContextMenu.Root open={open} onOpenChange={(next, details) => {
    if (!next) { onClose(); return; }
    const target = details.event.target;
    const file = target instanceof Element ? target.closest<HTMLElement>("[data-file-path]") : null;
    if (file) { dialogNext.current = false; onOpen(file.dataset.filePath!, file); }
    else details.cancel();
  }}>
    <ContextMenu.Trigger className="min-h-full"
      onClickCapture={(event) => {
        // Some touch browsers still send a click when a long press is released.
        if (open || openAtPress) { event.preventDefault(); event.stopPropagation(); }
      }}>
      {children}
    </ContextMenu.Trigger>
    <ContextMenu.Portal>
      <ContextMenu.Positioner className="isolate z-50 outline-hidden" sideOffset={0} alignOffset={0} collisionPadding={8}>
        <ContextMenu.Popup aria-label={`${path} 작업`} finalFocus={() => dialogNext.current ? false : row.current} onContextMenu={(event) => event.preventDefault()}
          className="min-w-36 rounded-lg bg-popover p-1 text-popover-foreground shadow-md ring-1 ring-foreground/10 outline-hidden">
          <ContextMenu.Item className={itemClass} onClick={() => { dialogNext.current = true; onRename(); }}>이름 변경</ContextMenu.Item>
          <ContextMenu.Item className={itemClass} onClick={onAttach}>대화에 올리기</ContextMenu.Item>
          <ContextMenu.Separator className="-mx-1 my-1 h-px bg-border" />
          <ContextMenu.Item className={cn(itemClass, "text-destructive data-highlighted:text-destructive")} onClick={() => { dialogNext.current = true; onDelete(); }}>삭제</ContextMenu.Item>
        </ContextMenu.Popup>
      </ContextMenu.Positioner>
    </ContextMenu.Portal>
  </ContextMenu.Root>;
}
