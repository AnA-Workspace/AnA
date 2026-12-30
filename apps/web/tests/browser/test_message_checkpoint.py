"""Exercise chat checkpoint actions against mocked history, socket, and restore."""
import json
import os
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
STORED = "3ce6446958134aec82e43344767ef4ba"
LIVE = "4bfb28773cda4789800330ae95c99a2a"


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
            if route.request.is_navigation_request():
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
                route.fulfill(json={"restored": 1})
            elif path.endswith(STORED):
                route.fulfill(json={
                    "status": "ready", "reason": "", "omissions": "Git 무시 파일은 제외됩니다.",
                    "changes": [{"path": "file.txt", "action": "modify", "diff": "-agent\n+before\n",
                                 "truncated": False}],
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
        page.goto(f"{BASE}/checkpoint-a?pane=1")
        actions = page.get_by_role("button", name="코드 복원", exact=True)
        expect(actions).to_have_count(1)
        actions.click()
        dialog = page.get_by_role("dialog", name="이 메시지의 코드 복원")
        expect(dialog).to_be_visible()
        dialog.get_by_text("file.txt").click()
        expect(dialog.locator("pre")).to_have_text("-agent\n+before")
        assert restores == []
        dialog.get_by_role("button", name="전체 파일 변경 복원").click()
        expect(dialog.get_by_text("파일 1개를 복원했습니다.")).to_be_visible()
        assert restores == [(f"/threads/checkpoint-a/checkpoints/{STORED}/restore", {"confirmed": True})]
        dialog.get_by_role("button", name="닫기").click()
        expect(dialog).to_have_count(0)

        sockets[-1].send(json.dumps({"type": "prompt", "text": "실시간 메시지", "agent": "codex",
                                     "checkpoint_id": LIVE}))
        expect(actions).to_have_count(2)
        actions.last.click()
        expect(dialog.get_by_text("턴이 아직 끝나지 않았습니다.")).to_be_visible()
        expect(dialog.get_by_role("button", name="전체 파일 변경 복원")).to_have_count(0)
        assert errors == []
        browser.close()
