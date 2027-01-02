import {
  acceptCompletion, autocompletion, closeBrackets, closeBracketsKeymap, completionKeymap, startCompletion, type Completion,
} from "@codemirror/autocomplete";
import {
  addCursorAbove, addCursorBelow, copyLineDown, defaultKeymap, deleteLine, history, historyKeymap, indentSelection, indentWithTab,
  moveLineDown, moveLineUp, redo, toggleComment, undo,
} from "@codemirror/commands";
import {
  bracketMatching, codeFolding, foldAll, foldCode, foldGutter, foldKeymap, indentOnInput, indentUnit, unfoldAll, unfoldCode,
} from "@codemirror/language";
import { closeLintPanel, lintGutter, lintKeymap, nextDiagnostic, openLintPanel, previousDiagnostic } from "@codemirror/lint";
import {
  findNext, gotoLine, highlightSelectionMatches, openSearchPanel, search, searchKeymap, selectNextOccurrence, selectSelectionMatches,
} from "@codemirror/search";
import { EditorState, type Extension } from "@codemirror/state";
import {
  crosshairCursor, drawSelection, EditorView, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers, rectangularSelection,
  tooltips, type Command,
} from "@codemirror/view";
import { indentGuides } from "./indent-guides";
import { editorTheme } from "./theme";

const phrases = {
  "Find": "찾기", "Replace": "바꾸기", "next": "다음", "previous": "이전", "all": "모두 선택", "match case": "대소문자 구분",
  "regexp": "정규식", "by word": "단어 단위", "replace": "바꾸기", "replace all": "모두 바꾸기", "close": "닫기",
  "current match": "현재 일치 항목", "on line": "줄", "replaced match on line $": "$줄의 일치 항목을 바꿨습니다",
  "replaced $ matches": "일치 항목 $개를 바꿨습니다", "Go to line": "이동할 줄", "go": "이동",
  "Diagnostics": "문제", "No diagnostics": "발견된 문제가 없습니다.", "Completions": "자동완성",
  "Folded lines": "접은 줄", "Unfolded lines": "펼친 줄", "to": "~", "folded code": "접힌 코드", "unfold": "펼치기",
  "Fold line": "접기", "Unfold line": "펼치기", "Control character": "제어 문자", "Selection deleted": "선택 영역을 삭제했습니다",
};

const kinds: Record<string, string> = {
  function: "함수", method: "메서드", class: "클래스", interface: "인터페이스", variable: "변수", constant: "상수",
  type: "타입", enum: "열거형", property: "속성", keyword: "키워드", namespace: "모듈", text: "단어",
};
const snippetDetails: Record<string, string> = {
  "definition": "정의 구문", "loop": "반복 구문", "of loop": "of 반복 구문", "/ catch block": "try/catch 구문", "/ except block": "try/except 구문",
  "block": "블록 구문", "/ else block": "if/else 구문", "named": "이름 가져오기", "default": "기본 가져오기", "function": "함수 정의 구문",
  "statement": "가져오기 구문", "import": "가져오기 구문",
};

function completionKind(completion: Completion) {
  const element = document.createElement("span");
  element.className = "cm-completionKind";
  const { detail, type = "" } = completion;
  element.textContent = detail ? snippetDetails[detail] ?? detail : kinds[type] ?? "";
  return element;
}

const replaceInFile: Command = (view) => {
  openSearchPanel(view);
  const field = view.dom.querySelector<HTMLInputElement>(".cm-search [name=replace]");
  field?.focus();
  field?.select();
  return true;
};

export const toggleProblems: Command = (view) => closeLintPanel(view) || openLintPanel(view);

export type EditorCommand = { label: string; run: Command; key?: string; mac?: string };

export const editorCommands: EditorCommand[] = [
  { label: "자동완성 열기", key: "Ctrl-Space", run: startCompletion },
  { label: "찾기", key: "Mod-f", run: openSearchPanel },
  { label: "바꾸기", key: "Mod-h", mac: "Mod-Alt-f", run: replaceInFile },
  { label: "다음 일치 항목", key: "F3", run: findNext },
  { label: "줄로 이동", key: "Ctrl-g", run: gotoLine },
  { label: "다음 문제로 이동", key: "F8", run: nextDiagnostic },
  { label: "이전 문제로 이동", key: "Shift-F8", run: previousDiagnostic },
  { label: "문제 목록 열기 또는 닫기", key: "Mod-Shift-m", run: toggleProblems },
  { label: "주석 전환", key: "Mod-/", run: toggleComment },
  { label: "들여쓰기 정리", key: "Mod-Alt-\\", run: indentSelection },
  { label: "같은 단어를 다음 선택에 추가", key: "Mod-d", run: selectNextOccurrence },
  { label: "같은 단어 모두 선택", key: "Mod-Shift-l", run: selectSelectionMatches },
  { label: "위에 커서 추가", key: "Mod-Alt-ArrowUp", run: addCursorAbove },
  { label: "아래에 커서 추가", key: "Mod-Alt-ArrowDown", run: addCursorBelow },
  { label: "줄 위로 옮기기", key: "Alt-ArrowUp", run: moveLineUp },
  { label: "줄 아래로 옮기기", key: "Alt-ArrowDown", run: moveLineDown },
  { label: "줄 복제", key: "Shift-Alt-ArrowDown", run: copyLineDown },
  { label: "줄 삭제", key: "Mod-Shift-k", run: deleteLine },
  { label: "현재 블록 접기", key: "Ctrl-Shift-[", mac: "Mod-Alt-[", run: foldCode },
  { label: "현재 블록 펼치기", key: "Ctrl-Shift-]", mac: "Mod-Alt-]", run: unfoldCode },
  { label: "모두 접기", key: "Ctrl-Alt-[", run: foldAll },
  { label: "모두 펼치기", key: "Ctrl-Alt-]", run: unfoldAll },
  { label: "실행 취소", key: "Mod-z", run: undo },
  { label: "다시 실행", key: "Mod-y", mac: "Mod-Shift-z", run: redo },
];

export function shortcutLabel({ key, mac }: Pick<EditorCommand, "key" | "mac">) {
  const apple = /Mac|iPhone|iPad/.test(navigator.platform);
  const names: Record<string, string> = {
    Mod: apple ? "⌘" : "Ctrl", Alt: apple ? "⌥" : "Alt", ArrowUp: "↑", ArrowDown: "↓",
  };
  return ((apple && mac) || key)?.split("-").map((part) => names[part] ?? (part.length === 1 ? part.toUpperCase() : part)).join("+");
}

function indentation(source: string, filename: string) {
  const indent = /^(\t| {2,8})(?=[^\s*])/m.exec(source)?.[1];
  if (indent) return indent;
  return /\.pyw?$/i.test(filename) ? "    " : "  ";
}

// The editor in the conflict dialog is clipped by its frame, so suggestions must fit inside it.
function tooltipSpace(view: EditorView) {
  const { clientWidth, clientHeight } = view.dom.ownerDocument.documentElement;
  const page = { top: 0, left: 0, right: clientWidth, bottom: clientHeight };
  return view.dom.closest("[role=dialog]") ? view.dom.getBoundingClientRect() : page;
}

export const editorSetup = (source: string, filename: string): Extension => [
  editorTheme,
  EditorState.phrases.of(phrases),
  EditorState.allowMultipleSelections.of(true),
  indentUnit.of(indentation(source, filename)), indentGuides,
  lintGutter(), lineNumbers(), foldGutter(), codeFolding(), highlightActiveLineGutter(),
  history(), drawSelection(), indentOnInput(), bracketMatching(), closeBrackets(),
  rectangularSelection(), crosshairCursor(), highlightActiveLine(), highlightSelectionMatches(),
  search({ top: true }), tooltips({ tooltipSpace }),
  autocompletion({ icons: false, addToOptions: [{ render: completionKind, position: 80 }] }),
  keymap.of([
    { key: "Tab", run: acceptCompletion },
    ...editorCommands.filter(({ run }) => [replaceInFile, gotoLine, previousDiagnostic, toggleProblems].includes(run)),
    ...closeBracketsKeymap, ...completionKeymap, ...searchKeymap, ...lintKeymap, ...foldKeymap, ...historyKeymap,
    ...defaultKeymap, indentWithTab,
  ]),
];
