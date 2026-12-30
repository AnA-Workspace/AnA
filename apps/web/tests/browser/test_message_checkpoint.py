"""Exercise chat checkpoint actions against mocked history, socket, and restore."""
import json
import os
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
STORED = "3ce6446958134aec82e43344767ef4ba"
LIVE = "4bfb28773cda4789800330ae95c99a2a"
HUNK = "1" * 64
NEW_FILE = "2" * 64


def test_message_checkpoint():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page(reduced_motion="reduce", viewport={"width": 420, "height": 820})
        restores = []
        sockets = []
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def api(route):
            path = urlsplit(route.request.url).path
            if route.request.resource_type not in {"fetch", "xhr"}:
                route.continue_()
            elif path.endswith("/turns"):
                route.fulfill(json={"turns": [
                    {"id": 1, "prompt": "이전 메시지", "response": "이전 응답", "agent": "codex",
                     "created_at": "2026-12-17T10:00:00Z", "meta": {}},
                    {"id": 2, "prompt": "기록에서 복원된 메시지", "response": "완료", "agent": "codex",
                     "created_at": "2026-12-17T10:01:00Z", "meta": {"checkpoint_id": STORED}},
                ]})
            elif path.endswith("/restore"):
                restores.append((path, route.request.post_data_json))
                if len(restores) == 1:
                    route.fulfill(status=409, json={"detail": "이후 변경과 충돌합니다."})
                else:
                    route.fulfill(json={"restored": 2})
            elif path.endswith(STORED):
                route.fulfill(json={
                    "status": "conflict", "reason": "이후 변경과 충돌합니다.", "omissions": "Git 무시 파일은 제외됩니다.",
                    "changes": [
                        {"id": "3" * 64, "path": "file.txt", "action": "modify", "diff": "", "conflict": "",
                         "truncated": False, "hunks": [
                            {"id": HUNK, "line": 1, "diff": "-agent\n+before\n"},
                            {"id": "4" * 64, "line": 20, "diff": "-second\n+old\n"},
                         ]},
                        {"id": NEW_FILE, "path": "new.txt", "action": "delete", "diff": "-new\n",
                         "truncated": False, "conflict": "", "hunks": []},
                        {"id": "5" * 64, "path": "later.txt", "action": "modify", "diff": "",
                         "truncated": False, "conflict": "이후 변경과 충돌합니다.", "hunks": []},
                    ],
                })
            elif path.endswith(LIVE):
                route.fulfill(json={"status": "pending", "reason": "턴이 아직 끝나지 않았습니다.",
                                    "omissions": "", "changes": []})
            elif path.endswith("/models"):
                route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                    "lead": [{"tier": "Medium", "agent": "codex"}]})
            else:
                route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {}})

        page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), api)
        page.route_web_socket(re.compile(r"/ws/chat\?workspace="), sockets.append)
        page.route("https://**", lambda route: route.abort())
        response = page.goto(f"{BASE}/checkpoint-a?pane=1")
        assert response and response.ok
        actions = page.get_by_role("button", name="코드 복원", exact=True)
        expect(actions).to_have_count(1)
        actions.click()
        dialog = page.get_by_role("dialog", name="이 메시지의 코드 복원")
        expect(dialog).to_be_visible()
        review = dialog.get_by_role("button", name="복원 선택 확인")
        confirm = dialog.get_by_role("button", name="선택한 변경 되돌리기")
        expect(review).to_be_disabled()

        def select():
            dialog.get_by_text("file.txt", exact=True).click()
            expect(dialog.locator("pre").first).to_have_text("-agent\n+before")
            first = dialog.get_by_role("checkbox", name="file.txt 조각 1 되돌리기")
            second = dialog.get_by_role("checkbox", name="file.txt 조각 2 되돌리기")
            whole = dialog.get_by_role("checkbox", name="file.txt 파일 전체 되돌리기")
            first.press("Space")
            whole.check()
            expect(second).to_be_checked()
            expect(second).to_be_disabled()
            whole.uncheck()
            expect(first).not_to_be_checked()
            first.press("Space")
            expect(second).not_to_be_checked()
            dialog.get_by_text("new.txt", exact=True).click()
            dialog.get_by_role("checkbox", name="new.txt 새 파일 삭제").check()
            dialog.get_by_text("later.txt", exact=True).click()
            expect(dialog.get_by_role("checkbox", name="later.txt 파일 전체 되돌리기")).to_be_disabled()
            expect(dialog.get_by_text("파일 1개 전체, 파일 1개의 조각 1개 되돌리기")).to_be_visible()
            review.click()
            expect(first).to_be_disabled()

        select()
        assert restores == []
        dialog.get_by_role("button", name="선택 수정").click()
        expect(dialog.get_by_role("checkbox", name="file.txt 조각 1 되돌리기")).to_be_enabled()
        review.click()
        assert restores == []
        confirm.click()
        expect(dialog.get_by_role("alert")).to_have_text("이후 변경과 충돌합니다.")
        dialog.get_by_role("button", name="다시 확인").click()
        expect(review).to_be_disabled()
        select()
        confirm.click()
        expect(dialog.get_by_text("파일 2개를 복원했습니다.")).to_be_visible()
        assert restores == [
            (f"/threads/checkpoint-a/checkpoints/{STORED}/restore", {"confirmed": True, "undo": [HUNK, NEW_FILE]}),
        ] * 2
        dialog.get_by_role("button", name="닫기").click()
        expect(dialog).to_have_count(0)

        sockets[-1].send(json.dumps({"type": "prompt", "text": "실시간 메시지", "agent": "codex",
                                     "checkpoint_id": LIVE}))
        expect(actions).to_have_count(2)
        actions.last.click()
        expect(dialog.get_by_text("턴이 아직 끝나지 않았습니다.")).to_be_visible()
        expect(review).to_have_count(0)
        assert errors == []
        browser.close()
