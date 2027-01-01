import { completeAnyWord, completeFromList, ifNotIn, snippetCompletion, type Completion, type CompletionContext, type CompletionSource } from "@codemirror/autocomplete";
import { syntaxTree } from "@codemirror/language";
import { EditorState, type Text } from "@codemirror/state";
import type { SyntaxNode, SyntaxNodeRef, Tree } from "@lezer/common";

const identifier = /^[\w$\xa1-\uffff]*$/;
const words = (text: string, type: string): Completion[] => text.split(" ").map((label) => ({ label, type }));

export const wordCompletion = EditorState.languageData.of(() => [{ autocomplete: completeAnyWord }]);

// Prose should not open suggestions, or take over Enter, while someone is writing.
export const proseCompletion: CompletionSource = (context) => context.explicit ? completeAnyWord(context) : null;

const markdownSnippets = completeFromList([
  snippetCompletion("[${text}](${url})", { label: "link", detail: "링크", type: "text" }),
  snippetCompletion("![${alt}](${url})", { label: "image", detail: "이미지", type: "text" }),
  snippetCompletion("```${language}\n${}\n```", { label: "code", detail: "코드 블록", type: "text" }),
  snippetCompletion("| ${name} | ${value} |\n| --- | --- |\n| ${} |  |", { label: "table", detail: "표", type: "text" }),
]);
export const markdownCompletions: CompletionSource[] = [
  proseCompletion,
  (context) => context.explicit ? markdownSnippets(context) : null,
];

type Scan = { tree: Tree; doc: Text; pos: number };
const text = (doc: Text, node: { from: number; to: number }) => doc.sliceString(node.from, node.to);

// Keep suggestions quick in large files by reading only the code around the cursor.
function scan({ tree, pos }: Scan, enter: (node: SyntaxNodeRef) => void) {
  tree.iterate({ from: Math.max(0, pos - 100_000), to: pos + 100_000, enter });
}

function collect(add: (push: (label: string, type: string) => void) => void): Completion[] {
  const found = new Map<string, Completion>();
  add((label, type) => { if (label && !found.has(label)) found.set(label, { label, type }); });
  return [...found.values()];
}

function enclosing(node: SyntaxNode, name: string) {
  let current: SyntaxNode | null = node;
  while (current && current.name !== name) current = current.parent;
  return current;
}

function memberSource(resolve: (object: SyntaxNode, scope: Scan) => Completion[] | null): CompletionSource {
  return (context: CompletionContext) => {
    const tree = syntaxTree(context.state);
    const node = tree.resolveInner(context.pos, -1);
    const typed = node.name === "PropertyName";
    if (!typed && node.name !== "." && node.name !== "?.") return null;
    const object = node.parent?.name === "MemberExpression" ? node.parent.firstChild : null;
    if (!object) return null;
    const scope = { tree, doc: context.state.doc, pos: context.pos };
    // Without a type checker, an unknown object falls back to member names used in this file.
    const options = resolve(object, scope) ?? collect((push) => scan(scope, (ref) => {
      if (/^(?:PropertyName|PropertyDefinition)$/.test(ref.name) && ref.to !== context.pos) push(text(scope.doc, ref), "property");
    }));
    return options.length ? { from: typed ? node.from : context.pos, options, validFor: identifier } : null;
  };
}

// Read property descriptors, never values, so that no getter on the page runs.
function members(target: object): Completion[] {
  return collect((push) => {
    for (let current: object | null = target; current && current !== Object.prototype && current !== Function.prototype; current = Object.getPrototypeOf(current)) {
      for (const [name, property] of Object.entries(Object.getOwnPropertyDescriptors(current))) {
        if (/^[a-zA-Z]\w*$/.test(name) && name !== "constructor") push(name, typeof property.value === "function" ? "method" : "property");
      }
    }
  });
}

const globalNames = "console Math JSON Object Array Promise Number String Date Reflect Intl Symbol URL document navigator localStorage sessionStorage";
const instanceNames = "Array String Number Date Map Set WeakMap Promise RegExp URL URLSearchParams Error AbortController FormData Headers Request Response";

function globalMembers(name: string) {
  if (!globalNames.split(" ").includes(name)) return null;
  // The prototypes list the API without exposing what this page has stored.
  if (/Storage$/.test(name)) return members(Storage.prototype);
  if (name === "document") return members(Document.prototype);
  if (name === "navigator") return members(Navigator.prototype);
  return members((globalThis as unknown as Record<string, object>)[name]);
}

function instanceMembers(name: string) {
  const builtin = { string: "String", number: "Number" }[name] ?? name;
  if (!instanceNames.split(" ").includes(builtin)) return null;
  return members((globalThis as unknown as Record<string, { prototype: object }>)[builtin].prototype);
}

function javascriptBody(body: SyntaxNode, { doc }: Scan) {
  return collect((push) => {
    for (let child = body.firstChild; child; child = child.nextSibling) {
      if (child.getChild("static")) continue;
      const name = child.getChild("PropertyDefinition") ?? child.getChild("PrivatePropertyDefinition");
      if (name) push(text(doc, name), /^Method/.test(child.name) || child.getChild("ParamList") ? "method" : "property");
    }
  });
}

function javascriptNamed(name: string, scope: Scan): Completion[] | null {
  let body: SyntaxNode | null = null;
  scan(scope, (ref) => {
    if (!/^(?:Class|Interface|TypeAlias)Declaration$/.test(ref.name)) return;
    const id = ref.node.getChild("VariableDefinition") ?? ref.node.getChild("TypeDefinition");
    if (id && text(scope.doc, id) === name) body = ref.node.getChild("ClassBody") ?? ref.node.getChild("ObjectType");
  });
  return body ? javascriptBody(body, scope) : instanceMembers(name);
}

function javascriptMembers(node: SyntaxNode | null, scope: Scan, depth = 0): Completion[] | null {
  if (!node || depth > 4) return null;
  const { doc, pos } = scope;
  switch (node.name) {
    case "String": case "TemplateString": return instanceMembers("String");
    case "ArrayExpression": case "ArrayType": return instanceMembers("Array");
    case "RegExp": return instanceMembers("RegExp");
    case "ObjectExpression": case "ObjectType": return javascriptBody(node, scope);
    case "TypeAnnotation": return javascriptMembers(node.lastChild, scope, depth + 1);
    case "TypeName": return javascriptNamed(text(doc, node), scope);
    case "ParameterizedType": case "InstantiationExpression": return javascriptMembers(node.firstChild, scope, depth + 1);
    case "NewExpression": {
      const callee = node.getChild("VariableName") ?? node.getChild("InstantiationExpression")?.getChild("VariableName");
      return callee ? javascriptNamed(text(doc, callee), scope) : null;
    }
    case "this": {
      const body = enclosing(node, "ClassBody");
      return body && javascriptBody(body, scope);
    }
    case "VariableName": {
      const name = text(doc, node);
      let definition: SyntaxNode | null = null;
      scan(scope, (ref) => {
        if (ref.name === "VariableDefinition" && ref.from < pos && text(doc, ref) === name) definition = ref.node;
      });
      if (!definition) return globalMembers(name);
      let value = (definition as SyntaxNode).nextSibling;
      if (value?.name === "Equals") value = value.nextSibling;
      return javascriptMembers(value, scope, depth + 1);
    }
    default: return null;
  }
}

const javascriptSkip = ["TemplateString", "String", "RegExp", "LineComment", "BlockComment", "VariableDefinition", "TypeDefinition",
  "PropertyDefinition", "PropertyName", "PrivatePropertyName", "JSXText", "JSXAttributeValue", "JSXIdentifier", ".", "?."];
const javascriptWords = [...words("async await null undefined", "keyword"), ...words(`${globalNames} Map Set Error RegExp fetch window setTimeout clearTimeout`, "variable")];
const typescriptWords = words("string number boolean unknown any never void readonly keyof satisfies as Record Partial Required Pick Omit Readonly ReturnType", "type");

export const javascriptCompletions = (typescript: boolean): CompletionSource[] => [
  memberSource(javascriptMembers),
  ifNotIn(javascriptSkip, completeFromList(typescript ? [...javascriptWords, ...typescriptWords] : javascriptWords)),
];

const pythonTypes: Record<string, string> = {
  str: "capitalize casefold center count encode endswith expandtabs find format index isalnum isalpha isdigit islower isspace isupper join ljust lower lstrip partition removeprefix removesuffix replace rfind rjust rsplit rstrip split splitlines startswith strip swapcase title translate upper zfill",
  list: "append clear copy count extend index insert pop remove reverse sort",
  dict: "clear copy fromkeys get items keys pop popitem setdefault update values",
  set: "add clear copy difference discard intersection isdisjoint issubset issuperset pop remove symmetric_difference union update",
};
const pythonModules: Record<string, string> = {
  os: "chdir environ getcwd getenv getpid listdir makedirs mkdir path remove rename replace scandir sep stat unlink walk",
  sys: "argv executable exit modules path platform stderr stdin stdout version version_info",
  json: "JSONDecodeError dump dumps load loads",
  re: "DOTALL IGNORECASE MULTILINE compile escape findall finditer fullmatch match search split sub",
  math: "ceil cos e exp floor gcd hypot inf isclose isfinite isnan log log10 log2 pi pow prod sin sqrt tan trunc",
  asyncio: "CancelledError Event Lock Queue Semaphore TaskGroup create_task gather run sleep timeout to_thread wait wait_for",
};

function pythonClass(body: SyntaxNode, { doc }: Scan) {
  return collect((push) => {
    body.cursor().iterate((ref) => {
      if (ref.name === "FunctionDefinition" && ref.node.parent?.name !== "Body") return;
      const owner = ref.node.parent;
      if (ref.name === "VariableName" && owner?.name === "FunctionDefinition") push(text(doc, ref), "method");
      else if (ref.name === "VariableName" && owner?.name === "AssignStatement" && owner.parent?.from === body.from) push(text(doc, ref), "property");
      else if (ref.name === "PropertyName" && owner?.parent?.name === "AssignStatement" && /^(?:self|cls)\./.test(text(doc, owner))) push(text(doc, ref), "property");
    });
  });
}

function pythonNamed(name: string, scope: Scan): Completion[] | null {
  if (Object.hasOwn(pythonTypes, name)) return words(pythonTypes[name], "method");
  let body: SyntaxNode | null = null;
  scan(scope, (ref) => {
    if (ref.name !== "ClassDefinition") return;
    const id = ref.node.getChild("VariableName");
    if (id && text(scope.doc, id) === name) body = ref.node.getChild("Body");
  });
  return body && pythonClass(body, scope);
}

function pythonMembers(node: SyntaxNode | null, scope: Scan, depth = 0): Completion[] | null {
  if (!node || depth > 4) return null;
  const { doc, pos } = scope;
  switch (node.name) {
    case "String": case "FormatString": return pythonNamed("str", scope);
    case "ArrayExpression": case "ArrayComprehensionExpression": return pythonNamed("list", scope);
    case "DictionaryExpression": case "DictionaryComprehensionExpression": return pythonNamed("dict", scope);
    case "SetExpression": case "SetComprehensionExpression": return pythonNamed("set", scope);
    case "TypeDef": return node.lastChild && pythonNamed(text(doc, node.lastChild).split("[")[0], scope);
    case "CallExpression": return node.firstChild?.name === "VariableName" ? pythonNamed(text(doc, node.firstChild), scope) : null;
    case "VariableName": {
      const name = text(doc, node);
      if (name === "self" || name === "cls") {
        const body = enclosing(node, "ClassDefinition")?.getChild("Body");
        return body ? pythonClass(body, scope) : null;
      }
      let value: SyntaxNode | null = null;
      scan(scope, (ref) => {
        if (ref.name !== "VariableName" || ref.from >= pos || text(doc, ref) !== name) return;
        const next = ref.node.nextSibling;
        if (next?.name === "TypeDef") value = next;
        else if (next?.name === "AssignOp" && ref.node.parent?.name === "AssignStatement") value = next.nextSibling;
      });
      if (value) return pythonMembers(value, scope, depth + 1);
      return Object.hasOwn(pythonModules, name) ? words(pythonModules[name], "property") : null;
    }
    default: return null;
  }
}

export const pythonCompletions: CompletionSource[] = [
  memberSource(pythonMembers),
  ifNotIn(["String", "FormatString", "Comment", "PropertyName", "."], completeFromList(
    words("and as assert async await break case continue del elif else except finally global in is lambda match nonlocal not or pass raise return with yield", "keyword"))),
];

export const jsonCompletion: CompletionSource = (context) => {
  const tree = syntaxTree(context.state);
  const doc = context.state.doc;
  const node = tree.resolveInner(context.pos, -1);
  if (node.name === "PropertyName" && context.pos > node.from
    && (context.pos < node.to || doc.sliceString(node.to - 1, node.to) !== '"')) {
    const options = collect((push) => scan({ tree, doc, pos: context.pos }, (ref) => {
      if (ref.name === "PropertyName" && ref.from !== node.from) push(text(doc, ref).slice(1, -1), "property");
    }));
    return { from: node.from + 1, options, validFor: /^[^"\\]*$/ };
  }
  if (node.name === "String" || node.name === "PropertyName") return null;
  const word = context.matchBefore(/[a-z]+$/);
  const emptyValue = context.explicit && (
    !doc.toString().trim()
    || node.name === ":"
    || ((node.name === "Property" || node.name === "Array") && node.lastChild?.type.isError)
    || ((node.name === "[" || node.name === ",") && node.parent?.name === "Array")
  );
  return word || emptyValue
    ? { from: word?.from ?? context.pos, options: words("true false null", "constant"), validFor: /^[a-z]*$/ }
    : null;
};
