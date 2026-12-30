"""Drag explorer files onto the chat composer with mocked HTTP and WebSocket APIs."""
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
CONTEXT = {"limit": 1000, "recent_tokens": 0, "summary_tokens": 0, "compacted": False}
ANSWER = "Quoted answer."


def drag_type(workspace):
    return f"application/x-ana-file-{workspace.encode().hex()}"


def workspace(name, **extra):
    return {"id": name, "name": name, "path": f"/tmp/{name}", "last_used_at": "2026-12-17T10:00:00Z",
            "last_turn_at": None, "turn_count": 0, "last_agent": None, "total_tokens": 0,
            "container_enabled": False, "container_image": None, "container_ports": [], "system_prompt": "",
            "archived": False, "icon": "", "parent_id": None, "branch": "", "base_branch": "", **extra}


def entry(path, directory=False):
    return {"name": path.split("/")[-1], "path": path, "directory": directory,
            "git_status": None, "git_ignore_rule": None}


def test_file_path_drop():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page(viewport={"width": 1500, "height": 850}, reduced_motion="reduce")
        errors, sent, requests, sockets = [], [], [], {}
        page.on("pageerror", lambda error: errors.append(str(error)))

        def http(route):
            url = urlsplit(route.request.url)
            if route.request.is_navigation_request():
                return route.continue_()
            requests.append((route.request.method, url.path))
            if url.path.endswith("/workspaces"):
                route.fulfill(json={"workspaces": [
                    workspace("Drop-A"), workspace("drop-a"), workspace("talk", conversation_of="Drop-A")]})
            elif url.path.endswith("/files"):
                folder = parse_qs(url.query).get("path", [""])[0]
                entries = [entry("src/my file.ts")] if folder == "src" else [entry("src", True), entry("README.md")]
                route.fulfill(json={"entries": entries, "git": False, "branch": None,
                                    "summary": {"staged": 0, "modified": 0, "untracked": 0, "conflicts": 0}})
            elif url.path.endswith("/search"):
                route.fulfill(json={"paths": ["README.md", "docs/guide.md"]})
            elif url.path.endswith("/turns"):
                route.fulfill(json={"context": CONTEXT, "turns": [
                    {"id": 1, "prompt": "Prompt", "response": ANSWER, "agent": "codex",
                     "created_at": "2026-12-17T10:00:00Z", "meta": {"blocks": [{"kind": "text", "text": ANSWER}]}}]})
            elif url.path.endswith("/models"):
                route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                    "lead": [{"tier": "Medium", "agent": "codex"}]})
            else:
                route.fulfill(json={"tasks": [], "requests": [], "agents": {}})

        def chat(socket):
            session = parse_qs(urlsplit(socket.url).query)["workspace"][0]
            sockets[session] = socket
            socket.on_message(lambda message: sent.append(json.loads(message)))

        page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), http)
        page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
        # A second conversation about the checkout: its id is not the explorer's.
        page.goto(f"{BASE}/talk")
        explorer = page.get_by_role("complementary", name="프로젝트 탐색기")
        editor = page.get_by_role("textbox", name="메시지 입력")
        field = page.locator(".prompt-bar__field")
        chips = page.locator(".prompt-bar__chip-name")
        send = page.get_by_role("button", name="메시지 보내기")
        readme = explorer.get_by_role("button", name="README.md")
        folder = explorer.get_by_role("button", name="src", exact=True)
        expect(page.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()

        def hover(source, target):
            source.hover()
            page.mouse.down()
            box = target.bounding_box()
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=8)
            # Entering an element sends only dragenter; dragover needs one more move on it.
            page.mouse.move(box["x"] + box["width"] / 2 + 2, box["y"] + box["height"] / 2)

        def synthetic(kind, value, target=field):
            return target.evaluate("""(el, [kind, value]) => {
                const data = new DataTransfer();
                if (kind === "Files") data.items.add(new File(["x"], value));
                else data.setData(kind, value);
                const fire = (type) => !el.dispatchEvent(
                    new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: data }));
                return [fire("dragover"), fire("drop")];
            }""", [kind, value])

        editor.fill("Draft")
        folder.click()
        spaced = explorer.get_by_role("button", name="my file.ts")
        expect(spaced).to_be_visible()
        requests.clear()

        # The type is predictable, so a drag from elsewhere can carry it with a plausible path.
        def refuse_forged(target=field):
            for value in ("README.md", "docs/fake.md", "C:/folder/file.ts", "C:\\folder\\file.ts"):
                assert synthetic(drag_type("Drop-A"), value, target) == [False, False], value
            expect(target).not_to_have_attribute("data-dropping", "")

        refuse_forged()
        expect(chips).to_have_count(0)

        # Feedback follows the pointer, and neither leaving nor Escape adds a path.
        hover(readme, editor)
        expect(field).to_have_attribute("data-dropping", "")
        assert field.evaluate("el => getComputedStyle(el).outlineStyle") == "solid"
        page.mouse.move(600, 200, steps=4)
        expect(field).not_to_have_attribute("data-dropping", "")
        page.mouse.up()
        hover(readme, editor)
        expect(field).to_have_attribute("data-dropping", "")
        page.keyboard.press("Escape")
        expect(field).not_to_have_attribute("data-dropping", "")
        page.mouse.up()
        refuse_forged()
        expect(chips).to_have_count(0)

        # Even during a real drag, only the path that drag started with is taken.
        hover(readme, editor)
        expect(field).to_have_attribute("data-dropping", "")
        assert synthetic(drag_type("Drop-A"), "docs/fake.md") == [True, True]
        page.keyboard.press("Escape")
        page.mouse.up()
        expect(chips).to_have_count(0)

        for source in (readme, spaced, readme):
            hover(source, editor)
            page.mouse.up()
            expect(field).not_to_have_attribute("data-dropping", "")
        expect(chips).to_have_text(["README.md", "src/my file.ts"])
        expect(editor).to_have_value("Draft")
        expect(editor).to_be_focused()
        refuse_forged()
        expect(chips).to_have_text(["README.md", "src/my file.ts"])

        # Folders and tabs are not path drags.
        for source in (folder, page.locator('[data-slot="tab"]').first):
            hover(source, editor)
            expect(field).not_to_have_attribute("data-dropping", "")
            page.keyboard.press("Escape")
            page.mouse.up()
        for kind, value in ((drag_type("drop-a"), "other.ts"), (drag_type("talk"), "other.ts"),
                            ("text/plain", "README.md"), ("Files", "outside.txt")):
            assert synthetic(kind, value) == [False, False], kind
        for value in ("../secret", "/etc/passwd", "src/../../secret", ""):
            synthetic(drag_type("Drop-A"), value)
        expect(field).not_to_have_attribute("data-dropping", "")
        expect(chips).to_have_text(["README.md", "src/my file.ts"])
        assert not sent
        assert not [item for item in requests if item[0] != "GET" or "/content" in item[1] or "/preview" in item[1]]

        page.get_by_role("button", name="README.md 제거").click()
        expect(chips).to_have_text(["src/my file.ts"])

        # The picker feeds the same list.
        def choose(path):
            page.get_by_role("button", name="파일 및 소스 추가").click()
            page.get_by_role("option", name="파일 경로 삽입").click()
            page.get_by_placeholder("삽입할 파일 검색").fill("md")
            page.get_by_role("option", name=path).click()

        for path in ("docs/guide.md", "README.md", "README.md"):
            choose(path)
        expect(chips).to_have_text(["src/my file.ts", "docs/guide.md", "README.md"])

        rect = page.get_by_text(ANSWER, exact=True).evaluate("""el => {
            const range = document.createRange();
            range.selectNodeContents(el);
            return range.getBoundingClientRect().toJSON();
        }""")
        middle = (rect["top"] + rect["bottom"]) / 2
        page.mouse.move(rect["left"] + 0.2, middle)
        page.mouse.down()
        page.mouse.move(rect["right"] + 1, middle, steps=8)
        page.mouse.up()
        page.get_by_role("button", name="질문하기", exact=True).click()
        expect(page.get_by_role("figure", name="답변 인용")).to_be_visible()

        prompt = f'> {ANSWER}\n\nDraft\n\n@"src/my file.ts" @docs/guide.md @README.md'
        send.click()
        expect(send).to_be_disabled()
        assert sent[0]["prompt"] == prompt, sent[0]["prompt"]
        # A failed send keeps the paths for the retry; an accepted one clears them.
        sockets["talk"].close(code=1011, reason="fixture disconnect")
        expect(page.get_by_text("전송 실패 · 다시 보내기")).to_be_visible(timeout=10000)
        expect(chips).to_have_count(3)
        send.click()
        expect(send).to_be_disabled()
        assert sent[1] == sent[0]
        sockets["talk"].send(json.dumps({"type": "prompt_ack", "client_id": sent[1]["client_id"], "accepted": True}))
        expect(chips).to_have_count(0)
        expect(editor).to_have_value("")
        assert len(sent) == 2

        # Attached paths stay with their conversation, and a click still opens the file.
        hover(readme, editor)
        page.mouse.up()
        expect(chips).to_have_text(["README.md"])

        # Split panes are iframes, and the explorer stays in the window around them.
        page.goto(f"{BASE}/Drop-A")
        expect(page.locator('[data-slot="tab"]')).to_have_count(2)
        pane = page.locator('[data-slot="pane"]').first.bounding_box()
        page.locator('[data-slot="tab"][data-href="/Drop-A"]').drag_to(
            page.locator('[data-slot="pane"]').first,
            target_position={"x": pane["width"] - 20, "y": pane["height"] / 2})
        frame = page.frame_locator('[data-slot="pane-frame"][title="/talk"]')
        framed = frame.locator(".prompt-bar__field")
        expect(frame.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()
        hover(readme, framed.locator("textarea"))
        expect(framed).to_have_attribute("data-dropping", "")
        page.keyboard.press("Escape")
        expect(framed).not_to_have_attribute("data-dropping", "")
        page.mouse.up()
        refuse_forged(framed)
        expect(frame.locator(".prompt-bar__chip-name")).to_have_count(0)
        hover(readme, framed.locator("textarea"))
        page.mouse.up()
        expect(frame.locator(".prompt-bar__chip-name")).to_have_text(["README.md"])

        page.goto(f"{BASE}/drop-a")
        expect(page.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()
        expect(chips).to_have_count(0)
        explorer.get_by_role("button", name="README.md").click()
        page.wait_for_url("**/files/drop-a/README.md")
        assert not errors, errors


if __name__ == "__main__":
    test_file_path_drop()
    print("PASS explorer path drops, feedback, cancel, duplicates, removal, quoting, rejection and send")
