"""Editor context consent, preview, removal and send in the real composer."""
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from test_file_path_drop import BASE, CONTEXT, workspace

SELECTION = "한 줄의 선택 영역"
RECEIPT = "r" * 32
CODE = "c" * 32
PATH = "src/hello world.ts"
CONTEXT_ROUTE = "/workspaces/talk/development/code-server/context"
SNAPSHOT = {
    "path": PATH,
    "selection": {"text": SELECTION, "start": {"line": 2, "column": 1},
                  "end": {"line": 2, "column": len(SELECTION) + 1}},
    "diagnostics": [
        {"message": "검토할 경고", "severity": "warning", "position": {"line": 3, "column": 2}},
        {"message": "제외할 오류", "severity": "error", "position": {"line": 4, "column": 1}},
    ],
}


def test_editor_context():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
        errors, requests, prompts = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def http(route):
            request = route.request
            path = urlsplit(request.url).path
            if request.is_navigation_request():
                return route.continue_()
            if "/code-server/context" in path:
                requests.append((request.method, path, request.post_data_json))
                if request.method == "DELETE":
                    return route.fulfill(json={})
                if path.endswith("/preview"):
                    return route.fulfill(json=SNAPSHOT)
                return route.fulfill(json={"code": CODE, "receipt": RECEIPT})
            if path == "/workspaces":
                return route.fulfill(json={"workspaces": [
                    workspace("project"), workspace("talk", conversation_of="project"), workspace("different"),
                ]})
            if path.endswith("/turns"):
                return route.fulfill(json={"turns": [], "context": CONTEXT})
            if path.endswith("/models"):
                return route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                           "lead": [{"tier": "Medium", "agent": "codex"}]})
            return route.fulfill(json={"entries": [], "tasks": [], "requests": [], "agents": {}, "summary": {}})

        def chat(socket):
            session = parse_qs(urlsplit(socket.url).query)["workspace"][0]

            def receive(message):
                message = json.loads(message)
                if "prompt" in message:
                    prompts.append((session, message["prompt"]))
                    socket.send(json.dumps({"type": "prompt_ack", "client_id": message["client_id"], "accepted": True}))

            socket.on_message(receive)

        page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), http)
        page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
        page.goto(f"{BASE}/talk")
        editor = page.get_by_role("textbox", name="메시지 입력")
        context = page.get_by_role("region", name="VS Code 컨텍스트")
        attach = context.get_by_role("button", name="VS Code 컨텍스트 첨부")
        authorize = context.get_by_role("button", name="허용하고 연결 코드 받기")
        remove = context.get_by_role("button", name="VS Code 첨부 제거")
        connect_cancel = context.get_by_role("button", name="편집기 연결 취소")
        preview = context.get_by_role("button", name="미리보기 가져오기")
        draft = "기존 초안"
        expect(page.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()
        editor.fill(draft)

        expect(attach).to_be_visible()
        assert not requests
        attach.click()
        expect(authorize).to_be_visible()
        assert not requests
        authorize.click()
        expect(context.get_by_role("textbox", name="편집기 연결 코드")).to_have_value(CODE)
        assert requests == [("POST", CONTEXT_ROUTE, {})]
        connect_cancel.click()
        expect(attach).to_be_visible()
        assert not prompts
        expect(editor).to_have_value(draft)

        def capture():
            attach.click()
            authorize.click()
            preview.click()
            expect(context.get_by_text(SELECTION, exact=True)).to_be_visible()
            assert requests[-1] == ("POST", CONTEXT_ROUTE + "/preview", {"receipt": RECEIPT})

        capture()
        assert ("DELETE", CONTEXT_ROUTE, {"receipt": RECEIPT}) in requests
        expect(editor).to_have_value(draft)
        expect(context.get_by_role("checkbox", name=re.compile("선택 영역"))).not_to_be_checked()
        remove.click()
        expect(attach).to_be_visible()
        expect(editor).to_have_value(draft)
        assert not prompts

        capture()
        # Moving to another conversation clears the preview, while the original draft survives.
        page.get_by_role("button", name="different", exact=True).click()
        expect(editor).to_have_value("")
        expect(attach).to_be_visible()
        expect(context.get_by_text(SELECTION, exact=True)).to_have_count(0)
        page.goto(f"{BASE}/talk")
        expect(editor).to_have_value(draft)
        expect(attach).to_be_visible()
        assert not prompts

        capture()
        context.get_by_role("checkbox", name=re.compile("선택 영역")).check()
        context.get_by_role("checkbox", name=re.compile("검토할 경고")).check()
        storage = page.evaluate("JSON.stringify([localStorage, sessionStorage])")
        assert all(value not in storage for value in (SELECTION, PATH, CODE, RECEIPT))
        send = page.get_by_role("button", name="메시지 보내기")
        expect(send).to_be_enabled()
        send.click()
        expect(editor).to_have_value("")
        expect(attach).to_be_visible()
        assert prompts == [(
            "talk",
            f'{draft}\n\n@"{PATH}"\n\nVS Code 선택 영역 (2:1–2:{len(SELECTION) + 1})\n> {SELECTION}'
            "\n\nVS Code 진단 (3:2 · 경고)\n> 검토할 경고",
        )]
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    test_editor_context()
    print("PASS editor consent, scoped preview, removal, draft isolation and explicit send")
