import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import type { EditorState } from "@codemirror/state";
import type { SyntaxNode } from "@lezer/common";

export type EditorSymbol = { name: string; kind: string; line: number; from: number; depth: number };

const limit = 500;
const kinds: Record<string, string> = {
  // JavaScript and TypeScript, Java
  FunctionDeclaration: "함수", ClassDeclaration: "클래스", MethodDeclaration: "메서드", InterfaceDeclaration: "인터페이스",
  TypeAliasDeclaration: "타입", EnumDeclaration: "열거형", NamespaceDeclaration: "네임스페이스",
  // Python
  FunctionDefinition: "함수", ClassDefinition: "클래스",
  // Go and Rust
  FunctionDecl: "함수", MethodDecl: "메서드", TypeSpec: "타입",
  FunctionItem: "함수", StructItem: "구조체", EnumItem: "열거형", TraitItem: "트레이트",
};
const names = ["VariableDefinition", "TypeDefinition", "PropertyDefinition", "PrivatePropertyDefinition", "VariableName",
  "Definition", "DefName", "FieldName", "BoundIdentifier", "TypeIdentifier"];

function named(node: SyntaxNode) {
  for (const name of names) {
    const child = node.getChild(name);
    if (child) return child;
  }
  return null;
}

export function listSymbols(state: EditorState): EditorSymbol[] {
  const { doc } = state;
  const found: EditorSymbol[] = [];
  const open: number[] = [];
  const add = (kind: string, from: number, to: number, depth = open.length) => {
    const name = doc.sliceString(from, Math.min(to, from + 120)).replace(/\s+/g, " ").trim();
    if (name) found.push({ name, kind, line: doc.lineAt(from).number, from, depth });
  };
  (ensureSyntaxTree(state, doc.length, 300) ?? syntaxTree(state)).iterate({
    enter(ref) {
      if (found.length >= limit) return false;
      while (open.length && open[open.length - 1] <= ref.from) open.pop();
      const { name } = ref;
      const heading = /^(?:ATX|Setext)Heading(\d)$/.exec(name);
      if (heading) {
        const line = doc.lineAt(ref.from);
        const mark = heading[0].startsWith("ATX") ? /^\s*#+\s*/.exec(line.text)?.[0].length ?? 0 : 0;
        add(`제목 ${heading[1]}`, line.from + mark, line.to, Number(heading[1]) - 1);
      } else if (Object.hasOwn(kinds, name)) {
        const id = named(ref.node);
        if (id) {
          add(kinds[name], id.from, id.to);
          open.push(ref.to);
        }
      } else if (name === "VariableDeclaration" || name === "AssignStatement") {
        const parent = ref.node.parent?.name;
        if (parent === "Script" || parent === "ExportDeclaration") {
          const id = ref.node.getChild("VariableDefinition") ?? ref.node.getChild("VariableName");
          if (id) add("변수", id.from, id.to);
        }
      } else if (name === "RuleSet" || name === "MediaStatement" || name === "KeyframesStatement") {
        const block = ref.node.getChild("Block") ?? ref.node.getChild("KeyframeList");
        add(name === "RuleSet" ? "선택자" : "규칙", ref.from, block?.from ?? ref.to);
        open.push(ref.to);
      } else if (name === "Property" && open.length < 2) {
        const key = ref.node.getChild("PropertyName");
        if (key) {
          add("속성", key.from + 1, key.to - 1);
          open.push(ref.to);
        }
      } else if (name === "Attribute" && /^id\s*=/i.test(doc.sliceString(ref.from, ref.from + 10))) {
        add("요소", ref.from, ref.to);
      }
    },
  });
  return found;
}
