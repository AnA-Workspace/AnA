import assert from "node:assert/strict";
import { test } from "node:test";
import { activeFileDrag, endFileDrag, fileDragType, isWorkspaceRelativePath, startFileDrag } from "../src/lib/file-drag.ts";

test("drag types survive browser lowercasing and stay distinct per workspace", () => {
  const ids = ["demo", "Demo", "demo--branch", "작업"];
  const types = ids.map(fileDragType);
  assert.equal(new Set(types).size, ids.length);
  for (const type of types) assert.equal(type, type.toLowerCase());
});

test("only paths inside the workspace are accepted", () => {
  for (const path of ["a.ts", "src/my file.ts", ".env.example", "app/[id]/page.tsx", "문서/계획..md"]) {
    assert.equal(isWorkspaceRelativePath(path), true, path);
  }
  for (const path of ["", "/etc/passwd", "../a", "src/../../a", "./a", "src/", "a//b", "..\\a", "a\nb", "a\0b",
    "C:/folder/file.ts", "C:\\folder\\file.ts", "c:/file.ts", "C:file.ts"]) {
    assert.equal(isWorkspaceRelativePath(path), false, JSON.stringify(path));
  }
});

test("a drag counts only while it runs, for its own workspace, across split panes", (t) => {
  const shell = { frameElement: null };
  const frame = (slot: string) => ({ frameElement: { getAttribute: () => slot }, parent: shell });
  const enter = (view: object) => { (globalThis as { window?: unknown }).window = view; };
  t.after(() => { delete (globalThis as { window?: unknown }).window; });
  const source = { isConnected: true };

  enter(shell);
  assert.equal(activeFileDrag("demo"), null);
  startFileDrag("demo", "src/a.ts", source as Element);
  assert.equal(activeFileDrag("demo"), "src/a.ts");
  assert.equal(activeFileDrag("Demo"), null);
  enter(frame("other"));
  assert.equal(activeFileDrag("demo"), null);
  enter(frame("pane-frame"));
  assert.equal(activeFileDrag("demo"), "src/a.ts");
  endFileDrag();
  enter(shell);
  assert.equal(activeFileDrag("demo"), null);

  startFileDrag("demo", "src/a.ts", source as Element);
  source.isConnected = false;
  assert.equal(activeFileDrag("demo"), null);
});
