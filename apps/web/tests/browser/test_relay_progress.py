"""Chat relay in Chromium with mocked HTTP/history/socket and existing websockets.

Run against a disposable local web dev server. No API, provider, DB or Docker.
The browser's HTTP requests are intercepted; its chat WebSocket is a local fake.
"""
import asyncio
import base64
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlsplit
from urllib.request import urlopen

import websockets

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3294")
PILL = "document.querySelector('[data-slot=delegation-island] > div > button')"
RADIO = "document.querySelector('[data-slot=delegation-island] [role=radio]')"


def task(status, phase, sequence, revision=2):
    return {"id": "native:routed:review", "title": "코드 조사", "agent": "codex", "status": status,
            "read_only": True, "revision": revision,
            "progress": {"phase": phase, "sequence": sequence, "attempt": 1}}


SOCKET = """(() => {
  const Real = window.WebSocket;
  window.__relayErrors = [];
  window.addEventListener('error', e => window.__relayErrors.push(e.message));
  window.WebSocket = class extends EventTarget {
    static OPEN = 1; static CONNECTING = 0; static CLOSED = 3; static CLOSING = 2;
    constructor(url) {
      super();
      if (!String(url).includes('/ws/chat?')) return new Real(url);
      this.url = url; this.readyState = 1; window.__relaySocket = this;
      setTimeout(() => this.onopen?.({}), 0);
    }
    send() {}
    close() { this.readyState = 3; }
  };
  window.__relayEmit = task => window.__relaySocket.onmessage({data: JSON.stringify({
    type: 'subagent', text: '', session_id: null, is_error: false, task
  })});
})()"""


class Browser:
    def __init__(self, socket):
        self.socket = socket
        self.sequence = 0
        self.pending = {}
        self.history = [task("waiting", "awaiting_input", 5)]
        self.durable = []

    async def call(self, method, **params):
        self.sequence += 1
        ident = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        await self.socket.send(json.dumps({"id": ident, "method": method, "params": params}))
        result = await asyncio.wait_for(future, 40)
        if "error" in result:
            raise RuntimeError(result["error"])
        return result.get("result", {})

    async def read(self):
        async for message in self.socket:
            event = json.loads(message)
            if "id" in event:
                future = self.pending.pop(event["id"], None)
                if future and not future.done():
                    future.set_result(event)
            elif event.get("method") == "Fetch.requestPaused":
                asyncio.create_task(self.respond(event["params"]))

    async def respond(self, request):
        url = request["request"]["url"]
        path = urlsplit(url).path
        if url.startswith(BASE) and (path.startswith("/_next/") or request["resourceType"] == "Document"):
            await self.call("Fetch.continueRequest", requestId=request["requestId"])
            return
        if path.endswith("/workspaces"):
            body = {"workspaces": [{"id": "relay", "name": "relay", "path": "/tmp/relay",
                "last_used_at": "2026-12-30T00:00:00Z", "turn_count": 1, "total_tokens": 0,
                "container_enabled": False, "parent_id": None, "conversation_of": None, "archived": False}]}
        elif path.endswith("/turns"):
            body = {"context": {"limit": 1000, "recent_tokens": 0, "summary_tokens": 0, "compacted": False},
                "turns": [{"id": 1, "prompt": "조사해줘", "response": "진행 중", "agent": "codex",
                           "created_at": "2026-12-30T00:00:00Z", "meta": {"subagents": self.history}}]}
        elif path.endswith("/tasks"):
            body = {"tasks": [{**item, "client_id": "origin", "thread_id": "relay"} for item in self.durable]}
        elif path.endswith("/models"):
            body = {"agents": ["codex"], "tiers": ["Medium"], "lead": [{"tier": "Medium", "agent": "codex"}]}
        elif path.endswith("/files"):
            body = {"entries": [], "git": False, "summary": {"staged": 0, "modified": 0, "untracked": 0, "conflicts": 0}}
        else:
            body = {"tasks": [], "requests": [], "agents": {}}
        await self.call("Fetch.fulfillRequest", requestId=request["requestId"], responseCode=200,
            responseHeaders=[{"name": "content-type", "value": "application/json"},
                             {"name": "access-control-allow-origin", "value": "*"}],
            body=base64.b64encode(json.dumps(body).encode()).decode())

    async def js(self, expression):
        result = await self.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result.get("result", {}).get("value")

    async def wait(self, expression, expected=True):
        for _ in range(450):
            result = await self.js(expression)
            if result == expected:
                return
            await asyncio.sleep(0.1)
        raise AssertionError((expression, expected, result))

    async def send(self, item):
        await self.js(f"window.__relayEmit({json.dumps(item)})")

    async def label(self, text):
        await self.wait(f"{RADIO}?.innerText.includes({json.dumps(text)})")


async def check(profile):
    port_file = Path(profile, "DevToolsActivePort")
    async with asyncio.timeout(10):
        while not port_file.exists():
            await asyncio.sleep(0.05)
    port = port_file.read_text().splitlines()[0]
    with urlopen(f"http://127.0.0.1:{port}/json", timeout=5) as response:
        pages = json.load(response)
    url = next(page["webSocketDebuggerUrl"] for page in pages if page["type"] == "page")
    async with websockets.connect(url, max_size=2**25) as socket:
        browser = Browser(socket)
        reader = asyncio.create_task(browser.read())
        try:
            await browser.call("Page.enable")
            await browser.call("Runtime.enable")
            await browser.call("Fetch.enable", patterns=[{"urlPattern": "*"}])
            await browser.call("Page.addScriptToEvaluateOnNewDocument", source=SOCKET)
            await browser.call("Emulation.setDeviceMetricsOverride", width=390, height=760, deviceScaleFactor=1, mobile=True)
            await browser.call("Page.navigate", url=f"{BASE}/relay")
            await browser.wait(f"{PILL}?.getAttribute('aria-label')", "입력 대기 중인 위임 작업 1개")
            await browser.wait("Boolean(window.__relaySocket?.onmessage)")
            await browser.js(f"{PILL}.click()")
            await browser.label("입력 대기")
            print("PASS history restores branchless input wait")

            await browser.send(task("done", "done", 100, revision=1))
            await browser.label("입력 대기")
            await browser.send(task("running", "verifying", 6))
            await browser.label("검증 중")
            await browser.send(task("running", "running", 5))
            await browser.label("검증 중")
            print("PASS stale revision and sequence rejected")

            retry = task("running", "running", 7)
            retry["progress"]["attempt"] = 2
            await browser.send(retry)
            await browser.label("검증 재시도 1")
            await browser.send(task("cancelled", "cancelled", 8))
            await browser.label("취소됨")
            print("PASS retry and cancellation")

            browser.durable = [task("waiting", "awaiting_input", 9)]
            browser.history = [task("running", "running", 3)]
            await browser.call("Page.reload")
            await browser.wait(f"{PILL}?.getAttribute('aria-label')", "입력 대기 중인 위임 작업 1개")
            await browser.wait("Boolean(window.__relaySocket?.onmessage)")
            await browser.js(f"{PILL}.click()")
            await browser.send(task("running", "verifying", 6))
            await browser.label("입력 대기")
            print("PASS reload and durable state outrank old replay")

            await browser.send(task("integrated", "integrated", 10))
            await browser.label("조사 완료")
            print("PASS read-only integration has no merge wait")
            await browser.js(f"{RADIO}.focus()")
            await browser.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
            await browser.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
            await browser.wait(f"{PILL}?.getAttribute('aria-expanded')", "false")
            assert await browser.js(f"document.activeElement === {PILL}")
            assert await browser.js("document.documentElement.scrollWidth <= innerWidth")
            assert await browser.js("window.__relayErrors") == []
            print("PASS keyboard Escape/focus, 390px width, no page errors")

            await browser.call("Page.navigate", url=f"{BASE}/ui-harness/delegation")
            await browser.wait("Boolean(document.getElementById('scene-outcomes'))")
            for scene, mark, caption in (
                ("review", "review", "통합 대기 1"), ("only-error", "failed", "실패 1"),
                ("only-blocked", "failed", "실패 1"), ("only-checked", "failed", "실패 1"),
                ("only-conflict", "failed", "실패 1"), ("only-cancelled", "cancelled", "취소 1"),
            ):
                # SSR buttons appear before hydration attaches click handlers.
                for _ in range(30):
                    await browser.js(f"document.getElementById({json.dumps('scene-' + scene)}).click()")
                    if await browser.js(f"{PILL}?.querySelector('.status-mark')?.getAttribute('data-status')") == mark:
                        break
                    await asyncio.sleep(0.2)
                await browser.wait(f"{PILL}?.querySelector('.status-mark__label')?.textContent.trim()", caption)
            print("PASS legacy review, error, blocked, failed checks, merge conflict and cancel")

            await browser.js("document.getElementById('scene-n12').click()")
            await browser.wait(f"{PILL}?.getAttribute('aria-label')", "실행 중인 위임 작업 12개")
            for width, height in ((1100, 800), (320, 568), (430, 700)):
                await browser.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                                   deviceScaleFactor=1, mobile=width < 600)
                if not await browser.js(f"{PILL}?.getAttribute('aria-expanded') === 'true'"):
                    await browser.js(f"{PILL}.click()")
                await asyncio.sleep(0.5)
                fits = await browser.js("""(() => {
                    const island = document.querySelector('[data-slot=delegation-island] > div').getBoundingClientRect();
                    const detail = document.querySelector('[data-slot=delegation-island] [aria-live]').getBoundingClientRect();
                    const composer = document.getElementById('composer').getBoundingClientRect();
                    return island.left >= 0 && island.right <= innerWidth && island.bottom <= composer.top
                        && detail.bottom <= island.bottom + 1 && document.documentElement.scrollWidth <= innerWidth;
                })()""")
                assert fits, (width, height)
            assert await browser.js("window.__relayErrors") == []
            print("PASS 12-task layout at desktop, 320px and 430px without covering composer")
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader


def run():
    with tempfile.TemporaryDirectory(prefix="ana-relay-chromium-") as profile:
        process = subprocess.Popen([
            os.environ.get("CHROMIUM", "/usr/bin/chromium"), "--headless", "--no-sandbox", "--disable-dev-shm-usage",
            "--disable-background-networking", "--no-first-run", "--no-default-browser-check",
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            asyncio.run(check(profile))
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    run()
