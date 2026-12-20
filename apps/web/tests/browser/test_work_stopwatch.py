"""Exercise the chat stopwatch with mocked HTTP history and WebSocket frames."""
import json
import os
import re
import time

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
SESSION = "stopwatch-fixture"


def test_work_stopwatch():
    with sync_playwright() as p:
        chromium = os.environ.get("ANA_TEST_CHROMIUM")
        browser = p.chromium.launch(executable_path=chromium)
        page = browser.new_page()
        sockets = []
        turns = []
        details = {}
        detail_requests = []
        server_now = time.time() - 3600  # Server and browser clocks need not agree.

        def http(route):
            path = route.request.url.split("?")[0]
            if path.endswith(f"/threads/{SESSION}/turns"):
                route.fulfill(json={"turns": turns})
            elif f"/threads/{SESSION}/turns/" in path:
                turn_id = int(path.rsplit("/", 1)[1])
                detail_requests.append(turn_id)
                route.fulfill(json={"turn": details[turn_id]} if turn_id in details else {},
                              status=200 if turn_id in details else 404)
            else:
                route.fulfill(json={"workspaces": [], "threads": [], "requests": [], "tasks": [], "agents": []})

        def send(frame):
            sockets[-1].send(json.dumps(frame))

        prompt = {"type": "prompt", "text": "Inspect the project", "agent": "opencode",
                   "client_id": "test-turn", "started_at": server_now - 20}
        reasoning_prompt = {**prompt, "text": "Think without tools", "client_id": "reasoning-turn"}

        def tool(name, started, ended=None):
            return {"type": "tool", "tool": {
                "tool_use_id": name, "tool_name": name, "input": {}, "verdict": "allow",
                "started_at_ms": started, "ended_at_ms": ended,
            }}

        bash = tool("Bash", 1, 1501)
        read_started = tool("read_file", 6000)
        read_finished = tool("read_file", 6000, 6200)
        opening = {"type": "reasoning", "text": "Thinking before the first call"}
        gap = {"type": "reasoning", "text": "Thinking between calls"}
        trailing = {"type": "reasoning", "text": "Thinking after the last call"}
        answer = {"type": "text", "text": "Final answer"}

        def socket(route):
            sockets.append(route)
            server_time = server_now + len(sockets) - 1
            send({"type": "thread_id", "text": SESSION, "server_now": server_time, "running": not turns})
            if len(sockets) == 2:
                send({"type": "replay", "frames": [prompt, opening, bash, gap, read_started, trailing, read_finished, answer]})
            elif len(sockets) == 1:
                send(reasoning_prompt)
                send({"type": "reasoning", "text": " \n\t "})

        page.route(re.compile(r"/(?:threads|workspaces|settings|routing|usage|agents)(/|\?|$)"),
                   lambda route: route.continue_() if route.request.is_navigation_request() else http(route))
        page.route_web_socket(re.compile(r"[?&]workspace=stopwatch-fixture"), socket)
        page.goto(f"{BASE}/{SESSION}")
        cards = page.locator("[data-tool-active]")
        elapsed = ".lattice-loader__timer"
        expect(page.get_by_text("Think without tools", exact=True)).to_be_visible()
        expect(cards).to_have_count(0)
        send({"type": "reasoning", "text": "Reasoning only"})
        reasoning = cards.first
        announcement = reasoning.get_by_role("status").locator(".lattice-loader__sr")
        expect(announcement).to_contain_text("작업 1회 · 실행 중")
        expect(reasoning.get_by_role("button", name=re.compile("작업"))).to_have_count(0)
        expect(reasoning.locator(elapsed)).to_have_text(re.compile(r"2\d\.\ds"))
        expect(reasoning.locator(".thought-line__timer")).to_have_count(0)
        send({"type": "result", "agent": "opencode", "duration_ms": 22500})
        expect(announcement).to_have_text(re.compile(r"^작업 1회 [\d.]+ seconds"))
        expect(reasoning.get_by_role("button", name=re.compile("작업"))).to_have_count(0)
        expect(reasoning.locator(elapsed)).to_have_text("22.5s")

        send(prompt)
        send(opening)
        first = cards.last
        expect(first.get_by_role("status").locator(".lattice-loader__sr")).to_contain_text("작업 1회 · 실행 중")
        send(bash)
        expect(first.get_by_role("button", name="작업 2회 · 실행 중", exact=True)).to_be_visible()
        expect(first.locator(elapsed)).to_have_text(re.compile(r"2\d\.\ds"))
        send(gap)
        expect(first.get_by_role("button", name="작업 3회 · 실행 중", exact=True)).to_be_visible()
        expect(first.get_by_text(gap["text"], exact=True)).to_be_visible()
        expect(page.locator(f"[data-tool-active=true] {elapsed}")).to_have_count(1)
        send(read_started)
        work = cards.last
        work.get_by_role("button", name="작업 4회 · 실행 중", exact=True).click()
        expect(work.locator(".call-chip").last).to_have_attribute("data-status", "running")
        expect(work.locator(".call-chip__timer:visible, .thought-line__timer:visible")).to_have_count(0)
        expect(page.get_by_text("opencode · 생각하고 있습니다", exact=True)).to_have_count(0)
        send(trailing)
        send(read_finished)
        expect(work.locator(".call-chip").last).to_have_attribute("data-status", "done")
        expect(work.locator(".call-chip, .thought-line__step-text")).to_have_text([
            re.compile(opening["text"]), re.compile("Bash"), re.compile(gap["text"]),
            re.compile("read_file"), re.compile(trailing["text"]),
        ])
        send(answer)
        expect(page.locator("[data-answer-message]").last.locator("[data-tool-active], [data-answer-text]")).to_have_count(2)
        expect(page.locator("[data-answer-message]").last.locator("[data-tool-active], [data-answer-text]").last).to_have_text("Final answer")
        expect(work).to_have_attribute("data-tool-active", "true")
        expect(work.locator(elapsed)).to_have_text(re.compile(r"2\d\.\ds"))

        page.reload()
        expect(page.get_by_text("Final answer", exact=True)).to_be_visible()
        expect(cards).to_have_count(1)
        expect(work.get_by_role("button", name="작업 5회 · 실행 중", exact=True)).to_be_visible()
        expect(page.locator(elapsed)).to_have_count(1)
        expect(work.locator(elapsed)).to_have_text(re.compile(r"2\d\.\ds"))
        send({"type": "error", "text": "Fixture failed", "duration_ms": 24500})
        expect(page.get_by_text("⚠️ Fixture failed", exact=True)).to_be_visible()
        expect(work).to_have_attribute("data-tool-active", "false")
        expect(work.get_by_role("button", name="작업 5회", exact=True)).to_be_visible()
        expect(work.locator(elapsed)).to_have_text("24.5s")

        historical = {"id": 1, "prompt": "Saved work", "response": "Final answer",
                      "agent": "opencode", "created_at": "2026-12-17T10:00:00Z", "meta": {
                          "duration_ms": 24500,
                          "blocks": [
                              {"kind": "reasoning", "text": opening["text"]},
                              {"kind": "tool_run", "run": {"index": 0, "count": 1, "denied": 0, "pending": 0, "last_label": "Bash"}},
                              {"kind": "reasoning", "text": gap["text"]},
                              {"kind": "tool_run", "run": {"index": 1, "count": 1, "denied": 0, "pending": 0, "last_label": "read_file"}},
                              {"kind": "reasoning", "text": trailing["text"]},
                              {"kind": "text", "text": "Final answer"},
                          ],
                       }}
        saved = historical["meta"]["blocks"]
        details[1] = {**historical, "meta": {**historical["meta"], "blocks": [
            saved[0], {"kind": "tool", "tool": bash["tool"]}, saved[2],
            {"kind": "tool", "tool": read_finished["tool"]}, *saved[4:],
        ]}}
        turns[:] = [historical, {**historical, "id": 2, "prompt": "Legacy work",
                                  "meta": {"blocks": [{"kind": "reasoning", "text": " \n\t "},
                                                       saved[1], {"kind": "text", "text": "  "}, saved[3], saved[-1]]}}]
        page.reload()
        expect(cards).to_have_count(2)
        summary = cards.first.get_by_role("button", name="작업 5회", exact=True)
        expect(summary).to_have_attribute("aria-expanded", "false")
        expect(cards.first.locator(elapsed)).to_have_text("24.5s")
        expect(cards.last.locator(elapsed)).to_have_count(0)
        expect(cards.last.get_by_role("button", name="작업 2회", exact=True)).to_be_visible()
        expect(cards.last.locator(".thought-line")).to_have_count(0)
        expect(cards.first.get_by_role("button", name="생각 과정", exact=True)).to_have_count(3)
        assert not detail_requests
        summary.click()
        expect(cards.first.locator(".call-chip, .thought-line__step-text")).to_have_text([
            re.compile(opening["text"]), re.compile("Bash"), re.compile(gap["text"]),
            re.compile("read_file"), re.compile(trailing["text"]),
        ])
        expect(summary).to_have_attribute("aria-expanded", "true")
        expect(cards.first.locator(elapsed)).to_have_text("24.5s")
        summary.click()
        expect(summary).to_have_attribute("aria-expanded", "false")
        expect(cards.first.locator(".call-chip")).to_have_count(0)
        summary.click()
        expect(cards.first.locator(".call-chip")).to_have_count(2)
        assert detail_requests == [1]


def test_delegated_work_stopwatch():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page(reduced_motion="reduce")
        sockets = []
        turns = []
        now = time.time()
        task = {"id": "worker", "title": "Check files", "agent": "cursor", "status": "running",
                "started_at": now - 8}
        tool = {"tool_use_id": "read-1", "tool_name": "Read", "verdict": "allow", "agent_id": task["id"]}
        thought = {"kind": "reasoning", "text": "Check the tool result"}
        frames = [
            {"type": "prompt", "agent": "cursor", "text": "Check files", "started_at": now - 10},
            {"type": "subagent", "task": task},
            {"type": "tool", "tool": tool},
            {"type": "reasoning", "task_id": task["id"], "text": thought["text"]},
        ]

        def send(frame):
            sockets[-1].send(json.dumps(frame))

        def socket(route):
            sockets.append(route)
            send({"type": "thread_id", "text": SESSION, "server_now": now, "running": not turns})
            if not turns:
                send({"type": "replay", "frames": frames if len(sockets) > 1 else frames[:-1]})

        def http(route):
            path = route.request.url.split("?")[0]
            if path.endswith(f"/threads/{SESSION}/turns"):
                route.fulfill(json={"turns": turns})
            else:
                route.fulfill(json={"workspaces": [], "threads": [], "requests": [], "tasks": [], "agents": []})

        page.route(f"{os.environ.get('ANA_E2E_API', 'http://127.0.0.1:8100')}/**", http)
        page.route_web_socket(re.compile(r"[?&]workspace=stopwatch-fixture"), socket)
        page.goto(f"{BASE}/agents/{SESSION}/live/worker")
        expect(page.get_by_role("button", name="작업 1회 · 실행 중", exact=True)).to_be_visible()
        send(frames[-1])
        live = page.get_by_role("button", name="작업 2회 · 실행 중", exact=True)
        expect(live).to_be_visible()
        expect(page.locator(".lattice-loader__timer")).to_have_count(1)
        # Distinguish the replay from the running card restored from local cache.
        frames.append({**frames[-1], "text": "Confirmed on reconnect"})
        page.reload()
        expect(live).to_be_visible()
        expect(page.locator(".thought-line__step-text")).to_contain_text("Confirmed on reconnect")

        finished = {**task, "status": "done", "duration_ms": 9500,
                    "blocks": [{"kind": "tool", "tool": tool},
                               {**thought, "text": thought["text"] + "\n\nConfirmed on reconnect"}]}
        send({"type": "subagent", "task": finished})
        expect(page.get_by_role("button", name="작업 2회", exact=True)).to_be_visible()
        expect(page.locator(".lattice-loader__timer")).to_have_text("9.5s")
        turns.append({"id": 1, "prompt": "Check files", "response": "Done", "agent": "cursor",
                      "created_at": "2026-12-17T10:00:00Z", "meta": {"subagents": [finished]}})
        send({"type": "result", "text": "Done"})
        page.reload()
        expect(page.get_by_role("button", name="작업 2회", exact=True)).to_be_visible()
        page.get_by_role("button", name="생각 과정", exact=True).click()
        expect(page.locator(".thought-line__step-text")).to_contain_text(thought["text"])


if __name__ == "__main__":
    test_work_stopwatch()
    test_delegated_work_stopwatch()
    print("PASS reasoning-only, mixed tools, gaps, replay, failure, and lazy history expansion")
