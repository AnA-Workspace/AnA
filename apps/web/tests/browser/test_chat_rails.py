"""Left prompt index and right task checklist rails, with mocked HTTP/WS APIs.

Run against a Next dev server on port 3272 (no live server, DB or Docker):
  ANA_E2E_WEB=http://127.0.0.1:3272 \
  ANA_TEST_CHROMIUM=/usr/bin/chromium \
  python3 apps/web/tests/browser/test_chat_rails.py
"""
import json
import os
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3272")
CONTEXT = {"limit": 1000, "recent_tokens": 0, "summary_tokens": 0, "compacted": False}
MULTILINE = "첫 번째 줄\n두 번째 줄\n세 번째 줄"
OLD_PROMPT = "같은 요청"
DUP_PROMPT = OLD_PROMPT

# Turn 0..27 form a long history; the last few turns carry the index and
# checklist fixtures. `internal_turn` is worker-result aggregation, never a
# user prompt in the index.
HISTORY = [
    {"id": i + 1, "prompt": f"오래된 요청 {i + 1}", "response": f"답변 {i + 1}", "agent": "codex",
     "cost_usd": None, "created_at": "2026-12-17T10:00:00Z",
     "meta": {"client_id": f"c-old-{i}", "blocks": [{"kind": "text", "text": f"답변 {i + 1}"}]}}
    for i in range(28)
] + [
    {"id": 29, "prompt": OLD_PROMPT, "response": "첫 답변", "agent": "codex", "cost_usd": None,
     "created_at": "2026-12-17T10:00:00Z", "meta": {"client_id": "c-old-a",
     "blocks": [{"kind": "text", "text": "첫 답변"}]}},
    {"id": 30, "prompt": "하위 작업 결과 취합", "response": "취합 답변", "agent": "codex", "cost_usd": None,
     "created_at": "2026-12-17T10:00:00Z", "meta": {"client_id": "c-internal", "internal_turn": True,
     "blocks": [{"kind": "text", "text": "취합 답변"}]}},
    {"id": 31, "prompt": DUP_PROMPT, "response": "두 번째 답변", "agent": "codex", "cost_usd": None,
     "created_at": "2026-12-17T10:00:00Z", "meta": {"client_id": "c-old-b",
     "blocks": [{"kind": "text", "text": "두 번째 답변"}]}},
    {"id": 32, "prompt": MULTILINE, "response": "줄바꿈 답변", "agent": "codex", "cost_usd": None,
     "created_at": "2026-12-17T10:00:00Z", "meta": {"client_id": "c-curr",
     "blocks": [{"kind": "text", "text": "줄바꿈 답변"}],
     "subagents": [
         {"id": "t1", "title": "문서 정리", "agent": "codex", "status": "done"},
         {"id": "t2", "title": "테스트 실행", "agent": "codex", "status": "running",
          "progress": {"phase": "verifying", "sequence": 2}},
         {"id": "t3", "title": "대기 중인 검토", "agent": "codex", "status": "queued"},
         {"id": "t4", "title": "중단된 작업", "agent": "codex", "status": "cancelled"},
         {"id": "t5", "title": "실패한 작업", "agent": "codex", "status": "error", "error": "테스트 실패"},
     ]}},
]

DURABLE = [
    {"id": "t6", "client_id": "c-curr", "thread_id": "project", "title": "내구성 확인", "status": "done",
     "agent": "codex", "verification": {"ran": True, "passed": False}},
    {"id": "stale", "client_id": "c-old-a", "thread_id": "project", "title": "지난 턴 작업", "status": "running",
     "agent": "codex"},
    {"id": "t1", "client_id": "c-old-a", "thread_id": "project", "title": "같은 ID의 지난 작업", "status": "error",
     "agent": "codex", "revision": 3},
    {"id": "other-thread", "client_id": "c-curr", "thread_id": "other", "title": "다른 스레드 작업",
     "status": "running", "agent": "codex"},
]

OTHER_HISTORY = [
    {"id": 1, "prompt": "다른 공간 요청", "response": "다른 답변", "agent": "codex", "cost_usd": None,
     "created_at": "2026-12-17T10:00:00Z", "meta": {"client_id": "c-other",
     "blocks": [{"kind": "text", "text": "다른 답변"}],
     "subagents": [{"id": "o1", "title": "다른 공간 작업", "agent": "codex", "status": "running"}]}},
]

FIXTURES = {
    "project": {"turns": HISTORY, "tasks": DURABLE},
    "other": {"turns": OTHER_HISTORY, "tasks": []},
}


def workspace(name):
    return {"id": name, "name": name, "path": f"/tmp/{name}", "last_used_at": "2026-12-17T10:00:00Z",
            "last_turn_at": None, "turn_count": 0, "last_agent": None, "total_tokens": 0,
            "container_enabled": False, "container_image": None, "container_ports": [], "system_prompt": "",
            "archived": False, "icon": "", "parent_id": None, "branch": "", "base_branch": ""}


def emit(socket, frame):
    socket.send(json.dumps({"session_id": None, "is_error": False, **frame}))


def open_app(playwright, viewport, **context_options):
    browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
    ctx = browser.new_context(viewport=viewport, **context_options)
    page = ctx.new_page()
    state = {"errors": [], "sockets": {}, "requests": [], "fixtures": FIXTURES.copy()}
    page.on("pageerror", lambda error: state["errors"].append(str(error)))
    page.on("console", lambda msg: state["errors"].append(msg.text) if msg.type == "error" else None)

    def http(route):
        request = route.request
        path = urlsplit(request.url).path
        if request.is_navigation_request():
            return route.continue_()
        state["requests"].append((request.method, path))
        match = re.search(r"/(?:threads|workspaces)/([^/]+)/", path)
        session = match.group(1) if match else "project"
        fixture = state["fixtures"].get(session, FIXTURES["project"])
        headers = {"access-control-allow-origin": "*"}
        if path.endswith("/workspaces"):
            return route.fulfill(json={"workspaces": [workspace("project"), workspace("other")]}, headers=headers)
        if path.endswith("/turns"):
            turns = fixture["turns"]
            has_more = False
            if state.get("paginate_history"):
                query = parse_qs(urlsplit(request.url).query)
                before = int(query.get("before", [turns[-1]["id"] + 1])[0])
                limit = int(query["limit"][0])
                eligible = [turn for turn in turns if turn["id"] < before]
                has_more = len(eligible) > limit
                turns = eligible[-limit:]
            return route.fulfill(json={"turns": turns, "totals": {"cost_usd": 0, "tokens": 0},
                                       "has_more": has_more, "oldest_id": turns[0]["id"] if turns else None,
                                       "context": CONTEXT}, headers=headers)
        if path.endswith("/tasks"):
            return route.fulfill(json={"tasks": fixture["tasks"]}, headers=headers)
        if path.endswith("/models"):
            return route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                       "lead": [{"tier": "Medium", "agent": "codex"}]}, headers=headers)
        return route.fulfill(json={"tasks": [], "requests": [], "agents": {}}, headers=headers)

    def chat(socket):
        session = parse_qs(urlsplit(socket.url).query)["workspace"][0]
        state["sockets"].setdefault(session, []).append(socket)
        socket.send(json.dumps({"type": "thread_id", "text": session, "session_id": session,
                                "is_error": False, "server_now": time.time()}))

    page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), http)
    page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
    page.route_web_socket(re.compile(r"/ws/workspace-terminal\?workspace="), lambda socket: socket.send(b"ready\r\n"))
    return browser, ctx, page, state


def rail_geometry(page):
    return page.evaluate("""() => {
      const host = document.querySelector('.chat-rails-host').getBoundingClientRect();
      const left = document.querySelector('[data-slot=chat-prompt-rail]')?.getBoundingClientRect();
      const right = document.querySelector('[data-slot=chat-task-rail]')?.getBoundingClientRect();
      const composer = document.querySelector('textarea')?.closest('.conversation-column')?.getBoundingClientRect();
      const content = document.querySelector('[data-slot=message-scroller-content]');
      const boxes = [...content.querySelectorAll('p')].map(p => p.getBoundingClientRect())
        .filter(r => r.width > 0 && r.height > 0);
      return { host: {top: host.top, bottom: host.bottom, left: host.left, right: host.right,
                      centerY: (host.top + host.bottom) / 2},
               left: left && {top: left.top, bottom: left.bottom, left: left.left, right: left.right,
                              width: left.width, centerY: (left.top + left.bottom) / 2},
               right: right && {top: right.top, bottom: right.bottom, left: right.left, right: right.right,
                                width: right.width, centerY: (right.top + right.bottom) / 2},
               composerTop: composer?.top,
               overlapsText: boxes.some(r => (left && r.left < left.right && r.right > left.left &&
                                              r.top < left.bottom && r.bottom > left.top)
                                         || (right && r.left < right.right && r.right > right.left &&
                                              r.top < right.bottom && r.bottom > right.top)),
               overflow: document.documentElement.scrollWidth > innerWidth };
    }""")


def expect_jump(page, index):
    page.wait_for_function("""index => {
      const viewport = document.querySelector('[data-slot=message-scroller-viewport]');
      const content = viewport.querySelector('[data-slot=message-scroller-content]');
      const target = content.querySelector(`[data-message-id="m-${index}"]`);
      const top = target.getBoundingClientRect().top - content.getBoundingClientRect().top;
      const max = viewport.scrollHeight - viewport.clientHeight;
      return Math.abs(viewport.scrollTop - Math.min(top, max)) < 2;
    }""", arg=index)
    assert page.evaluate("window.scrollY") == 0


def test_desktop_prompt_index():
    with sync_playwright() as p:
        browser, ctx, page, state = open_app(p, {"width": 1400, "height": 900})
        state["paginate_history"] = True
        page.goto(f"{BASE}/project", wait_until="networkidle")
        left = page.locator("[data-slot=chat-prompt-rail]")
        expect(left).to_be_visible()
        ticks = left.locator("button[data-prompt-index]")
        expect(ticks).to_have_count(11)
        load_older = page.get_by_role("button", name="이전 대화 더 보기")
        load_older.press("Enter")
        expect(ticks).to_have_count(23)
        load_older.press("Enter")
        # 28 old + 2 duplicate + 1 multiline; aggregation turn is excluded.
        expect(ticks).to_have_count(31)
        expect(left.locator('button[aria-label*="하위 작업 결과 취합"]')).to_have_count(0)
        g = rail_geometry(page)
        assert abs(g["left"]["centerY"] - g["host"]["centerY"]) <= 2, g
        assert g["left"]["width"] <= 32, g
        assert not g["overlapsText"], g
        assert not g["overflow"], g
        assert g["left"]["bottom"] < g["composerTop"], g

        # Hover shows the exact original multiline wording.
        multi = left.locator('button[aria-label*="첫 번째 줄"]')
        assert multi.count() == 1, multi.count()
        multi.hover()
        preview = page.locator("[data-slot=chat-prompt-preview]")
        expect(preview).to_be_visible()
        assert preview.locator(".chat-rails__prompt-text").text_content() == MULTILINE
        style = preview.locator(".chat-rails__prompt-text").evaluate("el => getComputedStyle(el).whiteSpace")
        assert style == "pre-wrap", style

        # Click jumps within the local scroller, not the document.
        assert page.evaluate("window.scrollY") == 0
        multi.click()
        viewport = page.get_by_role("region", name="대화 본문")
        expect_jump(page, 62)
        expect(multi).to_have_attribute("aria-current", "location")

        # Duplicates stay distinct and jump to their own message.
        dup_ticks = left.locator('button[aria-label*="같은 요청"]')
        assert dup_ticks.count() == 2, dup_ticks.count()
        indices = [t.get_attribute("data-prompt-index") for t in dup_ticks.all()]
        assert len(set(indices)) == 2, indices
        for tick, index in zip(dup_ticks.all(), indices):
            tick.click()
            expect_jump(page, index)

        # Keyboard: focus previews exact text, arrows move, Enter jumps.
        page.keyboard.press("Home")
        expect(preview.locator(".chat-rails__prompt-text")).to_have_text("오래된 요청 1")
        page.keyboard.press("ArrowDown")
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "내 요청 2: 오래된 요청 2"
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        expect_jump(page, 62)

        # A hover panel is readable while pointing at it and dismissible with Escape.
        page.keyboard.press("Home")
        expect(preview).to_be_visible()
        page.keyboard.press("Escape")
        expect(preview).to_have_count(0)

        # Active mark tracks manual scrolling in both directions.
        viewport.evaluate("el => el.scrollTop = 0")
        expect(ticks.first).to_have_attribute("aria-current", "location")
        viewport.evaluate("el => el.scrollTop = el.scrollHeight")
        expect(ticks.last).to_have_attribute("aria-current", "location")

        # Streaming adds the new prompt to the index.
        emit(state["sockets"]["project"][-1], {"type": "prompt", "text": MULTILINE,
             "client_id": "c-live", "agent": "codex", "started_at": time.time()})
        expect(ticks).to_have_count(32)
        assert not state["errors"], state["errors"]
        ctx.close()
        browser.close()


def test_desktop_task_checklist_and_live_updates():
    with sync_playwright() as p:
        browser, ctx, page, state = open_app(p, {"width": 1400, "height": 900})
        page.goto(f"{BASE}/project", wait_until="networkidle")
        rail = page.locator("[data-slot=chat-task-rail]")
        expect(rail).to_be_visible()
        g = rail_geometry(page)
        assert abs(g["right"]["centerY"] - g["host"]["centerY"]) <= 2, g
        assert g["right"]["width"] <= 32, g
        assert not g["overlapsText"], g
        assert not g["overflow"], g

        trigger = rail.locator("button")
        trigger.hover()
        panel = page.locator("[data-slot=chat-task-checklist]")
        expect(panel).to_be_visible()
        assert panel.locator("button").count() == 0
        items = panel.locator("li[data-status]")
        expect(items).to_have_count(6)
        statuses = {item.get_attribute("data-status"): item.inner_text() for item in items.all()}
        assert set(statuses) == {"pending", "running", "completed", "failed", "cancelled"}, statuses
        assert "검증 실패" in statuses["failed"], statuses
        for title in ("지난 턴 작업", "같은 ID의 지난 작업", "다른 스레드 작업"):
            expect(panel).not_to_contain_text(title)
        assert "문서 정리" in statuses["completed"]
        assert "테스트 실행" in statuses["running"]
        assert "대기 중인 검토" in statuses["pending"]
        assert "중단된 작업" in statuses["cancelled"]
        # Panel stays inside the chat viewport, clear of the composer.
        box = panel.bounding_box()
        assert box["y"] >= g["host"]["top"] and box["y"] + box["height"] <= min(g["host"]["bottom"], g["composerTop"]), box

        # Live plan replaces the historical checklist for the new turn.
        socket = state["sockets"]["project"][-1]
        emit(socket, {"type": "prompt", "text": "실시간 요청", "client_id": "c-live",
                      "agent": "codex", "started_at": time.time()})
        emit(socket, {"type": "plan", "mode": "delegate", "text": "",
                      "tasks": [{"id": "live-1", "title": "실시간 작업", "agent": "codex", "needs": []}]})
        expect(panel.locator("li")).to_have_count(1)
        expect(panel.locator('li[data-status="pending"]')).to_contain_text("실시간 작업")
        emit(socket, {"type": "subagent", "task": {"id": "live-1", "title": "실시간 작업",
                                                   "agent": "codex", "status": "running", "output": ""}})
        expect(panel.locator('li[data-status="running"]')).to_contain_text("실시간 작업")
        emit(socket, {"type": "subagent", "task": {"id": "live-1", "title": "실시간 작업",
                                                   "agent": "codex", "status": "done"}})
        expect(panel.locator('li[data-status="completed"]')).to_contain_text("실시간 작업")

        emit(socket, {"type": "prompt", "text": "내부 취합", "client_id": "c-aggregation", "internal": True})
        emit(socket, {"type": "subagent", "task": {"id": "internal", "title": "내부 작업",
                                                   "agent": "codex", "status": "running"}})
        expect(rail).to_have_count(0)

        # Reconnect: history is reloaded and replay restores the current plan once.
        socket.close()
        expect(rail).to_be_visible()
        trigger.hover()
        expect(panel.locator("li")).to_have_count(6)
        assert len(state["sockets"]["project"]) == 2
        emit(state["sockets"]["project"][-1], {"type": "replay", "frames": [
            {"type": "prompt", "text": "실시간 요청", "client_id": "c-live", "agent": "codex"},
            {"type": "subagent", "task": {"id": "live-1", "title": "실시간 작업", "agent": "codex", "status": "done"}},
        ]})
        expect(panel.locator("li")).to_have_count(1)
        expect(panel.locator('li[data-status="completed"]')).to_contain_text("실시간 작업")
        page.reload()
        trigger.hover()
        expect(panel.locator("li")).to_have_count(6)

        page.get_by_role("button", name="터미널 열기").click()
        expect(page.get_by_role("group", name="워크스페이스 터미널")).to_be_visible()
        g = rail_geometry(page)
        assert not g["overlapsText"] and not g["overflow"], g
        assert g["left"]["bottom"] < g["composerTop"] and g["right"]["bottom"] < g["composerTop"], g
        page.get_by_role("button", name="터미널 닫기").click()

        page.get_by_role("button", name="브라우저 탭 열기").click()
        expect(page.get_by_role("button", name="현재 탭 오른쪽에 분할")).to_be_visible()
        page.locator('[data-slot="tab"][data-href="/project"]').get_by_role("link").click()
        page.get_by_role("button", name="현재 탭 오른쪽에 분할").click()
        split = page.locator('[data-slot="pane-split"]')
        expect(split).to_be_visible()
        chat = split.frame_locator('iframe[title="/project"]')
        expect(chat.locator('[data-slot="chat-prompt-rail"] button')).to_have_count(31)
        g = chat.locator('.chat-rails-host').evaluate("""el => {
          const host = el.getBoundingClientRect();
          const left = el.querySelector('[data-slot=chat-prompt-rail]').getBoundingClientRect();
          const right = el.querySelector('[data-slot=chat-task-rail]').getBoundingClientRect();
          const text = el.querySelector('[data-prompt-marker] p')?.getBoundingClientRect();
          return { contained: left.left >= host.left && right.right <= host.right,
                   textClear: text && text.left >= left.right && text.right <= right.left };
        }""")
        assert g["contained"] and g["textClear"], g
        assert not state["errors"], state["errors"]
        ctx.close()
        browser.close()


def test_switch_narrow_touch_and_dark():
    with sync_playwright() as p:
        browser, ctx, page, state = open_app(
            p, {"width": 390, "height": 844}, has_touch=True, is_mobile=True, color_scheme="dark", reduced_motion="reduce")
        page.goto(f"{BASE}/project", wait_until="networkidle")
        expect(page.locator("html")).to_have_class(re.compile(r"\bdark\b"))
        g = rail_geometry(page)
        assert not g["overflow"], g
        assert not g["overlapsText"], g
        assert g["left"]["bottom"] < g["composerTop"] and g["right"]["bottom"] < g["composerTop"], g

        ticks = page.locator("[data-slot=chat-prompt-rail] button[data-prompt-index]")
        expect(ticks).to_have_count(31)
        first = ticks.first
        first.tap()
        preview = page.locator("[data-slot=chat-prompt-preview]")
        expect(preview).to_be_visible()
        expect(preview.locator(".chat-rails__prompt-text")).to_have_text("오래된 요청 1")
        viewport = page.get_by_role("region", name="대화 본문")
        assert viewport.evaluate("el => el.scrollTop") > 1000
        preview.get_by_role("button", name="이동").tap()
        expect_jump(page, 0)
        expect(preview).to_have_count(0)
        ticks.last.tap()
        assert preview.locator(".chat-rails__prompt-text").text_content() == MULTILINE
        bg = preview.evaluate("el => getComputedStyle(el).backgroundColor")
        assert bg and bg != "rgba(0, 0, 0, 0)", bg

        page.locator("[data-slot=chat-task-rail] button").tap()
        panel = page.locator("[data-slot=chat-task-checklist]")
        expect(panel).to_be_visible()
        expect(panel.locator("li")).to_have_count(6)
        box = panel.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390, box

        # Workspace switch leaves the previous conversation's rails behind.
        menu = page.get_by_role("button", name="프로젝트 목록 열기 또는 닫기")
        menu.tap()
        page.get_by_role("button", name="other", exact=True).tap()
        expect(page.locator("[data-slot=chat-prompt-rail] button[data-prompt-index]")).to_have_count(1)
        expect(page.locator("[data-slot=chat-prompt-rail] button").first).to_have_attribute(
            "aria-label", "내 요청 1: 다른 공간 요청")
        page.locator("[data-slot=chat-task-rail] button").tap()
        expect(page.locator("[data-slot=chat-task-checklist] li")).to_have_count(1)
        expect(page.locator("[data-slot=chat-task-checklist]")).to_contain_text("다른 공간 작업")
        assert not state["errors"], state["errors"]
        ctx.close()
        browser.close()


if __name__ == "__main__":
    for test in (test_desktop_prompt_index, test_desktop_task_checklist_and_live_updates,
                 test_switch_narrow_touch_and_dark):
        test()
        print(f"PASS {test.__name__}")
