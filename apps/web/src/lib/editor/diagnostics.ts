import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import { linter, type Diagnostic } from "@codemirror/lint";
import type { EditorState, Text } from "@codemirror/state";
import type { SyntaxNode, Tree } from "@lezer/common";

type Ignored = (node: SyntaxNode, doc: Text) => boolean;

const limit = 100;

// The error can land on the line after the construct the grammar cannot read.
function nearLine(node: SyntaxNode, doc: Text, pattern: RegExp) {
  const line = doc.lineAt(node.from);
  return pattern.test(line.text) || (line.number > 1 && pattern.test(doc.line(line.number - 1).text));
}

function onlyComments(node: SyntaxNode) {
  for (let child = node.firstChild; child; child = child.nextSibling) {
    if (!child.type.isError && !/^(?:[{}]|yield|.*Comment)$/.test(child.name)) return false;
  }
  return true;
}

// A tuple target in "with" shifts the error far below, so such a file cannot be judged.
const tupleWith = new WeakMap<Text, boolean>();
function hasTupleWith(doc: Text) {
  let found = tupleWith.get(doc);
  if (found === undefined) {
    found = /^[ \t]*(?:async[ \t]+)?with\b.*\bas\s*\(/m.test(doc.toString());
    tupleWith.set(doc, found);
  }
  return found;
}

// Valid code that the Lezer grammars report as an error.
export const javascriptIgnored: Ignored = (node, doc) => {
  const parent = node.parent;
  if (parent?.name === "JSXEscape" && onlyComments(parent)) return true;
  // A long shorthand object can be read as a destructuring pattern.
  if (parent?.name === "AssignmentExpression" && /Pattern$/.test(parent.firstChild?.name ?? "")) return true;
  return nearLine(node, doc, /\)\s*:\s*(?:asserts\s+)?[\w$]+\s+is\s|\bimport\(|^\s*\[.*\]\s*=[^=]/);
};
export const pythonIgnored: Ignored = (node, doc) =>
  (node.parent?.name === "YieldStatement" && onlyComments(node.parent))
  || hasTupleWith(doc);
export const cssIgnored: Ignored = (node, doc) =>
  nearLine(node, doc, /^\s*@(?:custom-variant|utility|variant|theme|apply|plugin|source)\b|\bunicode-range\s*:/);
export const htmlIgnored: Ignored = (node, doc) => javascriptIgnored(node, doc) || cssIgnored(node, doc);

export function treeDiagnostics(tree: Tree, doc: Text, ignored: Ignored): Diagnostic[] {
  const found: Diagnostic[] = [];
  let lastLine = 0;
  tree.iterate({
    enter(ref) {
      if (found.length >= limit) return false;
      const mismatched = ref.name === "MismatchedCloseTag";
      if (!mismatched && !ref.type.isError) return;
      if (!mismatched && ignored(ref.node, doc)) return false;
      // One mistake often produces several errors on the same line.
      const line = doc.lineAt(ref.from).number;
      if (line === lastLine) return false;
      lastLine = line;
      const text = doc.sliceString(ref.from, Math.min(ref.to, ref.from + 40)).split("\n")[0].trim();
      const message = mismatched ? "짝이 맞는 여는 태그가 없습니다."
        : text ? `예상하지 못한 구문입니다: ${text}` : "이 위치에 필요한 구문이 빠졌습니다.";
      found.push({ from: ref.from, to: ref.to, severity: "warning", message });
      return false;
    },
  });
  return found;
}

// Parsing continues in the background, so check again when the tree grows.
const needsRefresh = (update: { startState: EditorState; state: EditorState }) =>
  syntaxTree(update.startState) !== syntaxTree(update.state);

export const syntaxDiagnostics = (ignored: Ignored) => linter((view) => {
  const { state } = view;
  const tree = ensureSyntaxTree(state, state.doc.length, 100);
  return tree ? treeDiagnostics(tree, state.doc, ignored) : [];
}, { delay: 400, needsRefresh });

export const jsonDiagnostics = linter(({ state }) => {
  const source = state.doc.toString();
  if (!source.trim()) return [];
  try {
    JSON.parse(source);
    return [];
  } catch (cause) {
    const detail = String((cause as Error).message);
    const position = /position (\d+)/.exec(detail);
    const place = /line (\d+) column (\d+)/.exec(detail);
    let from = source.length;
    if (position) from = Number(position[1]);
    else if (place) from = state.doc.line(Math.min(Number(place[1]), state.doc.lines)).from + Number(place[2]) - 1;
    else {
      const error = ensureSyntaxTree(state, state.doc.length, 100);
      error?.iterate({ enter: (node) => { if (node.type.isError) from = Math.min(from, node.from); } });
    }
    from = Math.min(from, source.length);
    return [{ from, to: Math.min(from + 1, source.length), severity: "error", message: "JSON 형식이 올바르지 않습니다. 쉼표, 따옴표와 괄호를 확인하세요." }];
  }
}, { delay: 400 });
