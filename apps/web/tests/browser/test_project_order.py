"""Top-level project reordering with mocked HTTP and WebSocket APIs.

No API server, database or Docker is used. Run a Next dev server on port 3271
(`NEXT_PUBLIC_API_URL=http://127.0.0.1:3270 node node_modules/next/dist/bin/next
dev -H 127.0.0.1 -p 3271` in apps/web, with NEXT_PUBLIC_WS_URL unset) and then:

  ANA_E2E_WEB=http://127.0.0.1:3271 \
  ANA_TEST_CHROMIUM=/usr/bin/chromium \
  "$HOME/.cache/ana-reasoning-venv/bin/python" apps/web/tests/browser/test_project_order.py
"""
import json
import os
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3271")
SHOTS = os.environ.get("ANA_TEST_SCREENSHOTS")
KEY = "ana:project-order:v1"
ACTIVE = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India"]
ARCHIVED = ["Yankee", "Zulu"]


def workspace(name, **extra):
    return {"id": name, "name": name, "path": f"/tmp/{name}", "last_used_at": "2026-12-17T10:00:00Z",
            "last_turn_at": None, "turn_count": 0, "last_agent": None, "total_tokens": 0,
            "container_enabled": False, "container_image": None, "container_ports": [], "system_prompt": "",
            "archived": False, "icon": "", "parent_id": None, "branch": "", "base_branch": "", **extra}


def fixtures():
    items = [workspace(name) for name in ACTIVE]
    items += [workspace("Alpha/feature-x", parent_id="Alpha", branch="feature-x"),
              workspace("Alpha/feature-y", parent_id="Alpha", branch="feature-y")]
    items += [workspace(name, archived=True) for name in ARCHIVED]
    items += [workspace("Zulu/old", parent_id="Zulu", branch="old", archived=True)]
    items += [workspace("talk", conversation_of="Alpha")]
    return items


def shot(page, name):
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png")


def open_page(browser, width, height, scheme="light", broken_storage=False):
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme,
                                  has_touch=width < 768, reduced_motion="reduce")
    init = "localStorage.setItem('theme', '%s');" % scheme
    if broken_storage:
        init += """
        for (const method of ['getItem', 'setItem']) {
            const original = Storage.prototype[method];
            Storage.prototype[method] = function(key, ...args) {
                if (key === 'ana:project-order:v1') throw new Error('storage blocked');
                return original.call(this, key, ...args);
            };
        }
        """
    context.add_init_script(init)
    page = context.new_page()
    state = {"errors": [], "sockets": {}, "workspaces": fixtures()}
    page.on("pageerror", lambda error: state["errors"].append(str(error)))

    def http(route):
        path = urlsplit(route.request.url).path
        if route.request.is_navigation_request():
            return route.continue_()
        if path.endswith("/workspaces/capabilities"):
            route.fulfill(json={"containers": False, "self_workspace": None})
        elif path.endswith("/workspaces"):
            route.fulfill(json={"workspaces": state["workspaces"]})
        elif path.endswith("/usage"):
            route.fulfill(json={"agents": {}})
        elif path.endswith("/usage/report"):
            route.fulfill(json={"agents": {}, "runs": [], "period": "2027-01",
                                "starts_at": 0, "resets_at": 0, "tracking_since": 0})
        elif path.endswith("/models"):
            route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                "lead": [{"tier": "Medium", "agent": "codex"}]})
        elif path.endswith("/routing"):
            route.fulfill(json={
                "lead": [{"agent": "codex", "tier": "Medium", "model": "", "effort": "",
                          "window": "", "utilization": None}],
                "workers": {}, "tiers": ["Medium"], "agents": ["codex"],
                "efforts": {}, "windows": [],
            })
        elif path.endswith("/settings"):
            route.fulfill(json={"routing": "", "system_prompt": "", "auth_mode": "pro",
                                "auth_modes": ["pro", "api"], "governance_mode": "normal",
                                "governance_modes": ["normal", "yolo"], "agents": ["codex"],
                                "disabled_agents": []})
        elif path.endswith("/files"):
            route.fulfill(json={"entries": [], "git": False, "branch": None,
                                "summary": {"staged": 0, "modified": 0, "untracked": 0, "conflicts": 0}})
        else:
            route.fulfill(json={"context": {"limit": 1000, "recent_tokens": 0,
                                            "summary_tokens": 0, "compacted": False},
                                "turns": [], "tasks": [], "requests": [], "agents": []})

    def chat(socket):
        session = parse_qs(urlsplit(socket.url).query)["workspace"][0]
        state["sockets"][session] = socket
        socket.send(json.dumps({"type": "thread_id", "text": session, "running": False}))

    page.route("http://127.0.0.1:3270/**", http)
    page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
    page.goto(f"{BASE}/Alpha")
    expect(page.get_by_role("textbox", name="메시지 입력")).to_be_visible()
    deadline = time.monotonic() + 10
    while "Alpha" not in state["sockets"] and time.monotonic() < deadline:
        page.wait_for_timeout(25)
    assert "Alpha" in state["sockets"], "chat socket did not connect"
    return page, state


def wait_rows(page, count, group="active"):
    expect(page.locator(f'[data-project-group="{group}"]')).to_have_count(count)


def row_ids(page, group="active"):
    return page.locator(f'[data-project-group="{group}"]').evaluate_all(
        "els => els.map(el => el.getAttribute('data-project-row'))")


def saved_order(page):
    return page.evaluate("key => JSON.parse(localStorage.getItem(key) || 'null')", KEY)


def project(page, name):
    """The project's own name button, which opens its conversation."""
    return page.locator(f'[data-project-row="{name}"] [data-sidebar="menu-button"]')


def grab_point(page, name, part):
    """A point on the project's name, its icon, or the blank space after the name."""
    row = page.locator(f'[data-project-row="{name}"]')
    if part == "icon":
        box = row.locator("[data-project-icon]").bounding_box()
    else:
        box = project(page, name).locator("span").bounding_box()
    y = box["y"] + box["height"] / 2
    if part != "blank":
        return box["x"] + box["width"] / 2, y
    button = project(page, name).bounding_box()
    x = button["x"] + button["width"] - 45
    text_end = project(page, name).locator("span").evaluate(
        "el => { const r = document.createRange(); r.selectNodeContents(el); return r.getBoundingClientRect().right }")
    assert x > text_end + 5, "the blank grab point must be past the name"
    return x, y


def drag_to_row(page, source, target, before=True, part="name"):
    """Real HTML5 mouse drag from part of a row to the top or bottom half of another."""
    page.mouse.move(*grab_point(page, source, part))
    page.mouse.down()
    box = page.locator(f'[data-project-row="{target}"]').bounding_box()
    x, y = box["x"] + 60, box["y"] + (3 if before else box["height"] - 3)
    page.mouse.move(x, y, steps=8)
    page.mouse.move(x + 2, y)
    page.mouse.up()
    expect(page.locator("[data-dragging], [data-drag-over]")).to_have_count(0)


def drag_with_feedback(page, source, target):
    """Hold a real drag over a row and return the feedback attribute before drop."""
    page.mouse.move(*grab_point(page, source, "name"))
    page.mouse.down()
    target_box = page.locator(f'[data-project-row="{target}"]').bounding_box()
    tx = target_box["x"] + 60
    ty = target_box["y"] + 3
    page.mouse.move(tx, ty, steps=8)
    page.mouse.move(tx + 2, ty)
    hint = page.locator(f'[data-project-row="{target}"]').get_attribute("data-drag-over")
    dragging = page.locator(f'[data-project-row="{source}"]').get_attribute("data-dragging")
    line = page.locator(f'[data-project-drop="{target}"]').evaluate(
        "el => { const s = getComputedStyle(el, '::before'); return [s.height, s.backgroundColor] }")
    assert line[0] == "2px" and line[1] not in ("rgba(0, 0, 0, 0)", "transparent"), line
    shot(page, "drag-feedback")
    page.mouse.move(tx + 2, target_box["y"] + target_box["height"] - 3, steps=3)
    hint_after = page.locator(f'[data-project-row="{target}"]').get_attribute("data-drag-over")
    page.keyboard.press("Escape")
    page.mouse.up()
    return hint, hint_after, dragging


def touch(cdp, kind, point=None):
    cdp.send("Input.dispatchTouchEvent", {
        "type": kind, "touchPoints": [{"x": point[0], "y": point[1]}] if point else []})


def long_press(page, cdp, name):
    point = grab_point(page, name, "name")
    touch(cdp, "touchStart", point)
    expect(page.locator(f'[data-project-row="{name}"]')).to_have_attribute("data-dragging", "true")
    return point


def test_desktop_drag_keyboard_archive_and_reload():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page, state = open_page(browser, 1440, 900, "light")
        expect(page.locator('[data-project-row="Alpha"]')).to_be_visible()
        assert row_ids(page) == ACTIVE, row_ids(page)
        expect(page.get_by_role("button", name="Alpha/feature-x", exact=True)).to_be_visible()
        expect(page.get_by_role("region", name="사용량", exact=True)).to_be_visible()

        # Drop feedback follows the pointer (before / after) and the source is marked.
        hint, hint_after, dragging = drag_with_feedback(page, "Delta", "Alpha")
        assert (hint, hint_after, dragging) == ("before", "after", "true"), (hint, hint_after, dragging)
        expect(page.locator("[data-dragging], [data-drag-over]")).to_have_count(0)
        assert row_ids(page) == ACTIVE and saved_order(page) is None, "Escape must cancel the drag"

        # No dedicated grip; branch rows and action buttons are not drag sources.
        expect(page.locator("[data-project-handle], .lucide-grip-vertical")).to_have_count(0)
        expect(page.locator("[data-project-drop] [draggable=true]")).to_have_count(len(ACTIVE))
        for name in ("Alpha/feature-x", "Alpha/feature-x 설정", "Bravo 설정"):
            assert page.get_by_role("button", name=name, exact=True).evaluate(
                "el => !el.closest('[draggable=true]')"), name

        drag_to_row(page, "Delta", "Alpha", before=True)
        expect(page.locator('[data-project-group="active"]')).to_have_count(len(ACTIVE))
        expected = ["Delta", "Alpha", "Bravo", "Charlie", "Echo", "Foxtrot", "Golf", "Hotel", "India"]
        assert row_ids(page) == expected, row_ids(page)
        assert saved_order(page)[:2] == ["Delta", "Alpha"], saved_order(page)
        assert page.url.endswith("/Alpha"), "reordering must not navigate"
        shot(page, "desktop-light-dragged")

        # The icon and the blank space after the name move the row too.
        drag_to_row(page, "Echo", "Bravo", before=True, part="blank")
        assert row_ids(page)[:5] == ["Delta", "Alpha", "Echo", "Bravo", "Charlie"], row_ids(page)
        drag_to_row(page, "Echo", "Charlie", before=False, part="icon")
        assert row_ids(page) == expected, row_ids(page)
        assert page.url.endswith("/Alpha"), "reordering must not navigate"

        # A drop on an expanded project's branches lands after the whole project.
        page.mouse.move(*grab_point(page, "Golf", "name"))
        page.mouse.down()
        branch = page.get_by_role("button", name="Alpha/feature-y", exact=True).bounding_box()
        page.mouse.move(branch["x"] + 40, branch["y"] + 10, steps=8)
        page.mouse.move(branch["x"] + 42, branch["y"] + 10)
        page.mouse.up()
        assert row_ids(page)[:4] == ["Delta", "Alpha", "Golf", "Bravo"], row_ids(page)
        drag_to_row(page, "Golf", "Foxtrot", before=False)
        assert row_ids(page) == expected, row_ids(page)

        # Reload from browser storage, branches still grouped under their project.
        page.reload()
        expect(page.get_by_role("textbox", name="메시지 입력")).to_be_visible()
        wait_rows(page, len(ACTIVE))
        assert row_ids(page) == expected, row_ids(page)

        # Keyboard: Alt+arrows on the focused project; plain arrows do nothing.
        item = project(page, "India")
        item.focus()
        page.keyboard.press("ArrowUp")
        assert row_ids(page) == expected, row_ids(page)
        page.keyboard.press("Alt+ArrowUp")
        page.keyboard.press("Alt+ArrowUp")
        assert row_ids(page)[-3:] == ["India", "Golf", "Hotel"], row_ids(page)
        expect(page.locator("[data-order-notice]")).to_contain_text("India 7번째로 이동했습니다")
        expect(item).to_be_focused()
        expect(item).to_have_attribute("aria-keyshortcuts", "Alt+ArrowUp Alt+ArrowDown")
        page.keyboard.press("Alt+ArrowDown")
        assert row_ids(page)[-3:] == ["Golf", "India", "Hotel"], row_ids(page)
        expect(item).to_be_focused()
        assert page.url.endswith("/Alpha"), "keyboard reordering must not navigate"
        expected = expected[:-3] + ["Golf", "India", "Hotel"]
        shot(page, "desktop-light-keyboard")

        # An active project cannot be dropped into the archive group.
        page.get_by_role("button", name=re.compile("^보관함")).click()
        expect(page.locator('[data-project-row="Zulu"]')).to_be_visible()
        before = row_ids(page), row_ids(page, "archived")
        drag_to_row(page, "Alpha", "Zulu", before=True)
        assert (row_ids(page), row_ids(page, "archived")) == before, "groups must stay separate"
        assert page.url.endswith("/Alpha")

        # Reordering within the archive group works independently.
        drag_to_row(page, "Zulu", "Yankee", before=True)
        assert row_ids(page, "archived") == ["Zulu", "Yankee"], row_ids(page, "archived")
        assert row_ids(page) == expected, "archive drag must not change active order"
        assert saved_order(page)[-2:] == ["Zulu", "Yankee"], saved_order(page)

        # Branch navigation and workspace settings still work.
        page.get_by_role("button", name="Alpha/feature-x", exact=True).click()
        expect(page).to_have_url(re.compile(r"/Alpha%2Ffeature-x$"))
        expect(page.get_by_role("button", name="Alpha/feature-x", exact=True)).to_have_attribute("aria-current", "page")
        page.get_by_role("button", name="Alpha", exact=True).click()
        expect(page).to_have_url(re.compile(r"/Alpha$"))
        # A plain click still opens a project, and Enter does the same.
        project(page, "Bravo").click()
        expect(page).to_have_url(re.compile(r"/Bravo$"))
        project(page, "Alpha").focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(re.compile(r"/Alpha$"))
        page.get_by_role("button", name="Bravo 브랜치").click()
        expect(page).to_have_url(re.compile(r"/Alpha$"))
        page.locator('[data-project-row="Bravo"]').hover()
        page.get_by_role("button", name="Bravo 설정", exact=True).click()
        expect(page.get_by_role("dialog", name="워크스페이스 설정")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert row_ids(page) == expected, row_ids(page)
        page.get_by_role("link", name="설정").click()
        expect(page).to_have_url(re.compile(r"/settings$"))
        routing = page.get_by_role("group", name="라우팅 단계 선택")
        expect(routing.get_by_role("button", name=re.compile(r"^Medium"))).to_be_visible()
        assert state["errors"] == [], state["errors"]
        page.context.close()
        print("PASS desktop drag feedback, persistence, keyboard controls, archive separation, branches and navigation")


def test_desktop_dark_filter_and_lifecycle():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page, state = open_page(browser, 1280, 800, "dark")
        search = page.get_by_role("textbox", name="워크스페이스 검색")
        expect(search).to_be_visible()
        # Filter to a subset; hidden projects keep their positions.
        search.fill("l")
        shown = row_ids(page)
        assert "Delta" in shown and "Alpha" in shown and "India" not in shown, shown
        drag_to_row(page, "Delta", "Alpha", before=True)
        assert row_ids(page)[:2] == ["Delta", "Alpha"], row_ids(page)
        expect(page).to_have_url(re.compile(r"/Alpha$"))
        search.fill("")
        full = row_ids(page)
        assert [name for name in full if name in shown][:2] == ["Delta", "Alpha"], full
        for name in set(ACTIVE) - set(shown):
            assert full.index(name) == ACTIVE.index(name), full
        shot(page, "desktop-dark-filtered")

        # Add a new project and remove an existing one between loads.
        state["workspaces"] = [item for item in state["workspaces"] if item["id"] != "Bravo"]
        state["workspaces"].append(workspace("Juliet"))
        page.reload()
        expect(page.get_by_role("textbox", name="메시지 입력")).to_be_visible()
        wait_rows(page, len(ACTIVE))
        assert row_ids(page) == full[:full.index("Bravo")] + full[full.index("Bravo") + 1:] + ["Juliet"], row_ids(page)
        project(page, "Juliet").focus()
        page.keyboard.press("Alt+ArrowUp")
        assert "Bravo" not in saved_order(page)
        assert "Juliet" in saved_order(page)
        assert state["errors"] == [], state["errors"]
        page.context.close()
        print("PASS dark theme, filtered drag, added/removed projects and storage reconciliation")


def test_storage_unavailable():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page, state = open_page(browser, 1280, 800, "light", broken_storage=True)
        assert row_ids(page) == ACTIVE
        project(page, "Charlie").focus()
        page.keyboard.press("Alt+ArrowDown")
        assert row_ids(page)[2:4] == ["Delta", "Charlie"], row_ids(page)
        expect(page.locator("[data-order-notice]")).to_contain_text("이 브라우저에 순서를 저장할 수 없습니다")
        assert state["errors"] == [], state["errors"]
        page.context.close()
        print("PASS unavailable storage in-memory reorder with warning and no page errors")


def test_mobile_touch_controls():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        for name, width, height, scheme in (("mobile-light", 390, 844, "light"),
                                            ("mobile-dark", 320, 640, "dark")):
            page, state = open_page(browser, width, height, scheme)
            page.get_by_role("button", name="프로젝트 목록 열기 또는 닫기").tap()
            sidebar = page.locator("[data-slot=sidebar][data-mobile=true]")
            expect(sidebar).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            cdp = page.context.new_cdp_session(page)
            expect(page.locator("[data-project-handle], .lucide-grip-vertical")).to_have_count(0)

            # Long press, then slide: the row moves and the list does not scroll.
            x, y = long_press(page, cdp, "Delta")
            box = page.locator('[data-project-row="Bravo"]').bounding_box()
            scroller = sidebar.locator("[data-sidebar=content]")
            scrolled = scroller.evaluate("el => el.scrollTop")
            for step in range(1, 7):
                touch(cdp, "touchMove", (x, y + (box["y"] + 4 - y) * step / 6))
            expect(page.locator('[data-project-row="Bravo"]')).to_have_attribute("data-drag-over", "before")
            shot(page, f"{name}-touch-drag")
            touch(cdp, "touchEnd")
            assert row_ids(page)[:4] == ["Alpha", "Delta", "Bravo", "Charlie"], row_ids(page)
            expect(page.locator("[data-dragging], [data-drag-over]")).to_have_count(0)
            assert scroller.evaluate("el => el.scrollTop") == scrolled
            assert page.url.endswith("/Alpha"), "a touch drag must not navigate"

            # A quick swipe is a scroll, never a reorder.
            before = row_ids(page)
            x, y = grab_point(page, "Charlie", "name")
            touch(cdp, "touchStart", (x, y))
            for step in range(1, 7):
                touch(cdp, "touchMove", (x, y - 15 * step))
            touch(cdp, "touchEnd")
            page.wait_for_timeout(500)
            assert row_ids(page) == before, row_ids(page)
            expect(page.locator("[data-dragging]")).to_have_count(0)
            assert page.url.endswith("/Alpha")

            # Long press and release in place: large move buttons.
            project(page, "Charlie").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            long_press(page, cdp, "Charlie")
            touch(cdp, "touchEnd")
            down = page.get_by_role("button", name="Charlie 아래로")
            expect(down).to_be_visible()
            assert down.bounding_box()["height"] >= 44, down.bounding_box()
            assert page.get_by_role("button", name="Charlie 위로").bounding_box()["height"] >= 44
            assert page.get_by_text("Charlie", exact=True).evaluate("el => el.scrollWidth <= el.clientWidth")
            assert page.url.endswith("/Alpha"), "a long press must not navigate"
            down.tap()
            assert row_ids(page)[:5] == ["Alpha", "Delta", "Bravo", "Echo", "Charlie"], row_ids(page)
            expect(page).to_have_url(re.compile(r"/Alpha$"))
            expect(sidebar).to_be_visible()
            expect(page.get_by_role("region", name="사용량", exact=True)).to_be_visible()
            shot(page, name)
            page.get_by_role("button", name="완료", exact=True).tap()
            expect(down).to_have_count(0)
            expect(project(page, "Charlie")).to_be_focused()
            project(page, "Bravo").tap()
            expect(page).to_have_url(re.compile(r"/Bravo$"))
            expect(sidebar).to_have_count(0)
            assert state["errors"] == [], state["errors"]
            page.context.close()
            print(f"PASS {name} long-press drag, swipe, move buttons, tap navigation and usage footer")


if __name__ == "__main__":
    test_desktop_drag_keyboard_archive_and_reload()
    test_desktop_dark_filter_and_lifecycle()
    test_storage_unavailable()
    test_mobile_touch_controls()
