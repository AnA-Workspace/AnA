"""No external editor launcher or editor attachment remains around files, chat, Git and terminal."""
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from test_file_path_drop import BASE, CONTEXT, entry, workspace

SOURCE = "const first = 1;"
REMOVED = re.compile(r"VS ?Code|code-server|컨텍스트 첨부|편집기 내용 첨부|편집기 연결|채팅 첨부", re.I)
REMOVED_API = re.compile(r"code-server|/(?:editor-)?context", re.I)
API_PATH = re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)")


def open_app(playwright, viewport):
    browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
    page = browser.new_page(viewport=viewport, reduced_motion="reduce")
    state = {"requests": [], "prompts": [], "terminal": [], "terminal_sockets": [], "errors": []}
    page.on("pageerror", lambda error: state["errors"].append(str(error)))

    def http(route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        # Only Next pages/assets reach the loopback server; every API is mocked.
        if url.netloc == urlsplit(BASE).netloc and not REMOVED_API.search(path) and (
                request.is_navigation_request() or not API_PATH.search(path)):
            return route.continue_()
        state["requests"].append((request.method, path))
        if path == "/workspaces":
            return route.fulfill(json={"workspaces": [workspace("project", branch="main")]})
        if path.endswith("/files/content"):
            return route.fulfill(json={"content": SOURCE, "revision": "r1"})
        if path.endswith("/files/history"):
            return route.fulfill(json={"commits": [], "empty": True})
        if path.endswith("/files"):
            return route.fulfill(json={"entries": [entry("main.ts")], "git": True, "branch": "main", "summary": {
                "staged": 1, "modified": 2, "untracked": 0, "conflicts": 0}})
        if path.endswith("/turns"):
            return route.fulfill(json={"turns": [], "context": CONTEXT})
        if path.endswith("/models"):
            return route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                       "lead": [{"tier": "Medium", "agent": "codex"}]})
        if path.endswith("/development"):
            return route.fulfill(json={"settings": {"commands": []}, "activity": [], "tasks": [], "processes": []})
        return route.fulfill(json={"tasks": [], "requests": [], "agents": {}})

    def chat(socket):
        def receive(message):
            message = json.loads(message)
            if "prompt" in message:
                state["prompts"].append(message["prompt"])
                socket.send(json.dumps({"type": "prompt_ack", "client_id": message["client_id"], "accepted": True}))

        socket.on_message(receive)

    def terminal(socket):
        connection = {"url": socket.url, "closed": False}
        state["terminal_sockets"].append(connection)
        socket.on_close(lambda code, reason: connection.update(closed=True))
        socket.on_message(lambda message: state["terminal"].append(json.loads(message)))
        socket.send(b"ready\r\n")

    def websocket(socket):
        url = urlsplit(socket.url)
        if url.path == "/ws/chat":
            chat(socket)
        elif url.path == "/ws/workspace-terminal":
            terminal(socket)
        elif url.netloc == urlsplit(BASE).netloc and url.path.startswith("/_next/"):
            socket.connect_to_server()
        else:
            state["requests"].append(("WS", url.path))
            socket.close()

    page.route("**/*", http)
    page.route_web_socket("**/*", websocket)
    return browser, page, state


def expect_removed(page):
    expect(page.get_by_text(REMOVED)).to_have_count(0)
    for role in ("button", "link", "region", "checkbox"):
        expect(page.get_by_role(role, name=REMOVED)).to_have_count(0)


def finish(browser, state):
    removed = [item for item in state["requests"] if REMOVED_API.search(item[1])]
    assert not removed, removed
    assert not state["errors"], state["errors"]
    browser.close()


def test_files_chat_and_git():
    with sync_playwright() as p:
        browser, page, state = open_app(p, {"width": 1400, "height": 900})
        page.goto(f"{BASE}/project")
        explorer = page.get_by_role("complementary", name="프로젝트 탐색기")
        composer = page.get_by_role("textbox", name="메시지 입력")
        expect(page.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()
        expect(explorer.get_by_text("main", exact=True)).to_be_visible()
        expect(explorer.get_by_text("수정 2 · 스테이징 1", exact=True)).to_be_visible()
        expect_removed(page)
        composer.fill("질문")

        # Selecting code and editing it leaves the chat draft and the message alone.
        explorer.get_by_role("button", name="main.ts").click()
        page.wait_for_url(f"{BASE}/files/project/main.ts")
        code = page.get_by_role("textbox", name="main.ts 편집")
        expect(code).to_be_visible()
        expect_removed(page)
        code.press("Control+End")
        page.keyboard.insert_text(" // draft")
        code.press("Control+a")
        expect(page.get_by_text("미저장", exact=True)).to_be_visible()
        page.locator('[data-slot="tab"][data-href="/project"]').get_by_role("link").click()
        expect(composer).to_have_value("질문")
        expect_removed(page)

        readme = explorer.get_by_role("button", name="main.ts")
        readme.drag_to(page.locator(".prompt-bar__field"))
        expect(page.locator(".prompt-bar__chip-name")).to_have_text(["main.ts"])
        assert not state["prompts"]
        page.get_by_role("button", name="메시지 보내기").click()
        expect(composer).to_have_value("")
        assert state["prompts"] == ["질문\n\n@main.ts"], state["prompts"]

        readme.click()
        expect(code).to_contain_text("// draft")
        explorer.get_by_role("tab", name="Git 이력").click()
        for name in ("Fetch", "Pull", "Push"):
            expect(explorer.get_by_role("button", name=name, exact=True)).to_be_enabled()
        expect(explorer.get_by_text("아직 커밋이 없습니다.")).to_be_visible()
        assert all(method == "GET" for method, _ in state["requests"]), state["requests"]
        finish(browser, state)


def test_terminal():
    with sync_playwright() as p:
        browser, page, state = open_app(p, {"width": 1400, "height": 900})
        page.goto(f"{BASE}/project")
        composer = page.get_by_role("textbox", name="메시지 입력")
        composer.fill("터미널을 열어도 남는 초안")
        toggle = page.get_by_role("button", name="터미널 열기", exact=True)
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(page.get_by_role("group", name="워크스페이스 터미널", exact=True)).to_have_count(0)
        assert not state["terminal_sockets"], state["terminal_sockets"]
        navigations = []
        page.on("framenavigated", lambda frame: navigations.append(frame.url) if frame == page.main_frame else None)

        toggle.click()
        panel = page.get_by_role("region", name="main 터미널", exact=True)
        expect(panel).to_be_visible()
        expect(panel.get_by_role("group", name="워크스페이스 터미널", exact=True)).to_be_visible()
        expect(panel.get_by_role("status")).to_have_text("연결됨")
        close = page.get_by_role("button", name="터미널 닫기", exact=True)
        expect(close).to_have_attribute("aria-expanded", "true")
        expect(close).to_have_attribute("aria-controls", panel.get_attribute("id"))
        connections = state["terminal_sockets"]
        # React development mode may open and clean up a preliminary effect.
        assert len([connection for connection in connections if not connection["closed"]]) == 1, connections
        assert all(parse_qs(urlsplit(connection["url"]).query) == {"workspace": ["project"]}
                   for connection in connections), connections
        connection_count = len(connections)
        expect(page).to_have_url(f"{BASE}/project")
        expect(composer).to_have_value("터미널을 열어도 남는 초안")
        expect_removed(page)
        assert any(frame.get("type") == "resize" and frame["rows"] > 0 and frame["cols"] > 0
                   for frame in state["terminal"]), state["terminal"]

        close.click()
        expect(panel).to_be_hidden()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        # The icon is keyboard reachable and reopens the existing connection.
        toggle.focus()
        toggle.press("Enter")
        expect(panel).to_be_visible()
        expect(panel.get_by_role("status")).to_have_text("연결됨")
        expect(composer).to_have_value("터미널을 열어도 남는 초안")
        expect(page).to_have_url(f"{BASE}/project")
        expect_removed(page)
        assert not navigations, navigations
        assert len(connections) == connection_count, connections
        assert len([connection for connection in connections if not connection["closed"]]) == 1, connections
        assert all("key" not in frame for frame in state["terminal"]), state["terminal"]
        finish(browser, state)


def test_mobile():
    with sync_playwright() as p:
        browser, page, state = open_app(p, {"width": 390, "height": 844})
        page.goto(f"{BASE}/project")
        expect(page.get_by_role("textbox", name="메시지 입력")).to_be_visible()
        expect_removed(page)
        page.get_by_role("button", name="프로젝트 탐색기 열기", exact=True).click()
        sheet = page.get_by_role("dialog", name="프로젝트 탐색기")
        expect(sheet.get_by_text("main", exact=True)).to_be_visible()
        expect_removed(page)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        finish(browser, state)


if __name__ == "__main__":
    for check in (test_files_chat_and_git, test_terminal, test_mobile):
        check()
        print(f"PASS {check.__name__}")
