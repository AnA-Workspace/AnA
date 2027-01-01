"use client";

import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { invertedEffects } from "@codemirror/commands";
import { diagnosticCount } from "@codemirror/lint";
import { Compartment, EditorState, StateEffect, StateField, type Extension } from "@codemirror/state";
import { EditorView, keymap, type Command as EditorAction } from "@codemirror/view";
import { Button } from "@/components/ui/button";
import {
  Command, CommandDialog, CommandEmpty, CommandInput, CommandItem, CommandList, CommandShortcut,
} from "@/components/ui/command";
import { proseCompletion } from "@/lib/editor/completions";
import { findLanguage, loadLanguage } from "@/lib/editor/language";
import { editorCommands, editorSetup, shortcutLabel, toggleProblems } from "@/lib/editor/setup";
import { listSymbols, type EditorSymbol } from "@/lib/editor/symbols";

const normalize = (source: string) => source.replace(/\r\n?/g, "\n");
// Store one character per line break, with an empty value for LF-only files.
const crlf = "\0";
const restoreEndings = StateEffect.define<string>();

function readEndings(source: string) {
  if (!source.includes("\r")) return "";
  return source.match(/\r\n|\r|\n/g)!.map((ending) => ending === "\r\n" ? crlf : ending).join("");
}

const lineEndings = StateField.define<string>({
  create: () => "",
  update(endings, tr) {
    // Grouped undo applies effects from newest to oldest. The last one is
    // the snapshot from before the first edit that changed the endings.
    const restored = tr.effects.findLast((effect) => effect.is(restoreEndings));
    if (restored) return restored.value;
    if (!endings || !tr.docChanged || tr.isUserEvent("undo") || tr.isUserEvent("redo")) return endings;

    const doc = tr.startState.doc;
    const pieces = [];
    let previous = 0;
    tr.changes.iterChanges((from, to, _fromNew, _toNew, insert) => {
      const start = doc.lineAt(from).number - 1;
      const end = doc.lineAt(to).number - 1;
      const added = insert.lines - 1;
      if (start === end && !added) return;
      const nearby = endings[start] ?? endings[start - 1] ?? "\n";
      const reused = endings.slice(start, Math.min(end, start + added));
      pieces.push(endings.slice(previous, start), reused, nearby.repeat(added - reused.length));
      previous = end;
    });
    if (!pieces.length) return endings;
    pieces.push(endings.slice(previous));
    const next = pieces.join("");
    return /[\r\0]/.test(next) ? next : "";
  },
});

const lineEndingHistory = invertedEffects.of((tr) => {
  const before = tr.startState.field(lineEndings);
  return before === tr.state.field(lineEndings) ? [] : [restoreEndings.of(before)];
});

function readSource(state: EditorState) {
  const doc = state.doc.toString();
  const endings = state.field(lineEndings);
  let line = 0;
  return endings ? doc.replace(/\n/g, () => {
    const ending = endings[line++];
    return ending === crlf ? "\r\n" : ending;
  }) : doc;
}

const emptyStatus = { line: 1, column: 1, selected: 0, cursors: 1, problems: 0 };

function readStatus(state: EditorState) {
  const { main, ranges } = state.selection;
  const line = state.doc.lineAt(main.head);
  return {
    line: line.number, column: main.head - line.from + 1, cursors: ranges.length,
    selected: ranges.reduce((total, range) => total + range.to - range.from, 0), problems: diagnosticCount(state),
  };
}

export function SourceEditor({ name, source, language, onChange, onSave }: {
  name: string;
  source: string;
  language: string | undefined;
  onChange: (source: string) => void;
  onSave?: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const editor = useRef<{ view: EditorView; createState: (source: string) => EditorState } | null>(null);
  const current = useRef({ source, onChange });

  useLayoutEffect(() => {
    const changed = source !== current.current.source;
    current.current = { source, onChange };
    // A replacement from disk or another pane starts a fresh local history.
    if (changed && editor.current) {
      const { view, createState } = editor.current;
      view.setState(createState(source));
      // Replacing the state does not reach the update listener.
      view.dispatch({});
    }
  }, [source, onChange]);

  const [status, setStatus] = useState(emptyStatus);
  const [languageState, setLanguageState] = useState<"loading" | "ready" | "failed">("loading");
  const [palette, setPalette] = useState<"commands" | "symbols" | null>(null);
  const [symbols, setSymbols] = useState<EditorSymbol[]>([]);
  const selectedCommand = useRef<EditorAction | null>(null);
  const found = useMemo(() => findLanguage(name, language), [name, language]);

  const openSymbols = (view: EditorView) => {
    setSymbols(listSymbols(view.state));
    setPalette("symbols");
    return true;
  };

  useLayoutEffect(() => {
    let active = true;
    const languageSlot = new Compartment();
    let languageSupport: Extension = EditorState.languageData.of(() => [{ autocomplete: proseCompletion }]);

    const createState = (source: string) => EditorState.create({
      doc: normalize(source),
      extensions: [
        keymap.of([
          { key: "F1", run: () => { setPalette("commands"); return true; } },
          { key: "Mod-Shift-o", run: openSymbols },
        ]),
        editorSetup(source, name), languageSlot.of(languageSupport),
        lineEndings.init(() => readEndings(source)), lineEndingHistory,
        EditorView.contentAttributes.of({
          "aria-label": `${name} 편집`, spellcheck: "false",
          "aria-description": "F1로 명령을 엽니다. Tab은 들여쓰기입니다. 열린 목록을 닫은 뒤 Esc, Tab으로 편집기를 벗어납니다.",
        }),
        EditorView.updateListener.of((update) => {
          const next = readStatus(update.state);
          setStatus((previous) => Object.entries(next).every(([key, value]) => previous[key as keyof typeof next] === value) ? previous : next);
          if (!update.docChanged && update.state.field(lineEndings) === update.startState.field(lineEndings)) return;
          const previous = current.current;
          const source = readSource(update.state);
          if (source === previous.source) return;
          current.current = { ...previous, source };
          previous.onChange(source);
        }),
      ],
    });
    const parent = host.current!;
    const view = new EditorView({ parent, state: createState(current.current.source) });
    editor.current = { view, createState };

    // A key the editor used must not also close a dialog or trigger an app shortcut.
    const keepKey = (event: KeyboardEvent) => { if (event.defaultPrevented) event.stopPropagation(); };
    parent.addEventListener("keydown", keepKey);

    if (found) {
      void loadLanguage(found, name).then((support) => {
        if (!active) return;
        languageSupport = support;
        view.dispatch({ effects: languageSlot.reconfigure(support) });
        setLanguageState("ready");
      }).catch(() => { if (active) setLanguageState("failed"); });
    }
    return () => {
      active = false;
      parent.removeEventListener("keydown", keepKey);
      editor.current = null;
      view.destroy();
    };
  }, [found, name]);

  const run = (command: EditorAction) => {
    const view = editor.current?.view;
    if (!view) return;
    view.focus();
    command(view);
  };
  const choose = (command: EditorAction) => {
    selectedCommand.current = command;
    setPalette(null);
  };
  const languageLabel = !found ? "일반 텍스트"
    : languageState === "failed" ? `${found.name} 기능을 불러오지 못했습니다`
      : languageState === "loading" ? `${found.name} 불러오는 중…` : found.name;

  return <div className="source-editor flex min-h-0 min-w-0 flex-1 flex-col bg-background text-sm" onKeyDown={(event) => {
    if (!onSave || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.key.toLowerCase() !== "s") return;
    event.preventDefault();
    onSave();
  }}>
    <div ref={host} className="min-h-0 min-w-0 flex-1" />
    <div role="group" aria-label="편집기 도구" className="flex shrink-0 flex-wrap items-center gap-x-1 border-t px-2 py-0.5 text-xs text-muted-foreground">
      <Button variant="ghost" size="xs" aria-haspopup="dialog" aria-keyshortcuts="F1" onClick={() => setPalette("commands")}>명령 <span aria-hidden="true">F1</span></Button>
      <Button variant="ghost" size="xs" aria-haspopup="dialog" onClick={() => run(openSymbols)}>기호</Button>
      <Button variant="ghost" size="xs" onClick={() => run(toggleProblems)}>문제 {status.problems}개</Button>
      <span className="ml-auto flex flex-wrap gap-x-3 tabular-nums">
        {status.cursors > 1 && <span>커서 {status.cursors}개</span>}
        {status.selected > 0 && <span>{status.selected}자 선택</span>}
        <span>{status.line}줄 {status.column}열</span>
        <span>{languageLabel}</span>
      </span>
    </div>
    <CommandDialog title={palette === "symbols" ? "기호로 이동" : "편집기 명령"}
      description={palette === "symbols" ? "이동할 기호를 선택하세요." : "실행할 명령을 선택하세요."}
      open={palette !== null} onOpenChange={(open) => { if (!open) setPalette(null); }}
      onOpenChangeComplete={(open) => {
        if (open) return;
        const command = selectedCommand.current ?? (() => true);
        selectedCommand.current = null;
        run(command);
      }}>
      {palette === "symbols" ? <Command>
        <CommandInput aria-label="기호 검색" placeholder="기호 검색" />
        <CommandList>
          <CommandEmpty>{symbols.length ? "일치하는 기호가 없습니다." : "이 파일에서 찾은 기호가 없습니다."}</CommandEmpty>
          {symbols.map((symbol) => <CommandItem key={symbol.from} value={`${symbol.name} ${symbol.from}`}
            onSelect={() => choose((view) => {
              view.dispatch({ selection: { anchor: symbol.from }, effects: EditorView.scrollIntoView(symbol.from, { y: "center" }) });
              return true;
            })}>
            <span className="min-w-0 truncate font-mono" style={{ paddingLeft: `${Math.min(symbol.depth, 6) * 0.75}rem` }}>{symbol.name}</span>
            <CommandShortcut className="shrink-0 tracking-normal">{symbol.kind} · {symbol.line}줄</CommandShortcut>
          </CommandItem>)}
        </CommandList>
      </Command> : <Command>
        <CommandInput aria-label="명령 검색" placeholder="명령 검색" />
        <CommandList>
          <CommandEmpty>일치하는 명령이 없습니다.</CommandEmpty>
          {[...editorCommands, { label: "기호로 이동", key: "Mod-Shift-o", run: openSymbols }].map((command) =>
            <CommandItem key={command.label} value={command.label} onSelect={() => choose(command.run)}>
              {command.label}
              <CommandShortcut className="shrink-0 tracking-normal">{shortcutLabel(command)}</CommandShortcut>
            </CommandItem>)}
        </CommandList>
      </Command>}
    </CommandDialog>
  </div>;
}
