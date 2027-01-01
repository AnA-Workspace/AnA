"""Exercise syntax highlighting on real chat and file routes with fixture API data."""
import json
import os
import re
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3217")
SESSION = "syntax-fixture"
SOURCE = '\tconst value = "<&>";  \r\n// second line\n\r\n'
REPLY = 'Inline `const`\n\n```TS\n  const value = "<&>";  \n\n```\n\n```unknown\nconst value = 42;\n```\n\n```\nconst value = 43;\n```'


def test_syntax_highlighting():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        context = browser.new_context(permissions=["clipboard-read", "clipboard-write"], color_scheme="light")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        content, revision = SOURCE, "initial"
        attempts = []

        def api(route):
            nonlocal content, revision
            url = urlparse(route.request.url)
            path = url.path
            if path == f"/threads/{SESSION}/turns":
                route.fulfill(json={"turns": [{"id": 1, "prompt": "Show code", "response": REPLY,
                                              "agent": "opencode", "created_at": "2026-12-17T10:00:00Z"}]})
            elif path.endswith("/files/content"):
                filename = parse_qs(url.query)["path"][0]
                if route.request.method == "PUT":
                    body = route.request.post_data_json
                    attempts.append(body)
                    if body["revision"] != revision:
                        route.fulfill(status=409, json={"detail": "file changed"})
                    else:
                        content, revision = body["content"], "saved"
                        route.fulfill(json={"revision": revision})
                else:
                    fixture = {"notes.unknown": SOURCE, "Dockerfile": "FROM alpine:3\n", "long.ts": "const x = 123;\n" * 4000}
                    route.fulfill(json={"revision": revision, "content": fixture.get(filename, content)})
            else:
                route.fulfill(json={"workspaces": []})

        page.route(re.compile(r"/(?:threads|workspaces|settings|routing|usage|agents)(/|\?|$)"),
                   lambda route: route.continue_() if route.request.is_navigation_request() else api(route))
        page.route_web_socket(re.compile(rf"[?&]workspace={SESSION}"), lambda ws: ws.send(json.dumps({
            "type": "thread_id", "text": SESSION, "running": False,
        })))

        page.goto(f"{WEB}/{SESSION}")
        answer = page.locator("[data-answer-text]")
        blocks = answer.locator("pre code")
        keyword = blocks.first.locator('[data-syntax="keyword"]')
        string = blocks.first.locator('[data-syntax="string"]')
        expect(keyword).to_have_text("const")
        expect(string).to_have_text('"<&>"')
        assert blocks.first.text_content() == '  const value = "<&>";  \n\n'
        selected, raw_range = blocks.first.evaluate("""node => {
            const range = document.createRange();
            range.selectNodeContents(node);
            window.getSelection().removeAllRanges();
            window.getSelection().addRange(range);
            const text = window.getSelection().toString();
            window.getSelection().removeAllRanges();
            return [text, range.toString()];
        }""")
        assert raw_range == '  const value = "<&>";  \n\n'
        assert selected.strip() == 'const value = "<&>";', repr(selected)
        expect(answer.locator("p code [data-syntax]")).to_have_count(0)
        expect(blocks.nth(1).locator("[data-syntax]")).to_have_count(0)
        expect(blocks.nth(2).locator("[data-syntax]")).to_have_count(0)
        expect(keyword).not_to_have_css("color", string.evaluate("node => getComputedStyle(node).color"))
        light = keyword.evaluate("node => getComputedStyle(node).color")
        page.emulate_media(color_scheme="dark")
        expect(keyword).not_to_have_css("color", light)
        page.get_by_role("button", name="응답 복사").click()
        assert page.evaluate("navigator.clipboard.readText()") == REPLY

        file_url = f"{WEB}/files/{SESSION}"
        page.goto(f"{file_url}/example.ts")
        field = page.get_by_role("textbox", name="example.ts 편집")
        expect(field.locator(".syntax-keyword")).to_have_text("const")
        lf = SOURCE.replace("\r\n", "\n")
        expect(page.get_by_role("button", name="저장", exact=True)).to_be_disabled()
        index = lf.index("value")
        field.focus()
        field.press("Control+Home")
        for _ in range(index):
            field.press("ArrowRight")
        for _ in range(5):
            field.press("Shift+ArrowRight")
        page.keyboard.press("Control+c")
        assert page.evaluate("navigator.clipboard.readText()") == "value"
        page.keyboard.insert_text("count")
        expect(field.locator(".cm-line").first).to_have_text(lf.replace("value", "count").splitlines()[0].strip())
        page.keyboard.press("Control+z")
        expect(field.locator(".cm-line").first).to_have_text(lf.splitlines()[0].strip())
        page.keyboard.press("Control+Shift+z")
        expect(field.locator(".cm-line").first).to_have_text(lf.replace("value", "count").splitlines()[0].strip())
        save = page.get_by_role("button", name="저장", exact=True)
        save.click()
        expect(save).to_be_disabled()
        assert attempts[-1] == {"content": SOURCE.replace("value", "count"), "revision": "initial"}
        expect(field.locator(".syntax-string")).to_have_text('"<&>"')

        for filename in ["notes.unknown", "long.ts"]:
            page.goto(f"{file_url}/{filename}")
            plain = page.get_by_role("textbox", name=f"{filename} 편집")
            expect(plain).to_be_visible()
            expect(plain.locator(".cm-line").first).to_contain_text("const")
            if filename == "long.ts":
                expect(plain.locator(".syntax-keyword").first).to_have_text("const")
            else:
                expect(plain.locator('[class*="syntax-"]')).to_have_count(0)

        page.goto(f"{file_url}/Dockerfile")
        expect(page.get_by_role("textbox", name="Dockerfile 편집").locator(".syntax-keyword")).to_have_text("FROM")

        assert not errors, errors


if __name__ == "__main__":
    test_syntax_highlighting()
    print("PASS syntax colors, raw chat copy and selection, editor undo and CRLF save, and fallback")
