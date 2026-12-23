"""Explorer VS Code button and code-server launch flow, with mocked APIs."""
import json
import os
import re
import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
WORKSPACE_A = "code-server-a"
WORKSPACE_B = "code-server-b"
BRANCH_A = "feature/vs-code-sidebar"
BRANCH_B = "release/mobile-check"
LAUNCH_URL = "http://example.test/code-server/a?ticket=one-time-fixture"
BLOCKED_URL = "http://example.test/code-server/b?ticket=blocked-tab"
STALE_URL = "http://example.test/code-server/stale?ticket=stale-workspace"
ERROR_DETAIL_503 = "code-server가 설치되어 있지 않습니다."
ERROR_DETAIL_403 = "code-server 시작에 실패했습니다."

TAB_STUB = """(() => {
  window.__codeServerTabs = [];
  window.__blockPopups = false;
  window.open = (url, target, features) => {
    if (window.__blockPopups) return null;
    const record = {
      initial: url, target, features, navigated: null, closed: false,
      opener: window, referrerPolicy: null,
    };
    let opener = window;
    const tab = { closed: false };
    Object.defineProperty(tab, 'opener', {
      get() { return opener; },
      set(value) { opener = value; record.opener = value; },
    });
    let href = url;
    tab.location = {};
    Object.defineProperty(tab.location, 'href', {
      get() { return href; },
      set(value) { href = value; record.navigated = value; },
    });
    tab.document = {
      head: {
        appendChild(node) {
          if (node.name === 'referrer') record.referrerPolicy = `${node.name}=${node.content}`;
        },
      },
      createElement(tag) { return { tag, name: '', content: '' }; },
    };
    tab.close = () => { tab.closed = true; record.closed = true; };
    window.__codeServerTabs.push(record);
    return tab;
  };
})();"""


def workspace(workspace_id, name, branch):
    return {
        "id": workspace_id,
        "name": name,
        "path": f"/tmp/{workspace_id}",
        "last_used_at": "2026-12-23T00:00:00Z",
        "last_turn_at": None,
        "turn_count": 0,
        "last_agent": None,
        "total_tokens": 0,
        "container_enabled": False,
        "container_image": None,
        "container_ports": [],
        "system_prompt": "",
        "archived": False,
        "icon": "",
        "parent_id": None,
        "branch": branch,
        "base_branch": None,
        "conversation_of": None,
    }


def headers_of(request):
    return {key.lower(): value for key, value in request.headers.items()}


def new_page(browser, viewport):
    page = browser.new_page(viewport=viewport, reduced_motion="reduce")
    state = {
        "code_server_requests": [],
        "dev_requests": [],
        "github_requests": [],
        "terminal_messages": [],
        "fail_status": None,
        "fail_detail": "",
        "hold": None,
        "held": [],
        "process_running": False,
        "urls": {WORKSPACE_A: LAUNCH_URL, WORKSPACE_B: BLOCKED_URL},
        "expected_console_urls": set(),
    }
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def console_error(message):
        if message.type != "error":
            return
        # Fetching a mocked 503/403 makes Chromium log a failed-resource line;
        # these are the assertions' expected failures, not application errors.
        if "Failed to load resource" in message.text and \
                message.location.get("url") in state["expected_console_urls"]:
            return
        errors.append(f"{message.text} ({message.location['url']})")

    page.on("console", console_error)

    def api(route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        headers = headers_of(request)
        if request.is_navigation_request():
            route.continue_()
            return
        if path.endswith("/development/code-server") and request.method == "POST":
            workspace_id = path.split("/")[-3]
            state["code_server_requests"].append({
                "workspace": workspace_id,
                "path": path,
                "method": request.method,
                "headers": headers,
                "body": request.post_data,
            })
            if state["hold"] == workspace_id:
                state["held"].append(route)
                return
            if state["fail_status"] is not None:
                state["expected_console_urls"].add(request.url)
                route.fulfill(status=state["fail_status"], json={"detail": state["fail_detail"]})
            else:
                route.fulfill(json={"url": state["urls"][workspace_id]})
        elif path.endswith("/development/pending"):
            route.fulfill(json={"requests": []})
        elif path.endswith("/development/process") and request.method == "POST":
            body = request.post_data_json or {}
            state["dev_requests"].append({"path": path, "headers": headers, "body": body})
            state["process_running"] = body.get("action") == "start"
            route.fulfill(json={
                "name": body.get("name", "Fixture"),
                "running": state["process_running"],
                "exit_code": None if state["process_running"] else 0,
                "port": None,
            })
        elif path.endswith("/development/github"):
            state["github_requests"].append({"path": path, "headers": headers, "method": request.method})
            if request.method == "GET":
                route.fulfill(json={
                    "repo": "fixture/project", "issue": None, "pull": None,
                    "checks": [], "comments": [], "partial": False,
                })
            else:
                route.fulfill(json={"number": 1, "status": "created"})
        elif path.endswith("/development") and request.method == "GET":
            route.fulfill(json={
                "settings": {"commands": [{"name": "Fixture", "command": "echo ok", "port": None}]},
                "activity": [],
                "tasks": [],
                "processes": [{
                    "name": "Fixture", "running": state["process_running"],
                    "exit_code": None if state["process_running"] else 0, "port": None,
                }],
            })
        elif path.endswith("/files/content"):
            route.fulfill(json={"content": "# Fixture\n", "revision": "r1"})
        elif path.endswith("/files"):
            branch = BRANCH_B if f"/workspaces/{WORKSPACE_B}/" in path else BRANCH_A
            route.fulfill(json={
                "entries": [
                    {"name": "README.md", "path": "README.md", "directory": False,
                     "git_status": None, "git_ignore_rule": None},
                    {"name": "src", "path": "src", "directory": True,
                     "git_status": None, "git_ignore_rule": None},
                ],
                "git": True,
                "branch": branch,
                "summary": {"staged": 1, "modified": 2, "untracked": 0, "conflicts": 0},
            })
        elif path == "/workspaces":
            route.fulfill(json={"workspaces": [
                workspace(WORKSPACE_A, "Workspace A", BRANCH_A),
                workspace(WORKSPACE_B, "Workspace B", BRANCH_B),
            ]})
        elif path.endswith("/capabilities"):
            route.fulfill(json={"containers": False, "self_workspace": "self"})
        elif path.endswith("/models"):
            route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                "lead": [{"tier": "Medium", "agent": "codex"}]})
        elif path.endswith("/turns"):
            route.fulfill(json={"turns": []})
        elif path.endswith("/usage"):
            route.fulfill(json={"agents": {}})
        else:
            route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {},
                                "threads": [], "turns": []})

    def chat(socket):
        def receive(message):
            frame = json.loads(message)
            if frame.get("type") == "prompt":
                socket.send(json.dumps({
                    "type": "prompt_ack", "client_id": frame.get("client_id"), "accepted": True,
                }))
        socket.on_message(receive)

    def terminal(socket):
        socket.on_message(lambda message: state["terminal_messages"].append(message))
        socket.send(b"ready\r\n")

    page.add_init_script(TAB_STUB)
    page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), api)
    page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
    page.route_web_socket(re.compile(r"/ws/workspace-terminal\?workspace="), terminal)
    return page, state, errors


def tabs(page):
    return page.evaluate("window.__codeServerTabs")


def wait_for(page, predicate, message, timeout=5000):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        if predicate():
            return
        page.wait_for_timeout(25)
    raise AssertionError(message)


def expect_no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), \
        page.evaluate("({scroll: document.documentElement.scrollWidth, width: window.innerWidth})")


def expect_no_key_ui(page):
    expect(page.get_by_text("작업 공간 실행 키")).to_have_count(0)
    expect(page.get_by_role("textbox", name="작업 공간 실행 키")).to_have_count(0)
    expect(page.get_by_label("작업 공간 실행 키")).to_have_count(0)
    expect(page.get_by_text("ANA_WORKSPACE_TERMINAL_TOKEN")).to_have_count(0)


def expect_direct_post(request):
    assert request["workspace"] == WORKSPACE_A
    assert request["method"] == "POST"
    assert request["path"] == f"/workspaces/{WORKSPACE_A}/development/code-server"
    assert "x-ana-workspace-key" not in request["headers"], request["headers"]
    assert request["body"] is None, request["body"]


def expect_no_sensitive_storage(page):
    storage = page.evaluate("JSON.stringify({local: {...localStorage}, session: {...sessionStorage}})")
    assert LAUNCH_URL not in storage and BLOCKED_URL not in storage and STALE_URL not in storage, storage
    assert "x-ana-workspace-key" not in storage and "workspace-key" not in storage, storage


def test_desktop(browser):
    page, state, errors = new_page(browser, {"width": 1400, "height": 900})
    page.goto(f"{BASE}/files/{WORKSPACE_A}/README.md", wait_until="networkidle")

    aside = page.get_by_role("complementary", name="프로젝트 탐색기")
    expect(aside).to_be_visible()
    branch = aside.get_by_text(BRANCH_A, exact=True)
    expect(branch).to_be_visible()
    expect(aside.get_by_text("수정 2 · 스테이징 1", exact=True)).to_be_visible()
    button = aside.get_by_role("button", name="VS Code에서 열기", exact=True)
    expect(button).to_be_visible()
    expect(button).to_be_enabled()
    box = button.bounding_box()
    assert box and box["width"] >= 32 and box["height"] >= 32, box
    assert button.locator("svg").count() >= 1
    # The branch header must stay readable next to the button.
    branch_box = branch.bounding_box()
    button_box = button.bounding_box()
    assert branch_box and branch_box["width"] > 40 and branch_box["x"] + branch_box["width"] <= button_box["x"] + 1
    assert button_box["x"] + button_box["width"] <= aside.bounding_box()["x"] + aside.bounding_box()["width"] + 1

    button.hover()
    expect(page.locator("[data-slot='tooltip-content']")).to_contain_text("code-server")
    page.mouse.move(5, 5)
    expect_no_key_ui(page)
    expect(page.get_by_role("dialog")).to_have_count(0)

    # Keyboard activation sends the request directly: no key dialog or input.
    button.focus()
    expect(button).to_be_focused()
    button.press("Enter")
    wait_for(page, lambda: len(tabs(page)) == 1 and tabs(page)[0]["navigated"] == LAUNCH_URL,
             "launch tab did not navigate to the mocked URL")
    expect(button).to_be_enabled()
    expect(aside.get_by_role("alert")).to_have_count(0)
    expect(aside.get_by_role("link", name="VS Code 열기", exact=True)).to_have_count(0)
    assert len(state["code_server_requests"]) == 1
    expect_direct_post(state["code_server_requests"][0])
    opened = tabs(page)
    assert opened[0]["initial"] == "about:blank" and opened[0]["target"] == "_blank", opened
    assert opened[0]["navigated"] == LAUNCH_URL and not opened[0]["closed"], opened
    assert opened[0]["opener"] is None, opened
    assert opened[0]["referrerPolicy"] == "referrer=no-referrer", opened
    expect_no_sensitive_storage(page)

    # A 503 with a Korean detail shows an alert, closes the blank tab, and retries.
    state["fail_status"] = 503
    state["fail_detail"] = ERROR_DETAIL_503
    before = len(tabs(page))
    button.click()
    alert = aside.get_by_role("alert")
    expect(alert).to_have_text(ERROR_DETAIL_503)
    expect(button).to_be_enabled()
    expect_no_key_ui(page)
    opened = tabs(page)
    assert len(opened) == before + 1 and opened[-1]["navigated"] is None and opened[-1]["closed"], opened
    assert "x-ana-workspace-key" not in state["code_server_requests"][-1]["headers"]
    expect(aside.get_by_role("link", name="VS Code 열기", exact=True)).to_have_count(0)

    state["fail_status"] = None
    state["fail_detail"] = ""
    before_requests = len(state["code_server_requests"])
    button.click()
    wait_for(page, lambda: tabs(page)[-1]["navigated"] == LAUNCH_URL, "retry did not open the launch URL")
    expect(button).to_be_enabled()
    expect(aside.get_by_role("alert")).to_have_count(0)
    assert len(state["code_server_requests"]) == before_requests + 1
    assert "x-ana-workspace-key" not in state["code_server_requests"][-1]["headers"]

    # A 4xx detail is shown too and leaves the button retryable.
    state["fail_status"] = 403
    state["fail_detail"] = ERROR_DETAIL_403
    before = len(tabs(page))
    button.click()
    expect(alert).to_have_text(ERROR_DETAIL_403)
    expect(button).to_be_enabled()
    opened = tabs(page)
    assert len(opened) == before + 1 and opened[-1]["navigated"] is None and opened[-1]["closed"], opened
    state["fail_status"] = None
    state["fail_detail"] = ""

    before = len(tabs(page))
    button.click()
    wait_for(page, lambda: tabs(page)[-1]["navigated"] == LAUNCH_URL, "retry after 4xx did not open")
    expect(aside.get_by_role("alert")).to_have_count(0)
    assert len(tabs(page)) == before + 1

    # A held request keeps the button busy and ignores duplicate clicks.
    state["hold"] = WORKSPACE_A
    before_requests = len(state["code_server_requests"])
    before = len(tabs(page))
    button.evaluate("el => { el.click(); el.click(); }")
    expect(button).to_be_disabled()
    expect(button).to_have_attribute("aria-busy", "true")
    wait_for(page, lambda: len(state["held"]) == 1, "pending request was not held")
    assert len(state["code_server_requests"]) == before_requests + 1
    opened = tabs(page)
    assert len(opened) == before + 1, opened
    assert opened[-1]["initial"] == "about:blank" and opened[-1]["navigated"] is None and not opened[-1]["closed"]
    state["hold"] = None

    # Switching workspace closes the pending tab and ignores a stale success.
    page.get_by_role("button", name="Workspace B", exact=True).click()
    expect(aside.get_by_text(BRANCH_B, exact=True)).to_be_visible()
    button_b = aside.get_by_role("button", name="VS Code에서 열기", exact=True)
    expect(button_b).to_be_enabled()
    expect(button_b).not_to_have_attribute("aria-busy", "true")
    expect(aside.get_by_role("alert")).to_have_count(0)
    expect_no_key_ui(page)
    opened = tabs(page)
    assert opened[-1]["closed"] and opened[-1]["navigated"] is None, opened
    before = len(tabs(page))
    held = state["held"].pop()
    held.fulfill(json={"url": STALE_URL})
    page.wait_for_timeout(300)
    assert len(tabs(page)) == before
    assert all(tab["navigated"] != STALE_URL for tab in tabs(page)), tabs(page)
    expect(aside.get_by_role("alert")).to_have_count(0)
    expect(button_b).to_be_enabled()

    # A stale error after another workspace switch is ignored as well.
    page.get_by_role("button", name="Workspace A", exact=True).click()
    expect(aside.get_by_text(BRANCH_A, exact=True)).to_be_visible()
    button_a = aside.get_by_role("button", name="VS Code에서 열기", exact=True)
    state["hold"] = WORKSPACE_A
    held_before = len(state["held"])
    button_a.click()
    expect(button_a).to_be_disabled()
    wait_for(page, lambda: len(state["held"]) == held_before + 1, "second pending request was not held")
    state["hold"] = None
    page.get_by_role("button", name="Workspace B", exact=True).click()
    expect(aside.get_by_text(BRANCH_B, exact=True)).to_be_visible()
    button_b = aside.get_by_role("button", name="VS Code에서 열기", exact=True)
    expect(button_b).to_be_enabled()
    before = len(tabs(page))
    held = state["held"].pop()
    state["expected_console_urls"].add(held.request.url)
    held.fulfill(status=503, json={"detail": "이전 작업 공간의 오류"})
    page.wait_for_timeout(300)
    assert len(tabs(page)) == before
    expect(aside.get_by_role("alert")).to_have_count(0)
    expect(button_b).to_be_enabled()

    # A blocked popup exposes the visible fallback link and clears it on retry.
    page.evaluate("window.__blockPopups = true")
    before = len(tabs(page))
    before_requests = len(state["code_server_requests"])
    button_b.click()
    fallback = aside.get_by_role("link", name="VS Code 열기", exact=True)
    expect(fallback).to_be_visible()
    expect(fallback).to_have_attribute("href", BLOCKED_URL)
    expect(fallback).to_have_attribute("target", "_blank")
    expect(fallback).to_have_attribute("rel", "noopener noreferrer")
    expect(aside.get_by_role("status")).to_contain_text("차단")
    expect(button_b).to_be_enabled()
    assert len(tabs(page)) == before
    assert len(state["code_server_requests"]) == before_requests + 1
    assert state["code_server_requests"][-1]["workspace"] == WORKSPACE_B
    assert "x-ana-workspace-key" not in state["code_server_requests"][-1]["headers"]

    page.evaluate("window.__blockPopups = false")
    button_b.click()
    wait_for(page, lambda: tabs(page)[-1]["navigated"] == BLOCKED_URL and not tabs(page)[-1]["closed"],
             "retry after blocked popup did not open")
    expect(aside.get_by_role("link", name="VS Code 열기", exact=True)).to_have_count(0)
    expect(aside.get_by_role("status")).to_have_count(0)
    expect(aside.get_by_role("alert")).to_have_count(0)
    expect_no_sensitive_storage(page)

    assert not errors, errors
    page.close()


def test_mobile(browser):
    page, state, errors = new_page(browser, {"width": 390, "height": 844})
    page.goto(f"{BASE}/files/{WORKSPACE_A}/README.md", wait_until="networkidle")
    expect_no_overflow(page)
    page.get_by_role("button", name="프로젝트 탐색기 열기", exact=True).click()
    sheet = page.get_by_role("dialog", name="프로젝트 탐색기")
    expect(sheet).to_be_visible()
    expect(sheet.get_by_text(BRANCH_A, exact=True)).to_be_visible()
    button = sheet.get_by_role("button", name="VS Code에서 열기", exact=True)
    expect(button).to_be_visible()
    box = button.bounding_box()
    assert box and box["width"] >= 32 and box["height"] >= 32, box
    assert box["x"] + box["width"] <= 390, box
    expect_no_key_ui(page)
    expect_no_overflow(page)

    button.click()
    wait_for(page, lambda: len(tabs(page)) == 1 and tabs(page)[0]["navigated"] == LAUNCH_URL,
             "mobile launch did not open the mocked URL")
    expect(button).to_be_enabled()
    assert len(state["code_server_requests"]) == 1
    expect_direct_post(state["code_server_requests"][0])
    expect(sheet.get_by_role("alert")).to_have_count(0)
    expect(sheet.get_by_role("link", name="VS Code 열기", exact=True)).to_have_count(0)
    expect(page.get_by_role("dialog")).to_have_count(1)  # Only the explorer sheet.
    expect_no_overflow(page)
    assert not errors, errors
    page.close()


def test_development_panels_no_key(browser):
    page, state, errors = new_page(browser, {"width": 1400, "height": 900})
    page.goto(f"{BASE}/development/{WORKSPACE_A}/run", wait_until="networkidle")
    expect(page.get_by_role("navigation", name="작업 공간 도구")).to_be_visible()
    expect_no_key_ui(page)
    expect(page.get_by_text("실행 키를 입력하면")).to_have_count(0)
    start = page.get_by_role("button", name="시작", exact=True)
    expect(start).to_be_enabled()
    with page.expect_request(lambda request: request.url.endswith("/development/process")) as request_info:
        start.click()
    assert "x-ana-workspace-key" not in headers_of(request_info.value)
    expect(page.get_by_role("button", name="정지", exact=True)).to_be_visible()

    page.goto(f"{BASE}/development/{WORKSPACE_A}/links", wait_until="networkidle")
    expect(page.get_by_text("fixture/project", exact=True)).to_be_visible()
    expect_no_key_ui(page)
    assert state["github_requests"], state["github_requests"]
    assert all("x-ana-workspace-key" not in request["headers"] for request in state["github_requests"])
    with page.expect_request(
            lambda request: request.url.endswith("/development/github") and request.method == "GET") as request_info:
        page.get_by_role("button", name="다시 읽기", exact=True).click()
    assert "x-ana-workspace-key" not in headers_of(request_info.value)

    page.goto(f"{BASE}/development/{WORKSPACE_A}/terminal", wait_until="networkidle")
    expect(page.get_by_label("워크스페이스 터미널")).to_be_visible()
    expect_no_key_ui(page)
    wait_for(page, lambda: len(state["terminal_messages"]) > 0, "terminal did not send resize")
    for message in state["terminal_messages"]:
        frame = json.loads(message)
        assert "key" not in frame, frame
        assert frame["type"] in ("resize", "input", "stop"), frame
    expect(page.get_by_role("status").filter(has_text="연결됨")).to_be_visible()
    expect_no_overflow(page)
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        test_desktop(browser)
        test_mobile(browser)
        test_development_panels_no_key(browser)
        browser.close()
    print("PASS explorer VS Code button, direct code-server launch, errors, workspace switch, "
          "popup fallback, mobile sheet, and removal of key UI")
