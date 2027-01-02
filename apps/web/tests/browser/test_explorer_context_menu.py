"""Explorer context menu and drop targets with mocked HTTP and WebSocket APIs."""
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from test_file_path_drop import BASE, CONTEXT, entry, workspace

EVIDENCE = Path(os.environ.get("ANA_EVIDENCE_DIR", "/tmp/explorer-context-menu-evidence"))
FILES = ["README.md", "notes.md", "docs/guide.md", "src/app.ts", "src/lib/util.ts", "src/lib/deep/core.ts"]


def open_app(playwright, theme="light", **options):
    browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
    context = browser.new_context(reduced_motion="reduce", color_scheme=theme, **options)
    context.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page = context.new_page()
    state = {"files": list(FILES), "moves": [], "uploads": [], "deletes": [], "errors": [], "hold": False, "held": []}
    page.on("pageerror", lambda error: state["errors"].append(str(error)))

    def http(route):
        request, url = route.request, urlsplit(route.request.url)
        path, query = url.path, parse_qs(url.query).get("path", [""])[0]
        if request.is_navigation_request():
            return route.continue_()
        if path == "/workspaces":
            return route.fulfill(json={"workspaces": [workspace("project")]})
        if path.endswith("/files/move"):
            body = request.post_data_json
            state["moves"].append((body["path"], body["destination"]))
            if body["destination"] in state["files"]:
                return route.fulfill(status=409, json={"detail": "duplicate"})

            def finish():
                state["files"][state["files"].index(body["path"])] = body["destination"]
                route.fulfill(json={"path": body["destination"]})

            return state["held"].append(finish) if state["hold"] else finish()
        if path.endswith("/files/upload"):
            state["uploads"].append(query)
            state["files"].append(query)
            return route.fulfill(status=201, json={"path": query})
        if path.endswith("/files/entry"):
            state["deletes"].append(query)
            state["files"].remove(query)
            return route.fulfill(json={"path": query})
        if path.endswith("/files"):
            prefix = f"{query}/" if query else ""
            inside = [name[len(prefix):] for name in state["files"] if name.startswith(prefix)]
            folders = sorted({name.split("/")[0] for name in inside if "/" in name})
            entries = [entry(prefix + name, True) for name in folders]
            entries += [entry(prefix + name) for name in sorted(inside) if "/" not in name]
            return route.fulfill(json={"entries": entries, "git": False, "branch": None, "summary": {
                "staged": 0, "modified": 0, "untracked": 0, "conflicts": 0}})
        if path.endswith("/turns"):
            return route.fulfill(json={"turns": [], "context": CONTEXT})
        if path.endswith("/models"):
            return route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                       "lead": [{"tier": "Medium", "agent": "codex"}]})
        return route.fulfill(json={"tasks": [], "requests": [], "agents": {}})

    page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), http)
    page.route_web_socket(re.compile(r"/ws/chat\?workspace="), lambda socket: socket.on_message(lambda _: None))
    page.goto(f"{BASE}/project")
    return browser, page, state


def file(page, path):
    return page.locator(f'[data-file-path="{path}"]')


def expand(page):
    for name in ("docs", "src", "lib", "deep"):
        page.get_by_role("button", name=name, exact=True).click()
    expect(file(page, "src/lib/deep/core.ts")).to_be_visible()


def inside_viewport(page, menu):
    box, view = menu.bounding_box(), page.viewport_size
    assert box["x"] >= 0 and box["y"] >= 0, box
    assert box["x"] + box["width"] <= view["width"] and box["y"] + box["height"] <= view["height"], (box, view)
    return box


def shot(page, name):
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=EVIDENCE / f"{name}.png")


def desktop(playwright, theme):
    browser, page, state = open_app(playwright, theme, viewport={"width": 1500, "height": 900})
    menu = page.get_by_role("menu")
    dialog = page.get_by_role("dialog")
    readme = file(page, "README.md")
    expect(readme).to_be_visible()
    assert page.evaluate("document.documentElement.classList.contains('dark')") == (theme == "dark")
    expand(page)
    expect(page.get_by_role("button", name=re.compile("파일 메뉴"))).to_have_count(0)
    url = page.url

    # The menu opens at the pointer anywhere on the row, without opening the file.
    row = readme.bounding_box()
    for x in (30, row["width"] / 2):
        point = (row["x"] + x, row["y"] + row["height"] / 2)
        page.mouse.click(*point, button="right")
        expect(menu).to_be_visible()
        expect(menu.get_by_role("menuitem")).to_have_text(["이름 변경", "대화에 올리기", "삭제"])
        box = inside_viewport(page, menu)
        assert abs(box["x"] - point[0]) <= 4 and abs(box["y"] - point[1]) <= 4, (point, box)
        expect(dialog).to_have_count(0)
        if x == 30:
            shot(page, f"menu-{theme}")
            page.keyboard.press("Escape")
        else:
            page.mouse.click(600, 300)
        expect(menu).to_have_count(0)
    assert page.url == url

    # At the window edge it stays on screen.
    page.mouse.click(row["x"] + row["width"] - 3, row["y"] + 5, button="right")
    expect(menu).to_be_visible()
    inside_viewport(page, menu)
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    page.set_viewport_size({"width": 1500, "height": 400})
    file(page, "notes.md").scroll_into_view_if_needed()
    file(page, "notes.md").click(button="right")
    inside_viewport(page, menu)
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    page.set_viewport_size({"width": 1500, "height": 900})

    # Right-clicking another file while the menu is open moves it there.
    readme.click(button="right")
    expect(menu).to_have_accessible_name("README.md 작업")
    other = file(page, "src/app.ts").bounding_box()
    page.mouse.click(other["x"] + 60, other["y"] + 10, button="right")
    expect(menu).to_have_accessible_name("src/app.ts 작업")
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)

    # A folder has no file actions.
    page.get_by_role("button", name="docs", exact=True).click(button="right")
    expect(menu).to_have_count(0)

    # Keyboard: open, move, dismiss back to the row, and reach the confirmation.
    for key in ("Shift+F10", "ContextMenu"):
        readme.focus()
        page.keyboard.press(key)
        expect(menu).to_be_visible()
        box, row = inside_viewport(page, menu), readme.bounding_box()
        assert row["x"] <= box["x"] <= row["x"] + row["width"] and abs(box["y"] - row["y"] - row["height"]) <= 4, box
        page.keyboard.press("Escape")
        expect(menu).to_have_count(0)
        expect(readme).to_be_focused()
    page.keyboard.press("Shift+F10")
    expect(menu).to_be_visible()
    page.keyboard.press("End")
    expect(menu.get_by_role("menuitem", name="삭제")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog", name="파일 삭제")).to_contain_text("되돌릴 수 없습니다")
    page.get_by_role("button", name="취소").click()
    expect(dialog).to_have_count(0)
    expect(readme).to_be_focused()
    assert not state["deletes"]
    readme.click(button="right")
    menu.get_by_role("menuitem", name="이름 변경").click()
    expect(page.get_by_role("textbox", name="파일 경로")).to_be_focused()
    expect(page.get_by_role("textbox", name="파일 경로")).to_have_value("README.md")
    page.get_by_role("textbox", name="파일 경로").fill("docs/guide.md")
    page.get_by_role("button", name="변경", exact=True).click()
    expect(page.get_by_role("dialog").get_by_role("alert")).to_contain_text("덮어쓰지 않았습니다")
    page.get_by_role("textbox", name="파일 경로").fill("INTRO.md")
    page.get_by_role("button", name="변경", exact=True).click()
    expect(file(page, "INTRO.md")).to_be_visible()
    no_move_notice(page)
    state["moves"].clear()

    drops(page, state, theme)
    assert page.url == url
    assert not state["errors"], state["errors"]
    browser.close()


def no_move_notice(page):
    expect(page.get_by_text("파일 변경 중…")).to_have_count(0)
    expect(page.get_by_text(re.compile("이동했습니다|이동 완료"))).to_have_count(0)


def drops(page, state, theme):
    active = page.locator("[data-drop-active]")
    panel = page.get_by_role("tabpanel", name="파일", exact=True)
    layout = """() => [...document.querySelectorAll('[data-file-path], [data-drop-folder] > button')]
        .map(el => { const box = el.getBoundingClientRect(); return [box.x, box.y, box.width, box.height]; })"""

    def over(target, position=None):
        box = target.bounding_box()
        x, y = position or (box["width"] / 2, box["height"] / 2)
        page.mouse.move(box["x"] + x, box["y"] + y, steps=6)
        page.mouse.move(box["x"] + x + 2, box["y"] + y)

    def drag(source, target, position=None):
        file(page, source).hover()
        page.mouse.down()
        over(target, position)

    def outlined(folder):
        expect(active).to_have_count(1)
        assert active.evaluate("el => el.getAttribute('role') === 'tabpanel' ? '' : el.dataset.dropFolder") == folder
        assert active.evaluate("el => getComputedStyle(el).outlineStyle") == "solid"

    def moved(source, destination):
        expect(active).to_have_count(0)
        expect(file(page, destination)).to_be_visible()
        expect(file(page, source)).to_have_count(0)
        no_move_notice(page)
        assert state["moves"] == [(source, destination)], state["moves"]
        state["moves"].clear()

    empty = (40, 700)
    before = page.evaluate(layout)
    # One drag across every kind of target outlines the folder that would receive it.
    drag("docs/guide.md", file(page, "src/app.ts"))
    outlined("src")
    shot(page, f"drop-folder-{theme}")
    assert page.evaluate(layout) == before
    expect(page.get_by_text("대상:")).to_have_count(0)
    for target, folder in ((page.get_by_role("button", name="lib", exact=True), "src/lib"),
                           (file(page, "src/lib/util.ts"), "src/lib"),
                           (file(page, "src/lib/deep/core.ts"), "src/lib/deep"),
                           (file(page, "notes.md"), "")):
        over(target)
        outlined(folder)
    over(panel, empty)
    outlined("")
    shot(page, f"drop-root-{theme}")
    assert page.evaluate(layout) == before
    # Its own folder is not a destination; leaving and Escape clear the outline.
    over(page.get_by_role("button", name="docs", exact=True))
    expect(active).to_have_count(0)
    over(file(page, "src/app.ts"))
    outlined("src")
    page.mouse.move(600, 300, steps=6)
    expect(active).to_have_count(0)
    over(file(page, "src/app.ts"))
    outlined("src")
    page.keyboard.press("Escape")
    expect(active).to_have_count(0)
    page.mouse.up()
    assert not state["moves"]

    # Same-directory drops send nothing, at the root and below it.
    for source, target in (("src/lib/util.ts", page.get_by_role("button", name="lib", exact=True)),
                           ("INTRO.md", file(page, "notes.md"))):
        drag(source, target)
        expect(active).to_have_count(0)
        page.mouse.up()
    assert not state["moves"]

    # A drop goes where the outline was.
    drag("INTRO.md", file(page, "src/lib/deep/core.ts"))
    outlined("src/lib/deep")
    page.mouse.up()
    moved("INTRO.md", "src/lib/deep/INTRO.md")
    drag("src/lib/deep/INTRO.md", file(page, "notes.md"))
    page.mouse.up()
    moved("src/lib/deep/INTRO.md", "INTRO.md")
    drag("INTRO.md", page.get_by_role("button", name="docs", exact=True))
    page.mouse.up()
    moved("INTRO.md", "docs/INTRO.md")
    drag("docs/INTRO.md", panel, empty)
    page.mouse.up()
    moved("docs/INTRO.md", "INTRO.md")

    # A second drop while the first is pending is ignored.
    state["hold"] = True
    drag("INTRO.md", file(page, "src/app.ts"))
    page.mouse.up()
    expect(page.get_by_text("파일 변경 중…")).to_be_visible()
    drag("INTRO.md", file(page, "docs/guide.md"))
    expect(active).to_have_count(0)
    page.mouse.up()
    state["hold"] = False
    state["held"].pop()()
    moved("INTRO.md", "src/INTRO.md")

    # A name already taken there is refused, and the file stays.
    state["files"].append("docs/INTRO.md")
    page.get_by_role("button", name="탐색기 새로고침").click()
    expect(file(page, "docs/INTRO.md")).to_be_visible()
    drag("src/INTRO.md", file(page, "docs/guide.md"))
    page.mouse.up()
    expect(page.get_by_role("alert").filter(has_text="덮어쓰지 않았습니다")).to_be_visible()
    expect(file(page, "src/INTRO.md")).to_be_visible()
    no_move_notice(page)
    assert state["moves"] == [("src/INTRO.md", "docs/INTRO.md")]

    # Files from outside the browser use the same targets.
    fire = """(el, [types, name]) => {
        const data = new DataTransfer();
        data.items.add(new File(['x'], name));
        for (const type of types) el.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: data }));
    }"""
    for target, folder, name in ((file(page, "src/lib/deep/core.ts"), "src/lib/deep", "deep.txt"),
                                 (file(page, "notes.md"), "", "top.txt"), (panel, "", "blank.txt")):
        target.evaluate(fire, [["dragover"], name])
        outlined(folder)
        target.evaluate(fire, [["drop"], name])
        expect(active).to_have_count(0)
        path = f"{folder}/{name}" if folder else name
        expect(file(page, path)).to_be_visible()
        assert state["uploads"][-1] == path
    assert len(state["uploads"]) == 3


def mobile(playwright, theme):
    browser, page, state = open_app(playwright, theme, viewport={"width": 390, "height": 844},
                                    has_touch=True, is_mobile=True)
    page.get_by_role("button", name="프로젝트 탐색기 열기").tap()
    sheet = page.get_by_role("dialog", name="프로젝트 탐색기")
    menu = page.get_by_role("menu")
    readme = file(page, "README.md")
    expect(readme).to_be_visible()
    page.wait_for_timeout(400)
    url, row = page.url, readme.bounding_box()
    point = {"x": row["x"] + row["width"] - 20, "y": row["y"] + row["height"] / 2}
    touch = page.context.new_cdp_session(page)

    def press(kind, points):
        touch.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    # Scrolling is not a long press.
    press("touchStart", [point])
    press("touchMove", [{**point, "y": point["y"] + 40}])
    page.wait_for_timeout(700)
    press("touchEnd", [])
    expect(menu).to_have_count(0)

    press("touchStart", [point])
    expect(menu).to_be_visible()
    press("touchEnd", [])
    page.wait_for_timeout(300)
    expect(menu).to_be_visible()
    inside_viewport(page, menu)
    for item in menu.get_by_role("menuitem").all():
        assert item.bounding_box()["height"] >= 44
    shot(page, f"mobile-{theme}")
    assert page.url == url
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    page.wait_for_timeout(300)
    expect(sheet).to_be_visible()

    # Tapping the backdrop or another file only dismisses the menu.
    other = file(page, "notes.md").bounding_box()
    for outside in ((20, 600), (other["x"] + 40, other["y"] + 20)):
        press("touchStart", [point])
        expect(menu).to_be_visible()
        press("touchEnd", [])
        page.wait_for_timeout(600)  # The menu ignores outside presses right after a long press.
        page.touchscreen.tap(*outside)
        expect(menu).to_have_count(0)
        page.wait_for_timeout(300)
        expect(sheet).to_be_visible()
        assert page.url == url

    press("touchStart", [point])
    expect(menu).to_be_visible()
    press("touchEnd", [])
    menu.get_by_role("menuitem", name="삭제").tap()
    confirm = page.get_by_role("dialog", name="파일 삭제")
    expect(confirm).to_contain_text("되돌릴 수 없습니다")
    assert not state["deletes"]
    confirm.get_by_role("button", name="영구 삭제").tap()
    expect(readme).to_have_count(0)
    assert state["deletes"] == ["README.md"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not state["errors"], state["errors"]
    browser.close()


def test_explorer_context_menu():
    with sync_playwright() as playwright:
        for theme in ("light", "dark"):
            desktop(playwright, theme)
            mobile(playwright, theme)


if __name__ == "__main__":
    test_explorer_context_menu()
    print("PASS explorer context menu, drop targets, moves, uploads, touch, light and dark")
