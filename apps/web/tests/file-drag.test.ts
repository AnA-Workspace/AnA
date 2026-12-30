import assert from "node:assert/strict";
import { test } from "node:test";
import { fileDragType, isWorkspaceRelativePath } from "../src/lib/file-drag.ts";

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
  for (const path of ["", "/etc/passwd", "../a", "src/../../a", "./a", "src/", "a//b", "..\\a", "a\nb", "a\0b"]) {
    assert.equal(isWorkspaceRelativePath(path), false, JSON.stringify(path));
  }
});
