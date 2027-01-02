"""Local chat notes; all application HTTP and WebSocket traffic is mocked.

Run against an isolated Next dev server (no API, DB or Docker):
  npm --prefix apps/web run dev -- --hostname 127.0.0.1 --port 3283
  ANA_TEST_CHROMIUM=/usr/bin/chromium python -m pytest -q \
    apps/web/tests/browser/test_chat_sticky_note.py
Optional ANA_STICKY_ARTIFACTS selects the screenshot directory.
"""

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3283")
ARTIFACTS = Path(os.environ.get("ANA_STICKY_ARTIFACTS", f"/tmp/ana-sticky-{time.strftime('%Y%m%d-%H%M%S')}"))
NOTE = '[data-slot="chat-sticky-note"]'
KEY = "ana:chat-note:project"
TEXT = "회의 메모: 한글 입력\n<script>window.noteExecuted = true</script>"


def workspace(name):
    return {"id": name, "name": name, "path": f"/tmp/{name}", "last_used_at": "2026-12-17T10:00:00Z",
            "last_turn_at": None, "turn_count": 1, "last_agent": None, "total_tokens": 0,
            "container_enabled": False, "container_image": None, "container_ports": [], "system_prompt": "",
            "archived": False, "icon": "", "parent_id": None, "branch": "", "base_branch": "",
            "conversation_of": "project" if name == "other" else None}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        instance = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM", "/usr/bin/chromium"))
        yield instance
        instance.close()


def open_app(browser, *, mobile=False, theme="light", reduced=False, storage=None, split=False):
    ctx = browser.new_context(
        viewport={"width": 390 if mobile else 1400, "height": 844 if mobile else 900},
        has_touch=mobile, is_mobile=mobile, color_scheme=theme,
        reduced_motion="reduce" if reduced else "no-preference",
    )
    state = {"errors": [], "sent": [], "http": [], "island": True}
    ctx.add_init_script(f"try {{ localStorage.setItem('theme', {json.dumps(theme)}); }} catch {{}}")
    if storage:
        ctx.add_init_script("""(() => {
          const get = Storage.prototype.getItem;
          const set = Storage.prototype.setItem;
          const remove = Storage.prototype.removeItem;
          const fails = key => String(key).startsWith('ana:chat-note:');
          const mode = %s;
          Storage.prototype.getItem = function(key) {
            if (mode === 'unavailable' && fails(key)) throw new DOMException('blocked', 'SecurityError');
            return get.call(this, key);
          };
          Storage.prototype.setItem = function(key, value) {
            if (fails(key)) throw new DOMException('full', 'QuotaExceededError');
            return set.call(this, key, value);
          };
          Storage.prototype.removeItem = function(key) {
            if (fails(key)) throw new DOMException('blocked', 'SecurityError');
            return remove.call(this, key);
          };
        })();""" % json.dumps(storage))
    if split:
        saved = {"tabs": [{"href": "/project", "title": "project"}, {"href": "/other", "title": "other"}],
                 "layout": {"kind": "split", "id": "p3", "dir": "row", "ratio": 0.5, "children": [
                     {"kind": "leaf", "id": "p1", "tabs": ["/project"], "active": "/project"},
                     {"kind": "leaf", "id": "p2", "tabs": ["/other"], "active": "/other"}]},
                 "focused": "p1", "scope": "project", "lastWorkspaceId": "project"}
        ctx.add_init_script(f"try {{ sessionStorage.setItem('ana_tabs', {json.dumps(json.dumps(saved))}); }} catch {{}}")

    def http(route):
        req = route.request
        path = urlsplit(req.url).path
        if urlsplit(req.url).netloc == urlsplit(BASE).netloc and (
            req.is_navigation_request() or req.headers.get("rsc") == "1"
            or path.startswith(("/_next/", "/fonts/", "/material-icons/", "/favicon"))
        ):
            return route.continue_()
        state["http"].append((req.method, path, req.post_data))
        headers = {"access-control-allow-origin": "*"}
        if path.endswith("/workspaces"):
            other = workspace("other")
            if not split:
                other["conversation_of"] = None
            body = {"workspaces": [workspace("project"), other]}
        elif path.endswith("/turns"):
            tasks = [{"id": "task", "title": "테스트 실행", "agent": "codex", "status": "running"}] if state["island"] else []
            body = {"turns": [{"id": 1, "prompt": "메모와 분리된 채팅 요청", "response": "채팅 답변",
                              "agent": "codex", "cost_usd": None, "created_at": "2026-12-17T10:00:00Z",
                              "meta": {"client_id": "prompt", "blocks": [{"kind": "text", "text": "채팅 답변"}],
                                       "subagents": tasks}}],
                    "totals": {"cost_usd": 0, "tokens": 0}, "has_more": False, "oldest_id": 1,
                    "context": {"limit": 1000, "recent_tokens": 0, "summary_tokens": 0, "compacted": False}}
        elif path.endswith("/models"):
            body = {"agents": ["codex"], "tiers": ["Medium"], "lead": [{"tier": "Medium", "agent": "codex"}]}
        else:
            body = {"tasks": [], "requests": [], "agents": {}}
        return route.fulfill(json=body, headers=headers)

    def socket(ws):
        if "/_next/" in ws.url:
            ws.connect_to_server()
            return
        ws.on_message(lambda message: state["sent"].append(message))
        if "/ws/chat?" in ws.url:
            session = parse_qs(urlsplit(ws.url).query)["workspace"][0]
            ws.send(json.dumps({"type": "thread_id", "text": session, "session_id": session,
                                "is_error": False, "server_now": time.time()}))

    ctx.route("**/*", http)
    ctx.route_web_socket(re.compile(".*"), socket)
    def watch(page):
        page.on("pageerror", lambda error: state["errors"].append(str(error)))
        page.on("console", lambda message: state["errors"].append(message.text) if message.type == "error" else None)

    ctx.on("page", watch)
    page = ctx.new_page()
    page.goto(f"{BASE}/project", wait_until="domcontentloaded")
    if not split:
        expect(page.locator('[data-slot="delegation-island"]')).to_be_visible()
    return ctx, page, state


def controls(page):
    return page.get_by_role("button", name="대화 메모", exact=True), page.get_by_role("textbox", name="대화 메모 내용")


def settle(page):
    page.wait_for_timeout(400)


def geometry(page, *, expanded=False):
    result = page.locator(NOTE).evaluate("""el => {
      const r = el.getBoundingClientRect();
      const host = el.closest('.conversation-layout').getBoundingClientRect();
      const intersects = s => [...document.querySelectorAll(s)].some(node => {
        const b = node.getBoundingClientRect();
        return r.left < b.right && r.right > b.left && r.top < b.bottom && r.bottom > b.top;
      });
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height,
        host: {left: host.left, right: host.right, top: host.top, bottom: host.bottom},
        island: intersects('[data-slot=delegation-island] > div > button'),
        rails: intersects('[data-slot=chat-prompt-rail], [data-slot=chat-task-rail]'),
        overflow: document.documentElement.scrollWidth > innerWidth,
        duration: getComputedStyle(el).transitionDuration };
    }""")
    assert result["left"] >= result["host"]["left"] and result["right"] <= result["host"]["right"], result
    assert result["top"] >= result["host"]["top"] and result["bottom"] <= result["host"]["bottom"], result
    assert not result["overflow"], result
    if not expanded:
        assert result["width"] == 44 and result["height"] == 44, result
        assert not result["island"] and not result["rails"], result
    return result


def screenshot(page, name):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    settle(page)
    page.screenshot(path=str(ARTIFACTS / f"{name}.png"))


def check_contrast(page):
    ratios = page.locator(NOTE).evaluate("""el => {
      const luminance = color => {
        const c = color.match(/[\\d.]+/g).slice(0, 3).map(Number).map(v => {
          v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
        });
        return c[0] * .2126 + c[1] * .7152 + c[2] * .0722;
      };
      const bg = luminance(getComputedStyle(el).backgroundColor);
      const textarea = el.querySelector('textarea');
      return [getComputedStyle(el).color, getComputedStyle(el.querySelector('p')).color,
        getComputedStyle(textarea, '::placeholder').color].map(color => {
          const fg = luminance(color);
          return (Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05);
        });
    }""")
    assert min(ratios) >= 4.5, ratios


def navigate_workspace(page, name):
    button = page.get_by_role("button", name=name, exact=True)
    if not button.is_visible():
        page.get_by_role("button", name="프로젝트 목록 열기 또는 닫기").click()
    button.click()
    page.wait_for_url(f"{BASE}/{name}")


def assert_private(state):
    for message in state["sent"]:
        try:
            decoded = json.loads(message)
        except (ValueError, TypeError):
            decoded = message
        assert "회의 메모" not in str(decoded), message
    assert all(not body or "회의 메모" not in str(json.loads(body)) for _, _, body in state["http"]), state["http"]
    assert not state["errors"], state["errors"]


@pytest.mark.parametrize("mobile", [False, True], ids=["desktop", "mobile"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_interaction_persistence_isolation(browser, mobile, theme):
    ctx, page, state = open_app(browser, mobile=mobile, theme=theme)
    try:
        trigger, editor = controls(page)
        expect(trigger).to_have_attribute("aria-expanded", "false")
        expect(editor).not_to_be_visible()
        geometry(page)
        assert page.locator("html").evaluate("el => el.classList.contains('dark')") == (theme == "dark")
        # The idle note stays beneath an expanded island, including narrow panes.
        island = page.locator('[data-slot="delegation-island"] > div > button')
        island.tap() if mobile else island.hover()
        settle(page)
        assert page.locator(NOTE).evaluate("""el => {
          const r = el.getBoundingClientRect();
          const x = r.left + r.width / 2, y = r.top + r.height / 2;
          const island = document.querySelector('[data-slot=delegation-island] > div').getBoundingClientRect();
          const hit = document.elementFromPoint(x, y);
          const overlaps = x >= island.left && x <= island.right && y >= island.top && y <= island.bottom;
          return overlaps ? !!hit?.closest('[data-slot=delegation-island]') : el.contains(hit);
        }""")
        page.mouse.click(10, 500)
        page.mouse.move(5, 500)
        settle(page)
        screenshot(page, f"{theme}-{'mobile' if mobile else 'desktop'}-collapsed")
        composer = page.locator('textarea:not([aria-label="대화 메모 내용"])').first
        composer.fill("전송하지 않은 요청")
        if mobile:
            trigger.tap()
        else:
            trigger.hover()
            expect(trigger).to_have_attribute("aria-expanded", "true")
            expect(composer).to_be_focused()  # Hover never takes focus.
            samples = page.locator(NOTE).evaluate("""async el => {
              const widths = [];
              for (let i = 0; i < 20; i++) {
                widths.push(el.getBoundingClientRect().width);
                await new Promise(requestAnimationFrame);
              }
              return widths;
            }""")
            assert samples[-1] > 44 and all(b >= a - 1 for a, b in zip(samples, samples[1:])), samples
            page.mouse.move(5, 500)
            expect(trigger).to_have_attribute("aria-expanded", "false")
            trigger.hover()
        expect(editor).to_be_visible()
        settle(page)
        geometry(page, expanded=True)
        check_contrast(page)
        editor.fill(TEXT)
        page.mouse.move(5, 500)
        settle(page)
        expect(editor).to_be_focused()
        expect(trigger).to_have_attribute("aria-expanded", "true")
        editor.press("End")
        editor.press("Enter")
        editor.press("Control+Enter")
        assert "\n" in editor.input_value()
        expect(composer).to_have_value("전송하지 않은 요청")
        assert page.evaluate("window.noteExecuted") is None
        # Synthetic composition verifies that Escape used by Korean IME cannot dismiss.
        editor.dispatch_event("compositionstart", {"data": "한"})
        editor.dispatch_event("keydown", {"key": "Escape", "isComposing": True, "keyCode": 229})
        expect(editor).to_be_focused()
        expect(trigger).to_have_attribute("aria-expanded", "true")
        editor.dispatch_event("compositionend", {"data": "한"})
        screenshot(page, f"{theme}-{'mobile' if mobile else 'desktop'}-editing")
        stored = editor.input_value()
        assert page.evaluate("key => localStorage.getItem(key)", KEY) == stored
        editor.press("Escape")
        expect(trigger).to_be_focused()
        expect(trigger).to_have_attribute("aria-expanded", "false")
        settle(page)
        geometry(page)

        # Keyboard focus and Enter open the note, then Tab reaches its editor.
        trigger.press("Tab")
        trigger.focus()
        expect(trigger).to_have_attribute("aria-expanded", "true")
        trigger.press("Enter")
        trigger.press("Tab")
        if not editor.evaluate("el => el === document.activeElement"):
            page.keyboard.press("Tab")
        expect(editor).to_be_focused()
        viewport = page.get_by_role("region", name="대화 본문").bounding_box()
        page.mouse.click(viewport["x"] + 20, viewport["y"] + viewport["height"] - 20)
        expect(trigger).to_have_attribute("aria-expanded", "false")

        page.reload(wait_until="networkidle")
        trigger, editor = controls(page)
        trigger.click()
        expect(editor).to_have_value(stored)
        page.get_by_role("button", name="메모 닫기").click()
        navigate_workspace(page, "other")
        trigger, editor = controls(page)
        expect(trigger).to_have_attribute("aria-expanded", "false")
        trigger.click()
        expect(editor).to_have_value("")
        editor.fill("다른 대화 전용 메모")
        # Both workspace switches use the real sidebar and client navigation.
        navigate_workspace(page, "project")
        trigger, editor = controls(page)
        trigger.click()
        expect(editor).to_have_value(stored)
        editor.fill("")
        assert page.evaluate("key => localStorage.getItem(key)", KEY) is None
        page.reload(wait_until="networkidle")
        trigger, editor = controls(page)
        trigger.click()
        expect(editor).to_have_value("")
        assert_private(state)
    finally:
        ctx.close()


@pytest.mark.parametrize("failure", ["unavailable", "quota"])
def test_storage_failure_retains_editable_draft(browser, failure):
    ctx, page, state = open_app(browser, storage=failure)
    try:
        trigger, editor = controls(page)
        trigger.click()
        editor.fill(TEXT)
        expect(page.get_by_role("status").filter(has_text="브라우저에 저장할 수 없습니다")).to_be_visible()
        editor.press("Escape")
        trigger.click()
        expect(editor).to_have_value(TEXT)
        screenshot(page, f"storage-{failure}")
        assert_private(state)
    finally:
        ctx.close()


def test_reduced_motion_without_island_and_short_narrow_pane(browser):
    ctx, page, state = open_app(browser, reduced=True)
    try:
        state["island"] = False
        page.set_viewport_size({"width": 320, "height": 400})
        page.goto(f"{BASE}/project?pane=1", wait_until="networkidle")
        expect(page.locator("[data-slot=delegation-island]")).to_have_count(0)
        trigger, editor = controls(page)
        closed = geometry(page)
        assert closed["duration"] == "0s", closed
        assert closed["top"] - closed["host"]["top"] <= 10, closed
        trigger.hover()
        expect(editor).to_be_visible()
        geometry(page, expanded=True)
        editor.fill("긴 메모 " * 400)
        assert editor.evaluate("el => el.scrollHeight > el.clientHeight")
        page.set_viewport_size({"width": 280, "height": 320})
        geometry(page, expanded=True)
        screenshot(page, "reduced-motion-narrow")
        assert_private(state)
    finally:
        ctx.close()


def test_real_split_panes_have_independent_notes(browser):
    ctx, page, state = open_app(browser, split=True, theme="dark")
    try:
        expect(page.locator('[data-slot="pane-frame"]')).to_have_count(2)
        frames = [page.frame_locator('[data-slot="pane-frame"]').nth(i) for i in range(2)]
        for i, frame in enumerate(frames):
            trigger, editor = controls(frame)
            expect(trigger).to_be_visible()
            trigger.click()
            expect(editor).to_have_value("")
            editor.fill(f"분할 메모 {i}")
            settle(page)
            geometry(frame, expanded=True)
        page.set_viewport_size({"width": 950, "height": 650})
        settle(page)
        for i, frame in enumerate(frames):
            key = KEY if i == 0 else "ana:chat-note:other"
            assert frame.locator(NOTE).evaluate("(_, key) => localStorage.getItem(key)", key) == f"분할 메모 {i}"
            trigger, editor = controls(frame)
            if trigger.get_attribute("aria-expanded") == "false":
                trigger.click()
                settle(page)
            expect(editor).to_have_value(f"분할 메모 {i}")
            geometry(frame, expanded=True)
        screenshot(page, "split-dark")
        assert_private(state)
    finally:
        ctx.close()
