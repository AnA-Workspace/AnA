/** The workspace is part of the type because a browser hides the dragged data
 *  until the drop: only the type can tell a target whether to light up.
 *  Hex, since types are lowercased and workspace ids are not. */
export function fileDragType(workspaceId: string) {
  const id = Array.from(new TextEncoder().encode(workspaceId), (byte) => byte.toString(16).padStart(2, "0"));
  return `application/x-ana-file-${id.join("")}`;
}

export function isWorkspaceRelativePath(path: string) {
  return !/\p{Cc}/u.test(path) && path.split(/[\\/]/).every((part) => part !== "" && part !== "." && part !== "..");
}
