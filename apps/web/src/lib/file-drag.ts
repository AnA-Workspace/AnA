/** The workspace is part of the type because a browser hides the dragged data
 *  until the drop: only the type can tell a target whether to light up.
 *  Hex, since types are lowercased and workspace ids are not. */
export function fileDragType(workspaceId: string) {
  const id = Array.from(new TextEncoder().encode(workspaceId), (byte) => byte.toString(16).padStart(2, "0"));
  return `application/x-ana-file-${id.join("")}`;
}

type FileDrag = { workspaceId: string; path: string; source: Element };
type DragWindow = Window & { anaFileDrag?: FileDrag };

/** Split panes are iframes; the explorer stays in the window around them. */
function dragWindow(): DragWindow {
  return window.frameElement?.getAttribute("data-slot") === "pane-frame" ? window.parent : window;
}

export function startFileDrag(workspaceId: string, path: string, source: Element) {
  dragWindow().anaFileDrag = { workspaceId, path, source };
}

export function endFileDrag() {
  delete dragWindow().anaFileDrag;
}

/** The path being dragged from this page's explorer. Any page can offer the
 *  same drag type, so the type alone does not say where a drag came from.
 *  A source removed mid-drag may never get its dragend, so it stops counting. */
export function activeFileDrag(workspaceId: string) {
  const drag = dragWindow().anaFileDrag;
  return drag?.workspaceId === workspaceId && drag.source.isConnected ? drag.path : null;
}

export function isWorkspaceRelativePath(path: string) {
  return !/^[a-z]:/i.test(path) && !/\p{Cc}/u.test(path) && path.split(/[\\/]/).every((part) => part !== "" && part !== "." && part !== "..");
}
