"""Codex account settings with a mocked HTTP API.

No API server, real ChatGPT login, database or Docker is used. Run a Next dev
server on port 3274 (`NEXT_PUBLIC_API_URL=http://127.0.0.1:3273 node
node_modules/next/dist/bin/next dev -H 127.0.0.1 -p 3274` in apps/web) and then:

  ANA_E2E_WEB=http://127.0.0.1:3274 \
  ANA_TEST_CHROMIUM=/usr/bin/chromium \
  "$HOME/.cache/ana-reasoning-venv/bin/python" apps/web/tests/browser/test_codex_accounts.py
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3274")
SHOTS = os.environ.get("ANA_TEST_SCREENSHOTS")
AXE = Path(__file__).resolve().parents[2] / "node_modules/axe-core/axe.min.js"
URL = "https://auth.openai.com/codex/device"
CODE = "FAKE-C0DE1"
RAW = "Traceback: /home/fake/.codex/auth.json token=sk-synthetic"


class Server:
    def __init__(self, managed=()):
        self.accounts = [{"id": "host", "label": "서버 기본 로그인", "available": True}]
        self.accounts += [{"id": i, "label": label, "available": True} for i, label in managed]
        self.active = "host"
        self.status = {"status": "pending"}
        self.login = {"verification_url": URL, "user_code": CODE, "expires_in": 900}
        self.fail = {}
        self.calls = []
        self.label = None
        self.count = 0
        self.held = None

    def view(self):
        return {"active_id": self.active, "accounts": self.accounts}

    def called(self, method, prefix):
        return [c for c in self.calls if c[0] == method and c[1].startswith(prefix)]

    def handle(self, route):
        request = route.request
        path, method = urlsplit(request.url).path, request.method
        body = request.post_data_json if request.post_data else None
        self.calls.append((method, path, body))
        failure = self.fail.get((method, path))
        if failure == "offline":
            return route.abort()
        if failure:
            return route.fulfill(status=failure[0], json={"detail": failure[1]})
        if path == "/settings/codex/accounts":
            return route.fulfill(json=self.view())
        if path == "/settings/codex/active":
            self.active = body["id"]
            return route.fulfill(json=self.view())
        if path.startswith("/settings/codex/accounts/") and method == "DELETE":
            self.accounts = [a for a in self.accounts if a["id"] != path.rsplit("/", 1)[1]]
            return route.fulfill(json=self.view())
        if path == "/settings/codex/login":
            self.count += 1
            self.label = body["label"]
            self.status = {"status": "pending"}
            if self.held == "next":
                self.held = route
                return None
            return route.fulfill(json={"login_id": f"login-{self.count}", **self.login})
        if path == "/settings/codex/login/status":
            return route.fulfill(json=self.status)
        if path.startswith("/settings/codex/login/") and method == "DELETE":
            return route.fulfill(status=204)
        if path == "/settings":
            return route.fulfill(json={
                "routing": "", "system_prompt": "보존할 지시", "auth_mode": "pro", "auth_modes": ["pro"],
                "governance_mode": "normal", "governance_modes": ["normal", "yolo"],
                "agents": ["claude", "codex"], "disabled_agents": []})
        if path == "/routing":
            return route.fulfill(json={"lead": [], "workers": {}, "tiers": ["Medium"], "agents": ["codex"],
                                       "efforts": {}, "windows": []})
        if path == "/models":
            return route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"], "lead": []})
        if path == "/workspaces/capabilities":
            return route.fulfill(json={"containers": False, "self_workspace": None})
        if path == "/workspaces":
            return route.fulfill(json={"workspaces": []})
        return route.fulfill(json={"agents": {}, "runs": [], "requests": [], "tasks": [], "turns": []})

    def approve(self):
        self.accounts = self.accounts + [{"id": f"acct-{self.count}", "label": self.label, "available": True}]
        self.status = {"status": "completed"}


def wait_for(page, check, message):
    deadline = time.monotonic() + 10
    while not check():
        assert time.monotonic() < deadline, message
        page.wait_for_timeout(50)


def open_settings(browser, server, width=1280, height=900, scheme="light", routed=True):
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme,
                                  has_touch=width < 768, reduced_motion="reduce",
                                  permissions=["clipboard-read", "clipboard-write"])
    context.add_init_script(f"localStorage.setItem('theme', '{scheme}')")
    page = context.new_page()
    page.errors = []
    page.on("pageerror", lambda error: page.errors.append(str(error)))
    if routed:
        page.route("http://127.0.0.1:3273/**", server.handle)
    page.goto(f"{BASE}/settings")
    open_cli(page)
    return page


def open_cli(page):
    page.get_by_role("tab", name="CLI", exact=True).click()
    expect(page.get_by_role("heading", name="Codex 계정", exact=True)).to_be_visible(timeout=30_000)


def row(page, label):
    return page.get_by_role("list", name="Codex 계정 목록").get_by_role("listitem").filter(has_text=label)


def begin(page, label, button="ChatGPT로 로그인"):
    page.get_by_label("추가할 계정 이름").fill(label)
    page.get_by_role("button", name=button).click()


def check_layout(page, name):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{name}: page overflows"
    section = page.locator("section[aria-labelledby=codex-accounts-title]")
    assert section.evaluate("el => el.scrollWidth <= el.clientWidth"), f"{name}: section overflows"
    page.add_script_tag(path=str(AXE))
    found = page.evaluate(
        "async () => (await axe.run('section[aria-labelledby=codex-accounts-title]')).violations"
        ".filter(v => ['serious', 'critical'].includes(v.impact)).map(v => v.id + ': ' + v.nodes[0].html)")
    assert found == [], f"{name}: {found}"
    if SHOTS:
        section.scroll_into_view_if_needed()
        page.screenshot(path=f"{SHOTS}/{name}.png")


def assert_clean(page):
    assert page.errors == [], page.errors
    storage = page.evaluate("JSON.stringify([{...localStorage}, {...sessionStorage}, document.cookie])")
    for secret in (CODE, "login-", "auth.openai.com"):
        assert secret not in storage, storage
    assert "sk-synthetic" not in page.locator("body").inner_text()
    page.context.close()


def test_full_flow(browser, name, width, height, scheme):
    server = Server()
    page = open_settings(browser, server, width, height, scheme)
    expect(row(page, "서버 기본 로그인")).to_contain_text("사용 중")
    expect(page.get_by_role("button", name="서버 기본 로그인 연결 해제")).to_have_count(0)
    expect(page.get_by_text("이 서버의 모든 프로젝트와 사용자에게 적용됩니다")).to_be_visible()
    expect(page.get_by_role("button", name="ChatGPT로 로그인")).to_be_disabled()

    page.get_by_label("추가할 계정 이름").fill("회사")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="회사 로그인")).to_be_focused()
    expect(page.get_by_label("기기 코드")).to_have_text(CODE)
    link = page.get_by_role("link", name="OpenAI 인증 페이지 열기")
    expect(link).to_have_attribute("href", URL)
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    page.get_by_role("button", name="코드 복사").click()
    expect(page.get_by_text("코드를 복사했습니다").first).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == CODE
    wait_for(page, lambda: server.called("POST", "/settings/codex/login/status"), "no poll")
    check_layout(page, f"{name}-pending")

    server.approve()
    expect(row(page, "회사")).to_be_visible(timeout=10_000)
    expect(page.get_by_text("쓰려면 목록에서 선택하세요.").first).to_be_visible()
    expect(row(page, "서버 기본 로그인")).to_contain_text("사용 중")
    assert not server.called("PUT", "/settings/codex/active"), "login must not switch by itself"
    assert not server.called("DELETE", "/settings/codex/login/"), "completed login was cancelled"
    polls = len(server.called("POST", "/settings/codex/login/status"))
    page.wait_for_timeout(2500)
    assert len(server.called("POST", "/settings/codex/login/status")) == polls, "polling went on"

    begin(page, "개인")
    expect(page.get_by_label("기기 코드")).to_be_visible()
    server.approve()
    expect(row(page, "개인")).to_be_visible(timeout=10_000)

    page.get_by_role("button", name="회사 사용").click()
    expect(row(page, "회사")).to_contain_text("사용 중")
    assert server.called("PUT", "/settings/codex/active")[-1][2] == {"id": "acct-1"}
    expect(page.get_by_role("button", name="회사 연결 해제")).to_have_count(0)
    page.reload()
    open_cli(page)
    expect(row(page, "회사")).to_contain_text("사용 중")
    check_layout(page, f"{name}-accounts")

    remove = page.get_by_role("button", name="개인 연결 해제")
    remove.click()
    dialog = page.get_by_role("alertdialog")
    expect(dialog).to_contain_text("개인 연결을 해제할까요?")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(remove).to_be_focused()
    assert not server.called("DELETE", "/settings/codex/accounts/")
    remove.click()
    dialog.get_by_role("button", name="연결 해제").click()
    expect(row(page, "개인")).to_have_count(0)
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("heading", name="Codex 계정", exact=True)).to_be_focused()
    assert [c[1] for c in server.called("DELETE", "/settings/codex/accounts/")] == ["/settings/codex/accounts/acct-2"]
    assert_clean(page)
    print(f"PASS {name} login, copy, polling, switch, reload, disconnect, layout and axe")


class LocalRoute:
    """The parts of a Playwright route that Server.handle uses, over real HTTP."""

    def __init__(self, handler):
        self.handler = handler
        self.request = self
        self.url, self.method = handler.path, handler.command
        self.post_data = handler.rfile.read(int(handler.headers.get("content-length") or 0))

    @property
    def post_data_json(self):
        return json.loads(self.post_data)

    def fulfill(self, status=200, json=None):
        body = b"" if json is None else dumps(json).encode()
        self.handler.send_response(status)
        self.handler.send_header("access-control-allow-origin", self.handler.headers.get("origin", "*"))
        self.handler.send_header("access-control-allow-methods", "GET, POST, PUT, DELETE")
        self.handler.send_header("access-control-allow-headers", "content-type")
        if status != 204:
            self.handler.send_header("content-length", str(len(body)))
        self.handler.end_headers()
        self.handler.wfile.write(body)


def test_cancel_on_page_exit(browser):
    """Playwright loses keepalive requests sent while a page closes when routing
    is on, so this one answers on the API port instead."""
    server = Server()

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            route = LocalRoute(self)
            return route.fulfill(status=204) if self.command == "OPTIONS" else server.handle(route)

        do_GET = do_POST = do_PUT = do_DELETE = do_OPTIONS = respond

        def log_message(self, *args):
            pass

    listener = ThreadingHTTPServer(("127.0.0.1", 3273), Handler)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    try:
        page = open_settings(browser, server, routed=False)
        for number, leave in enumerate((page.reload, lambda: page.goto(f"{BASE}/secrets")), 1):
            begin(page, "회사")
            expect(page.get_by_label("기기 코드")).to_be_visible()
            leave()
            path = f"/settings/codex/login/login-{number}"
            wait_for(page, lambda: server.called("DELETE", path), f"{path} was not cancelled")
            if number == 1:
                open_cli(page)
                expect(page.get_by_label("기기 코드")).to_have_count(0)
        assert page.errors == [], page.errors
        page.context.close()
    finally:
        listener.shutdown()
        listener.server_close()
    print("PASS reload and navigation away cancel the login")


def test_cancel_and_cleanup(browser):
    server = Server()
    page = open_settings(browser, server)
    cancels = lambda: [c[1].rsplit("/", 1)[1] for c in server.called("DELETE", "/settings/codex/login/")]

    begin(page, "회사")
    page.get_by_role("button", name="로그인 취소").click()
    expect(page.get_by_label("추가할 계정 이름")).to_have_value("회사")
    expect(page.get_by_label("추가할 계정 이름")).to_be_focused()
    wait_for(page, lambda: cancels() == ["login-1"], "cancel not sent")

    # Cancelled while the server is still preparing the code.
    server.held = "next"
    page.get_by_role("button", name="ChatGPT로 로그인").click()
    wait_for(page, lambda: server.held != "next", "login not requested")
    page.get_by_role("button", name="취소", exact=True).click()
    expect(page.get_by_label("추가할 계정 이름")).to_be_focused()
    server.held.fulfill(json={"login_id": "login-2", **server.login})
    wait_for(page, lambda: cancels() == ["login-1", "login-2"], "late login was left running")
    expect(page.get_by_label("기기 코드")).to_have_count(0)

    begin(page, "회사")
    expect(page.get_by_label("기기 코드")).to_be_visible()
    page.get_by_role("tab", name="시스템 프롬프트").click()
    wait_for(page, lambda: cancels()[-1] == "login-3", "leaving the tab did not cancel")
    expect(page.get_by_label("모든 에이전트에 덧붙일 지시")).to_have_value("보존할 지시")

    assert_clean(page)
    print("PASS cancel, cancel before the code, and leaving the tab")


def test_expiry_and_retry(browser):
    server = Server()
    server.login["expires_in"] = 3
    page = open_settings(browser, server)
    begin(page, "회사")
    expect(page.get_by_text("코드가 만료되었습니다")).to_be_visible(timeout=10_000)
    expect(page.get_by_label("추가할 계정 이름")).to_be_focused()
    server.login["expires_in"] = 900
    page.get_by_role("button", name="다시 시도").click()
    expect(page.get_by_label("기기 코드")).to_be_visible()
    server.status = {"status": "expired"}
    expect(page.get_by_text("코드가 만료되었습니다")).to_be_visible(timeout=10_000)
    page.get_by_role("button", name="다시 시도").click()
    expect(page.get_by_label("기기 코드")).to_be_visible()
    server.approve()
    expect(row(page, "회사")).to_be_visible(timeout=10_000)
    assert_clean(page)
    print("PASS expiry by clock and by server, then retry to completion")


def test_errors(browser):
    accounts, login = ("GET", "/settings/codex/accounts"), ("POST", "/settings/codex/login")
    status, active = ("POST", "/settings/codex/login/status"), ("PUT", "/settings/codex/active")
    server = Server([("a", "회사")])
    server.fail[accounts] = (404, "Not Found")
    page = open_settings(browser, server)
    expect(page.get_by_text("Codex 계정을 불러오지 못했습니다")).to_be_visible()
    expect(page.get_by_role("switch")).to_have_count(2)
    server.fail.clear()
    page.get_by_role("button", name="다시 불러오기").click()
    expect(row(page, "회사")).to_be_visible()

    server.fail[login] = (500, RAW)
    begin(page, "개인")
    expect(page.get_by_text("로그인을 시작하지 못했습니다.")).to_be_visible()
    server.fail[login] = (409, "이미 진행 중인 로그인이 있습니다.")
    page.get_by_role("button", name="다시 시도").click()
    expect(page.get_by_text("이미 진행 중인 로그인이 있습니다.")).to_be_visible()
    server.fail.clear()

    server.login["verification_url"] = "https://auth.openai.com.evil.test/device"
    page.get_by_role("button", name="다시 시도").click()
    expect(page.get_by_text("인증 주소가 OpenAI 주소가 아니어서")).to_be_visible()
    expect(page.locator("a[href*='evil.test']")).to_have_count(0)
    wait_for(page, lambda: server.called("DELETE", "/settings/codex/login/"), "untrusted login left running")
    server.login["verification_url"] = URL

    page.get_by_role("button", name="다시 시도").click()
    server.fail[status] = "offline"
    expect(page.get_by_text("서버에 연결할 수 없어 다시 확인하는 중입니다.")).to_be_visible(timeout=10_000)
    server.fail.clear()
    expect(page.get_by_text("인증을 기다리는 중입니다.")).to_be_visible(timeout=10_000)
    server.status = {"status": "failed", "message": RAW}
    expect(page.get_by_text("ChatGPT 인증이 완료되지 않았습니다.")).to_be_visible(timeout=10_000)

    server.fail[active] = (409, "이 계정은 지금 사용할 수 없습니다.")
    page.get_by_role("button", name="회사 사용").click()
    expect(page.get_by_text("이 계정은 지금 사용할 수 없습니다.")).to_be_visible()
    expect(row(page, "서버 기본 로그인")).to_contain_text("사용 중")
    server.fail = {("DELETE", "/settings/codex/accounts/a"): (409, "실행 중인 작업이 이 계정을 쓰고 있습니다.")}
    page.get_by_role("button", name="회사 연결 해제").click()
    dialog = page.get_by_role("alertdialog")
    dialog.get_by_role("button", name="연결 해제").click()
    expect(dialog.get_by_text("실행 중인 작업이 이 계정을 쓰고 있습니다.")).to_be_visible()
    dialog.get_by_role("button", name="취소").click()
    expect(row(page, "회사")).to_be_visible()
    page.get_by_role("tab", name="시스템 프롬프트").click()
    expect(page.get_by_label("모든 에이전트에 덧붙일 지시")).to_have_value("보존할 지시")
    assert ("PUT", "/settings") not in [c[:2] for c in server.calls], "settings were rewritten"
    assert_clean(page)
    print("PASS load, start, polling, switch and disconnect errors without raw output")


def test_auto_selected_first_login(browser):
    server = Server()
    server.accounts[0]["available"] = False
    page = open_settings(browser, server, 390, 844)
    expect(page.get_by_text("새 Codex 실행이 실패할 수 있습니다")).to_be_visible()
    begin(page, "회사")
    expect(page.get_by_label("기기 코드")).to_be_visible()
    server.active = "acct-1"
    server.approve()
    expect(row(page, "회사")).to_contain_text("사용 중", timeout=10_000)
    expect(page.get_by_text("새로 시작하는 Codex 실행부터 이 계정을 씁니다.").first).to_be_visible()
    expect(page.get_by_role("button", name="서버 기본 로그인 사용")).to_be_disabled()
    assert_clean(page)
    print("PASS first login selected by the server when the host has none")


if __name__ == "__main__":
    with sync_playwright() as p:
        chromium = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        test_full_flow(chromium, "desktop-light", 1280, 900, "light")
        test_full_flow(chromium, "mobile-dark", 320, 700, "dark")
        test_full_flow(chromium, "mobile-light", 390, 844, "light")
        test_full_flow(chromium, "desktop-dark", 1280, 900, "dark")
        test_cancel_and_cleanup(chromium)
        test_cancel_on_page_exit(chromium)
        test_expiry_and_retry(chromium)
        test_errors(chromium)
        test_auto_selected_first_login(chromium)
        chromium.close()
