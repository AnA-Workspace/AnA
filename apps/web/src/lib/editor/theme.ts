import { syntaxHighlighting } from "@codemirror/language";
import { EditorView } from "@codemirror/view";
import { tagHighlighter, tags } from "@lezer/highlight";

const highlighter = tagHighlighter([
  { tag: [tags.comment, tags.meta, tags.quote], class: "syntax-comment" },
  { tag: [tags.keyword, tags.operatorKeyword, tags.modifier, tags.tagName, tags.heading, tags.self], class: "syntax-keyword" },
  { tag: [tags.string, tags.special(tags.string), tags.regexp, tags.attributeValue, tags.inserted, tags.monospace], class: "syntax-string" },
  { tag: [tags.number, tags.bool, tags.null, tags.atom, tags.unit, tags.color, tags.escape, tags.deleted], class: "syntax-literal" },
  { tag: [tags.function(tags.variableName), tags.function(tags.propertyName), tags.definition(tags.variableName), tags.definition(tags.propertyName),
    tags.propertyName, tags.attributeName, tags.className, tags.typeName, tags.namespace, tags.labelName, tags.link, tags.url], class: "syntax-name" },
  { tag: [tags.heading, tags.strong], class: "syntax-strong" },
  { tag: tags.emphasis, class: "syntax-emphasis" },
]);

const mix = (color: string, amount: number) => `color-mix(in srgb, var(${color}) ${amount}%, transparent)`;
const focusRing = { outline: "2px solid var(--ring)", outlineOffset: "1px" };

const theme = EditorView.theme({
  "&": { height: "100%", color: "var(--foreground)", backgroundColor: "var(--background)" },
  "&.cm-focused": { outline: "1px solid var(--ring)", outlineOffset: "-1px" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.5rem" },
  ".cm-content": { padding: "0.75rem 0", caretColor: "var(--foreground)" },
  ".cm-line": { padding: "0 0.75rem" },
  ".cm-indentGuides": {
    backgroundImage: `repeating-linear-gradient(to right, ${mix("--foreground", 20)} 0 1px, transparent 1px calc(var(--indent-unit) * 1ch))`,
    backgroundOrigin: "content-box",
    backgroundRepeat: "no-repeat",
    // Stop just short of the code so that no guide touches its first character.
    backgroundSize: "calc(var(--indent-columns) * 1ch - 1px) 100%",
  },
  ".cm-gutters": { backgroundColor: "var(--muted)", color: "var(--muted-foreground)", border: "none" },
  ".cm-activeLine": { backgroundColor: mix("--foreground", 4) },
  ".cm-activeLineGutter": { backgroundColor: mix("--foreground", 8), color: "var(--foreground)" },
  ".cm-foldGutter .cm-gutterElement": { cursor: "pointer", padding: "0 0.25rem" },
  ".cm-foldPlaceholder": { backgroundColor: "var(--muted)", borderColor: "var(--border)", color: "var(--muted-foreground)", padding: "0 0.375rem" },
  ".cm-cursor, .cm-dropCursor": { borderLeftColor: "var(--foreground)" },
  ".cm-selectionBackground": { background: mix("--ring", 25) },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground": { background: mix("--ring", 35) },
  ".cm-selectionMatch": { backgroundColor: mix("--ring", 18) },
  ".cm-searchMatch": { backgroundColor: mix("--signal", 22) },
  ".cm-searchMatch-selected": { backgroundColor: mix("--signal", 45), outline: "1px solid var(--signal)" },
  "&.cm-focused .cm-matchingBracket": { backgroundColor: mix("--ring", 22), outline: "1px solid var(--ring)" },
  "&.cm-focused .cm-nonmatchingBracket": { backgroundColor: mix("--destructive", 18), outline: "1px solid var(--destructive)" },
  ".cm-snippetField": { backgroundColor: mix("--foreground", 10) },

  ".cm-tooltip": { backgroundColor: "var(--popover)", color: "var(--popover-foreground)", border: "1px solid var(--border)", borderRadius: "var(--radius-md)", overflow: "hidden" },
  ".cm-tooltip.cm-tooltip-autocomplete > ul": { fontFamily: "var(--font-mono)", fontSize: "0.8125rem", minWidth: "min(16rem, 80vw)", maxWidth: "min(32rem, 90vw)", maxHeight: "16rem" },
  ".cm-tooltip.cm-tooltip-autocomplete > ul > li": { display: "flex", gap: "1rem", padding: "0.1875rem 0.5rem", lineHeight: "1.25rem" },
  ".cm-tooltip-autocomplete ul li[aria-selected]": { background: "var(--primary)", color: "var(--primary-foreground)" },
  ".cm-completionLabel": { flex: "1", overflow: "hidden", textOverflow: "ellipsis" },
  ".cm-completionDetail": { display: "none" },
  ".cm-completionKind": { fontFamily: "var(--font-sans)", fontSize: "0.75rem", color: "var(--muted-foreground)" },
  "li[aria-selected] .cm-completionKind": { color: "inherit" },

  ".cm-panels": { backgroundColor: "var(--card)", color: "var(--card-foreground)", fontFamily: "var(--font-sans)" },
  ".cm-panels.cm-panels-top": { borderBottom: "1px solid var(--border)" },
  ".cm-panels.cm-panels-bottom": { borderTop: "1px solid var(--border)" },
  ".cm-panel.cm-search": { padding: "0.375rem 2.25rem 0.375rem 0.5rem" },
  ".cm-panel.cm-search label": { display: "inline-flex", alignItems: "center", fontSize: "0.75rem" },
  ".cm-panel .cm-textfield": { maxWidth: "100%", height: "1.75rem", padding: "0 0.5rem", fontSize: "0.8125rem", color: "var(--foreground)", backgroundColor: "var(--background)", border: "1px solid var(--input)", borderRadius: "var(--radius-sm)" },
  ".cm-panel .cm-button": { height: "1.75rem", padding: "0 0.625rem", fontSize: "0.75rem", color: "var(--foreground)", background: "var(--background)", border: "1px solid var(--border)", borderRadius: "var(--radius-sm)", cursor: "pointer" },
  ".cm-panel .cm-button:hover": { background: "var(--muted)" },
  ".cm-panel .cm-button:focus-visible, .cm-panel .cm-textfield:focus-visible, .cm-panel [name=close]:focus-visible, .cm-panel input[type=checkbox]:focus-visible, .cm-panel ul:focus-visible": focusRing,
  ".cm-panel.cm-search [name=close], .cm-panel.cm-panel-lint [name=close], .cm-dialog-close": { top: "0.375rem", right: "0.375rem", width: "1.75rem", height: "1.75rem", fontSize: "1rem", cursor: "pointer" },
  ".cm-panel.cm-dialog": { padding: "0.375rem 2.25rem 0.375rem 0.5rem", fontSize: "0.8125rem" },
  ".cm-panel.cm-panel-lint ul": { maxHeight: "8rem", paddingRight: "2.25rem" },
  ".cm-panel.cm-panel-lint ul [aria-selected], .cm-panel.cm-panel-lint ul:focus [aria-selected]": { backgroundColor: "var(--muted)", color: "var(--foreground)" },
  ".cm-diagnostic, .cm-diagnostic-error, .cm-diagnostic-warning": { borderLeft: "none", marginLeft: "0", padding: "0.375rem 0.625rem", fontSize: "0.8125rem" },

  ".syntax-comment": { color: "var(--syntax-comment)" },
  ".syntax-keyword": { color: "var(--syntax-keyword)" },
  ".syntax-string": { color: "var(--syntax-string)" },
  ".syntax-literal": { color: "var(--syntax-literal)" },
  ".syntax-name": { color: "var(--syntax-name)" },
  ".syntax-strong": { fontWeight: "600" },
  ".syntax-emphasis": { fontStyle: "italic" },
});

export const editorTheme = [theme, syntaxHighlighting(highlighter)];
