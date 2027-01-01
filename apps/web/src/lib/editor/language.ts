import { LanguageDescription, type LanguageSupport } from "@codemirror/language";
import { languages } from "@codemirror/language-data";
import type { Extension } from "@codemirror/state";
import { cssIgnored, htmlIgnored, javascriptIgnored, jsonDiagnostics, pythonIgnored, syntaxDiagnostics } from "./diagnostics";
import { javascriptCompletions, jsonCompletion, markdownCompletions, pythonCompletions, wordCompletion } from "./completions";

// Names used by the chat highlighter that differ from CodeMirror's.
const renamed = new Map([["docker", "Dockerfile"]]);

const byName = (name: string) => LanguageDescription.matchLanguageName(languages, name, false);

export function findLanguage(filename: string, language: string | undefined) {
  if (/\.(?:jsonc|json5)$/i.test(filename)) return byName("json");
  return LanguageDescription.matchFilename(languages, filename)
    ?? (language ? byName(renamed.get(language) ?? language) : null)
    ?? LanguageDescription.matchFilename(languages, filename.toLowerCase());
}

async function withJavascript(support: LanguageSupport, typescript = false): Promise<Extension> {
  const { javascriptLanguage } = await import("@codemirror/lang-javascript");
  return [support, javascriptCompletions(typescript).map((autocomplete) => javascriptLanguage.data.of({ autocomplete }))];
}

export async function loadLanguage(found: LanguageDescription, filename: string): Promise<Extension> {
  switch (found.name) {
    case "JavaScript":
      // .js files often contain JSX, and the JSX grammar also reads plain JavaScript.
      return [await withJavascript(await byName("jsx")!.load()), syntaxDiagnostics(javascriptIgnored)];
    case "JSX":
      return [await withJavascript(await found.load()), syntaxDiagnostics(javascriptIgnored)];
    case "TypeScript":
    case "TSX":
      return [await withJavascript(await found.load(), true), syntaxDiagnostics(javascriptIgnored)];
    case "HTML":
      return [await withJavascript(await found.load()), syntaxDiagnostics(htmlIgnored)];
    case "Python": {
      const support = await found.load();
      return [support, pythonCompletions.map((autocomplete) => support.language.data.of({ autocomplete })), syntaxDiagnostics(pythonIgnored)];
    }
    case "CSS":
      return [await found.load(), syntaxDiagnostics(cssIgnored)];
    case "JSON": {
      const support = await found.load();
      // These files allow comments and trailing commas, which JSON.parse rejects.
      const relaxed = /\.(?:jsonc|json5)$|^(?:tsconfig|jsconfig)\b.*\.json$/i.test(filename);
      return [support, support.language.data.of({ autocomplete: jsonCompletion }), relaxed ? [] : jsonDiagnostics];
    }
    case "Markdown": {
      const { markdown, markdownLanguage } = await import("@codemirror/lang-markdown");
      return [
        markdown({ base: markdownLanguage, codeLanguages: languages }),
        markdownCompletions.map((autocomplete) => markdownLanguage.data.of({ autocomplete })),
      ];
    }
    default:
      return [await found.load(), wordCompletion];
  }
}
