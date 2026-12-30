const net = require("node:net");
const path = require("node:path");
const readline = require("node:readline");
const vscode = require("vscode");

const COMMAND = "ana.captureEditorContext";
const SEVERITY = ["error", "warning", "information", "hint"];
const MAX_MESSAGE = 65536;

function position(point) {
  return { line: point.line + 1, column: point.character + 1 };
}

async function capture(code, socketPath, root) {
  const socket = net.createConnection(socketPath);
  const lines = readline.createInterface({ input: socket });
  socket.on("error", () => lines.close());
  const deadline = setTimeout(() => {
    lines.close();
    socket.destroy();
  }, 8000);
  const replies = lines[Symbol.asyncIterator]();

  const exchange = async (data, expected) => {
    const message = JSON.stringify(data) + "\n";
    if (Buffer.byteLength(message) > MAX_MESSAGE) throw new Error();
    socket.write(message);
    const reply = await replies.next();
    if (reply.value !== expected) throw new Error();
  };

  try {
    await exchange(code, "authorized");
    const editor = vscode.window.activeTextEditor;
    const document = editor?.document;
    const folder = document && vscode.workspace.getWorkspaceFolder(document.uri);
    if (document?.uri.scheme !== "file" || folder?.uri.scheme !== "file" || folder.uri.fsPath !== root) {
      throw new Error();
    }
    const relative = path.relative(root, document.uri.fsPath);
    const selection = editor.selection;
    const version = document.version;
    await exchange({ path: relative }, "ready");
    if (editor !== vscode.window.activeTextEditor || version !== document.version
        || !selection.isEqual(editor.selection)) {
      throw new Error();
    }
    if (document.offsetAt(selection.end) - document.offsetAt(selection.start) > 8192) {
      throw new Error();
    }
    const text = selection.isEmpty ? "" : document.getText(selection);
    if (Buffer.byteLength(text) > 8192) throw new Error();
    const diagnostics = vscode.languages.getDiagnostics(document.uri);
    if (diagnostics.length > 20) throw new Error();
    await exchange({
      selection: selection.isEmpty ? null : {
        start: position(selection.start),
        end: position(selection.end),
        text,
      },
      diagnostics: diagnostics.map((item) => {
        if (Buffer.byteLength(item.message) > 512) throw new Error();
        return {
          position: position(item.range.start),
          severity: SEVERITY[item.severity],
          message: item.message,
        };
      }),
    }, "ok");
  } finally {
    clearTimeout(deadline);
    lines.close();
    socket.destroy();
  }
}

exports.activate = (context) => {
  context.subscriptions.push(vscode.commands.registerCommand(COMMAND, async () => {
    const socketPath = process.env.ANA_EDITOR_CONTEXT_SOCKET;
    const root = process.env.ANA_EDITOR_CONTEXT_ROOT;
    if (!socketPath || !root) {
      void vscode.window.showErrorMessage("ANA에서 열린 VS Code에서 편집기 연결을 사용하세요.");
      return;
    }
    const code = await vscode.window.showInputBox({
      title: "ANA 채팅에 편집기 컨텍스트 제공",
      prompt: "채팅에서 발급한 코드를 입력하면 현재 파일 경로, 선택 영역과 진단을 채팅 미리보기로 보냅니다.",
      password: true,
      ignoreFocusOut: true,
      validateInput: (value) => /^[A-Za-z0-9_-]{32}$/.test(value.trim()) ? undefined : "채팅에 표시된 연결 코드를 입력하세요.",
    });
    if (!code) return;
    try {
      await capture(code.trim(), socketPath, root);
      void vscode.window.showInformationMessage("ANA 채팅에서 미리보기를 가져오세요.");
    } catch {
      void vscode.window.showErrorMessage("편집기 컨텍스트를 가져올 수 없습니다. 현재 파일, 선택 크기 및 연결 코드의 유효 기간을 확인하세요.");
    }
  }));
};
