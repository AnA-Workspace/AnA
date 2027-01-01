"use client";

import { useEffect, useRef, useState } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { ChevronDownIcon } from "lucide-react";
import { WorkspaceAction } from "@/components/workbench-controls";
import { wsBase } from "@/lib/api";
import { Button } from "@/components/ui/button";

export function WorkspaceTerminal({ workspaceId, name, focusRequest, onClose }: {
  workspaceId: string; name: string;
  /** Changes each time the user opens the panel, never on a workspace switch. */
  focusRequest: number;
  onClose: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const socketRef = useRef<WebSocket>(null);
  const terminalRef = useRef<Terminal>(null);
  const [connection, setConnection] = useState<"connecting" | "open" | "closed">("connecting");
  const [restart, setRestart] = useState(0);

  useEffect(() => {
    if (!host.current) return;
    const node = host.current;
    const terminal = new Terminal({ cursorBlink: true, scrollback: 3000, fontSize: 13,
      theme: { background: "#171a21", foreground: "#e0e5f0" } });
    terminalRef.current = terminal;
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.open(node);
    const url = new URL(wsBase());
    url.pathname = url.pathname.replace(/\/ws\/chat$/, "/ws/workspace-terminal");
    url.searchParams.set("workspace", workspaceId);
    const socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    socketRef.current = socket;
    const send = (value: object) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(value));
    };
    const input = terminal.onData((text) => send({ type: "input", text }));
    const size = terminal.onResize(({ rows, cols }) => send({ type: "resize", rows, cols }));
    const fitNow = () => { if (node.clientWidth > 0 && node.clientHeight > 0) fit.fit(); };
    const observer = new ResizeObserver(fitNow);
    observer.observe(node);
    socket.onopen = () => {
      fitNow();
      send({ type: "resize", rows: terminal.rows, cols: terminal.cols });
    };
    socket.onmessage = ({ data }) => {
      setConnection("open");
      if (data instanceof ArrayBuffer) terminal.write(new Uint8Array(data));
    };
    socket.onclose = ({ reason }) => {
      setConnection("closed");
      if (reason) terminal.writeln(`\r\n${reason}`);
    };
    return () => {
      observer.disconnect();
      input.dispose();
      size.dispose();
      terminal.dispose();
      socket.onclose = null;
      socket.onmessage = null;
      socket.close();
    };
  }, [workspaceId, restart]);

  useEffect(() => {
    // Focusing on a touch screen would raise the keyboard over the panel.
    if (host.current?.getClientRects().length && !window.matchMedia("(pointer: coarse)").matches) terminalRef.current?.focus();
  }, [focusRequest, restart]);

  return <>
    <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1">
      <h2 className="shrink-0 text-xs font-medium">터미널</h2>
      <span className="hidden min-w-0 truncate font-mono text-xs text-muted-foreground sm:inline" title={name}>{name}</span>
      <span role="status" className="min-w-0 truncate text-xs text-muted-foreground">
        {connection === "open" ? "연결됨" : connection === "closed" ? "연결 종료" : "연결 중…"}
      </span>
      <div className="ml-auto flex shrink-0 items-center gap-1">
        <Button size="sm" variant="ghost" className="workbench-touch" disabled={connection !== "open"}
          onClick={() => socketRef.current?.send(JSON.stringify({ type: "stop" }))}>셸 종료</Button>
        <Button size="sm" variant="ghost" className="workbench-touch"
          onClick={() => { setConnection("connecting"); setRestart((n) => n + 1); }}>다시 연결</Button>
        <WorkspaceAction caption="터미널 접기" shortcut="Ctrl `" variant="ghost" size="icon-sm" onClick={onClose}>
          <ChevronDownIcon />
        </WorkspaceAction>
      </div>
    </div>
    <div ref={host} role="group" aria-label="워크스페이스 터미널" className="min-h-0 flex-1 overflow-hidden bg-[#171a21] p-2" />
  </>;
}
