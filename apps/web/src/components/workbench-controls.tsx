"use client";

import type { ComponentProps } from "react";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export function WorkspaceAction({ caption, shortcut, className, children, ...props }: ComponentProps<typeof Button> & {
  caption: string;
  shortcut?: string;
}) {
  return <Tooltip>
    <TooltipTrigger render={<Button {...props} className={cn("workspace-action workbench-touch shrink-0", className)} aria-label={props["aria-label"] ?? caption} />}>
      {children}
    </TooltipTrigger>
    <TooltipContent side="bottom" sideOffset={7}>
      {caption}{shortcut && <kbd className="rounded bg-background/15 px-1.5 py-0.5 font-mono text-[10px]">{shortcut}</kbd>}
    </TooltipContent>
  </Tooltip>;
}

export function ActivityLattice() {
  return <span aria-hidden className="workbench-lattice flex h-3 shrink-0 items-stretch gap-0.5 text-primary">
    <span className="w-0.5 rounded-full" /><span className="w-0.5 rounded-full" />
    <span className="w-0.5 rounded-full" /><span className="w-0.5 rounded-full" />
    <span className="w-0.5 rounded-full" />
  </span>;
}
