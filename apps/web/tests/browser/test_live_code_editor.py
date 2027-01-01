"""Real CodeMirror input on the file route; every application API is mocked.

ANA_E2E_WEB defaults to isolated port 3217. ANA_EDITOR_EVIDENCE optionally
writes timestamped screenshots and observations outside the source tree.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3217")
WORKSPACE = "live-editor"
EVIDENCE = os.environ.get("ANA_EDITOR_EVIDENCE")


def record(page, name, observations):
    if EVIDENCE:
        root = Path(EVIDENCE)
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        page.screenshot(path=str(root / f"{stamp}-{name}.png"))
        (root / f"{stamp}-{name}.json").write_text(json.dumps(observations, ensure_ascii=False, indent=2))
    print(f"PASS {name}: {json.dumps(observations, ensure_ascii=False)}")


@contextmanager
def editor_page(files):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page(viewport={"width": 1150, "height": 850}, reduced_motion="reduce")
        errors, writes = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def api(route):
            path = urlsplit(route.request.url).path
            if route.request.is_navigation_request():
                route.continue_()
            elif path.endswith("/files/content"):
                name = parse_qs(urlsplit(route.request.url).query)["path"][0]
                if route.request.method == "PUT":
                    writes.append(route.request.post_data_json)
                    files[name] = writes[-1]["content"]
                route.fulfill(json={"content": files[name], "revision": "fixture-r1"})
            else:
                route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {}})

        page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), api)
        # Refuse any accidental connection to an application websocket.
        page.route_web_socket(re.compile(r"/ws/"), lambda socket: socket.close())
        try:
            yield page, writes
            assert not errors, errors
        finally:
            browser.close()


def open_file(page, name, language):
    page.goto(f"{WEB}/files/{WORKSPACE}/{name}")
    if name.endswith(".md"):
        page.get_by_role("button", name="편집", exact=True).click()
    code = page.get_by_role("textbox", name=f"{name} 편집", exact=True)
    expect(code).to_be_visible()
    expect(page.get_by_role("group", name="편집기 도구")).to_contain_text(language)
    expect(page.get_by_role("group", name="편집기 도구")).not_to_contain_text("불러오는 중")
    return code


def choose_completion(page, label, keyboard=False):
    option = page.get_by_role("option").filter(has=page.locator(".cm-completionLabel", has_text=re.compile(f"^{re.escape(label)}$"))).first
    expect(option).to_be_visible()
    if keyboard:
        # CodeMirror guards against accidental acceptance for 75ms after opening.
        page.wait_for_timeout(100)
        expect(option).to_have_attribute("aria-selected", "true")
        page.keyboard.press("Tab")
    else:
        option.click()


def command(page, code, label):
    code.press("F1")
    dialog = page.get_by_role("dialog", name="편집기 명령", exact=True)
    expect(dialog).to_be_visible()
    dialog.get_by_role("combobox").fill(label)
    dialog.get_by_role("option", name=re.compile(f"^{re.escape(label)}")).click()
    expect(dialog).to_be_hidden()


def test_live_highlighting_and_completion():
    with editor_page({"example.ts": "const disk = 1;"}) as (page, writes):
        code = open_file(page, "example.ts", "TypeScript")
        code.fill("")
        # Keyboard events drive parsing and automatic completion, without reload.
        code.press_sequentially('const typedValue = "green";', delay=30)
        expect(code.locator(".syntax-keyword")).to_have_text("const")
        expect(code.locator(".syntax-string")).to_have_text('"green"')
        colors = code.locator(".syntax-string").evaluate("el => ({string: getComputedStyle(el).color, text: getComputedStyle(el.parentElement).color})")
        assert colors["string"] != colors["text"], colors
        record(page, "typed-string", {"colors": colors, "source": code.inner_text()})
        code.press("Control+/")
        expect(code.locator(".syntax-comment")).to_have_text('// const typedValue = "green";')
        expect(code.locator(".syntax-string")).to_have_count(0)
        record(page, "typed-highlight", {"colors": colors, "afterCommentToggle": code.inner_text()})

        code.fill("const localWidget = 7;\n")
        code.press("Control+End")
        code.press_sequentially("loc", delay=60)
        # This menu must open automatically, without Ctrl+Space.
        choose_completion(page, "localWidget")
        expect(code.locator(".cm-line")).to_have_text(["const localWidget = 7;", "localWidget"])

        code.fill("const person = { name: 'Ana', greet() {} };\nperson.")
        code.press("Control+End")
        code.press("Control+Space")
        choose_completion(page, "greet")
        expect(code).to_contain_text("person.greet")

        code.fill("const values: string[] = [];\nvalues.ma")
        code.press("Control+End")
        code.press("Control+Space")
        expect(page.get_by_role("option").filter(has_text="map").first).to_be_visible()
        record(page, "member-menu", {"typed": "values.ma", "expected": "map"})
        choose_completion(page, "map", keyboard=True)
        expect(code).to_contain_text("values.map")

        code.fill("for")
        code.press("Control+End")
        code.press("Control+Space")
        choose_completion(page, "for")
        expect(code).to_contain_text("for (let")
        expect(code).to_contain_text("; index++)")
        record(page, "accepted-completions", {"automaticLocal": "localWidget", "objectMember": "person.greet", "typedMember": "values.map", "snippet": code.inner_text()})
        assert not writes


def test_language_modes():
    files = {
        "plain.js": "const value = 1;", "view.jsx": 'export const View = () => <div id="root">Hi</div>;',
        "view.tsx": 'interface Props { name: string }; export const View = (p: Props) => <div>{p.name}</div>;',
        "example.py": "def greet(name):\n    return name\n", "index.html": '<div id="root">Hi</div>',
        "site.css": ".root { color: red; }", "data.json": '{"ready": true}',
        "README.md": "# Editor\n\nHello", "main.rs": 'fn main() { let value = "ok"; }', "notes.unrecognized": "alphaWord\n",
    }
    with editor_page(files) as (page, writes):
        for name, mode, token in [
            ("plain.js", "JavaScript", "const"), ("view.jsx", "JSX", "export"), ("view.tsx", "TSX", "interface"),
            ("example.py", "Python", "def"), ("index.html", "HTML", "div"), ("site.css", "CSS", "color"),
            ("data.json", "JSON", "true"), ("README.md", "Markdown", "Editor"), ("main.rs", "Rust", "fn"),
        ]:
            code = open_file(page, name, mode)
            expect(code.locator('[class*="syntax-"]', has_text=token).first).to_be_visible()

        code = open_file(page, "example.py", "Python")
        code.fill("local_value = []\n")
        code.press("Control+End")
        code.press_sequentially("loc", delay=60)
        choose_completion(page, "local_value")
        code.press_sequentially(".", delay=60)
        choose_completion(page, "append")
        expect(code).to_contain_text("local_value.append")
        code.fill("def")
        code.press("Control+End")
        code.press("Control+Space")
        choose_completion(page, "def")
        expect(code).to_contain_text("def name(params):")

        code = open_file(page, "index.html", "HTML")
        code.fill("<di")
        code.press("Control+End")
        code.press("Control+Space")
        choose_completion(page, "div")
        expect(code).to_have_text("<div")
        code = open_file(page, "site.css", "CSS")
        code.fill(".root { col")
        code.press("Control+End")
        code.press("Control+Space")
        choose_completion(page, "color")
        expect(code).to_contain_text("color")
        code = open_file(page, "data.json", "JSON")
        code.fill('{"ready": ')
        code.press("Control+End")
        code.press("Control+Space")
        choose_completion(page, "true")
        expect(code).to_have_text('{"ready": true')
        code = open_file(page, "README.md", "Markdown")
        code.fill("link")
        code.press("Control+End")
        expect(page.get_by_role("listbox", name="자동완성")).to_have_count(0)
        code.press("Control+Space")
        choose_completion(page, "link")
        expect(code).to_have_text("[text](url)")
        code = open_file(page, "notes.unrecognized", "일반 텍스트")
        code.press("Control+End")
        code.press_sequentially("alp", delay=60)
        expect(page.get_by_role("listbox", name="자동완성")).to_have_count(0)
        code.press("Control+Space")
        choose_completion(page, "alphaWord")
        expect(code.locator(".cm-line")).to_have_text(["alphaWord", "alphaWord"])
        record(page, "language-modes", {"highlighted": list(files)[:-1], "accepted": ["Python local/member/snippet", "HTML tag", "CSS property", "JSON empty value", "Markdown link snippet", "plain text Ctrl+Space"]})
        assert not writes


def test_commands_diagnostics_and_accessibility():
    files = {"example.ts": "function greet(name: string) {\n  return name;\n}\nconst item = 1;\nconst other = item;", "data.json": '{"broken": }'}
    with editor_page(files) as (page, writes):
        code = open_file(page, "example.ts", "TypeScript")
        code.press("Control+Home")
        code.press("Control+Shift+o")
        dialog = page.get_by_role("dialog", name="기호로 이동", exact=True)
        expect(dialog.get_by_role("option", name=re.compile("greet"))).to_be_visible()
        dialog.get_by_role("option", name=re.compile("item")).click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("group", name="편집기 도구")).to_contain_text("4줄")

        command(page, code, "줄로 이동")
        line = page.get_by_role("textbox", name="이동할 줄")
        line.fill("2")
        line.press("Enter")
        expect(page.get_by_role("group", name="편집기 도구")).to_contain_text("2줄")
        command(page, code, "모두 접기")
        expect(page.locator(".cm-foldPlaceholder")).to_be_visible()
        command(page, code, "모두 펼치기")
        expect(page.locator(".cm-foldPlaceholder")).to_have_count(0)

        code.press("Control+h")
        page.get_by_role("textbox", name="찾기", exact=True).fill("item")
        page.get_by_role("textbox", name="바꾸기", exact=True).fill("entry")
        page.get_by_role("button", name="모두 바꾸기", exact=True).click()
        code.press("Escape")
        expect(code).to_contain_text("const entry = 1;")
        expect(code).to_contain_text("const other = entry;")
        code.press("Control+z")
        expect(code).to_contain_text("const item = 1;")

        code.fill("same same")
        code.press("Control+Home")
        code.press("Control+d")
        code.press("Control+d")
        expect(page.get_by_role("group", name="편집기 도구")).to_contain_text("커서 2개")
        page.keyboard.insert_text("changed")
        expect(code).to_have_text("changed changed")

        code.fill("")
        code.press_sequentially("(")
        expect(code).to_have_text("()")
        expect(code.locator(".cm-matchingBracket")).to_have_count(2)
        code.fill("function block() {")
        code.press("Control+End")
        code.press("Enter")
        code.press_sequentially("x")
        expect(code.locator(".cm-line").nth(1)).to_have_text(re.compile("^  x$"))
        code.press("Escape")
        expect(page.get_by_role("listbox", name="자동완성")).to_have_count(0)
        code.press("Escape")
        code.press("Tab")
        expect(code).not_to_be_focused()

        code = open_file(page, "data.json", "JSON")
        expect(page.get_by_role("button", name="문제 1개", exact=True)).to_be_visible()
        page.get_by_role("button", name="문제 1개", exact=True).click()
        expect(page.locator(".cm-panel-lint")).to_contain_text("JSON 형식이 올바르지 않습니다")
        code.fill('{"fixed": true}')
        expect(page.get_by_role("button", name="문제 0개", exact=True)).to_be_visible()
        record(page, "commands-and-diagnostics", {"checked": ["F1", "symbols", "goto line", "fold/unfold", "replace/undo", "multicursor insertion", "brackets", "autoindent", "Escape then Tab", "JSON diagnostics refresh"]})
        assert not writes


def test_syntax_diagnostics():
    cases = [
        ("example.ts", "TypeScript", "const broken = ;", "const valid: number = 1;"),
        ("example.py", "Python", "def broken(:\n    pass", "def valid():\n    pass"),
        ("index.html", "HTML", "<div></span>", "<div></div>"),
        ("site.css", "CSS", ".root { color red; }", ".root { color: red; }"),
    ]
    with editor_page({name: broken for name, _, broken, _ in cases}) as (page, writes):
        for name, language, _, valid in cases:
            code = open_file(page, name, language)
            expect(page.get_by_role("button", name=re.compile(r"^문제 [1-9][0-9]*개$"))).to_be_visible()
            code.fill(valid)
            expect(page.get_by_role("button", name="문제 0개", exact=True)).to_be_visible()
        record(page, "syntax-diagnostics", {"warnedAndCleared": [case[1] for case in cases]})
        assert not writes


def test_themes_narrow_and_composition():
    with editor_page({"example.ts": "const value = 1;"}) as (page, writes):
        code = open_file(page, "example.ts", "TypeScript")
        colors = []
        for theme in ["light", "dark"]:
            page.evaluate("theme => { document.documentElement.classList.remove('light', 'dark'); document.documentElement.classList.add(theme) }", theme)
            colors.append(code.locator(".syntax-keyword").evaluate("el => getComputedStyle(el).color"))
        assert colors[0] != colors[1], colors
        page.set_viewport_size({"width": 390, "height": 844})
        code.fill("")
        code.focus()
        # Browser composition events + text input check that menu/shortcuts do not
        # replace a composing Korean syllable. OS candidate windows need manual QA.
        code.dispatch_event("compositionstart", {"data": ""})
        page.keyboard.insert_text("한글")
        code.dispatch_event("compositionend", {"data": "한글"})
        expect(code).to_have_text("한글")
        code.press("Control+s")
        expect(page.get_by_role("button", name="저장", exact=True)).to_be_disabled()
        assert writes == [{"content": "한글", "revision": "fixture-r1"}]
        tools = page.get_by_role("group", name="편집기 도구")
        bounds = tools.bounding_box()
        assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 391, bounds
        page.get_by_role("button", name="명령", exact=True).click()
        dialog = page.get_by_role("dialog", name="편집기 명령", exact=True)
        expect(dialog.get_by_role("combobox")).to_be_focused()
        record(page, "narrow-dark", {"keywordColors": colors, "toolbarBounds": bounds, "compositionSaved": writes[0]["content"]})
        dialog.get_by_role("combobox").press("Escape")
        expect(code).to_be_focused()


if __name__ == "__main__":
    test_live_highlighting_and_completion()
    test_language_modes()
    test_commands_diagnostics_and_accessibility()
    test_syntax_diagnostics()
    test_themes_narrow_and_composition()
