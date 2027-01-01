"""Sidebar usage and the chat's live model name, with mocked HTTP and WebSocket APIs.

Needs AppShell to pass its former UsageBar props as SessionSidebar's `usage`
and remove the old bottom UsageBar. Before shell integration, use a disposable
copy of apps/web with only that wiring applied. HTTP and chat WebSocket calls
are mocked; no API server, provider, database or Docker is used.

Run with an existing Python Playwright environment and Chromium:
ANA_TEST_CHROMIUM=/usr/bin/chromium python tests/browser/test_sidebar_usage_model.py
ANA_E2E_WEB overrides port 3222; ANA_TEST_SCREENSHOTS saves visual evidence.
"""
import json
import os
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3222")
SHOTS = os.environ.get("ANA_TEST_SCREENSHOTS")
LONG_MODEL = "provider/an-extremely-long-model-name-that-cannot-fit-on-a-phone-2027-01-01"
LOADING = object()


def workspace(name):
    return {"id": name, "name": name, "path": f"/tmp/{name}", "last_used_at": "2026-12-17T10:00:00Z",
            "last_turn_at": None, "turn_count": 0, "last_agent": None, "total_tokens": 0,
            "container_enabled": False, "container_image": None, "container_ports": [], "system_prompt": "",
            "archived": False, "icon": "", "parent_id": None, "branch": "", "base_branch": ""}


def window(key, label, used, **extra):
    return {"key": key, "label": label, "tokens": 0, "budget": 0, "unit": "tokens", "usd": 0,
            "utilization": used, "resets_at": 1798900000, "source": "reported", **extra}


def account(**extra):
    return {"runs": 0, "tokens": 0, "usd": None, "budget": {"tokens": None, "usd": None},
            "blocked_reason": None, **extra}


USAGE = {
    "claude": {"windows": [window("five_hour", "5시간", .42), window("week", "주간", .81)]},
    "tapie": {"windows": [window("month", "월간", .25, unit="usd", usd=12.5, budget=50)]},
    "opencode": {"windows": []},
}
REPORT = {"agents": {
    "claude": account(runs=3, tokens=1_200_000, usd=4.5, budget={"tokens": 2_000_000, "usd": 10}),
    "codex": account(runs=1, tokens=840, blocked_reason="월 예산 초과"),
}, "runs": [], "period": "2027-01", "starts_at": 0, "resets_at": 0, "tracking_since": 0}


def open_page(browser, width, height, scheme="light", usage=USAGE, projects=30):
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme,
                                  has_touch=width < 768, reduced_motion="reduce")
    context.add_init_script(f"localStorage.setItem('theme', '{scheme}')")
    page = context.new_page()
    state = {"errors": [], "calls": [], "sockets": {}, "usage": usage, "held_usage": []}
    page.on("pageerror", lambda error: state["errors"].append(str(error)))

    def http(route):
        if route.request.is_navigation_request():
            return route.continue_()
        path = urlsplit(route.request.url).path
        state["calls"].append((route.request.method, path))
        if path.endswith("/workspaces"):
            route.fulfill(json={"workspaces": [workspace(f"project-{n}") for n in range(projects)]})
        elif path.endswith("/usage/sync"):
            route.fulfill(json={"synced": [{"agent": "claude", "refreshed": True}]})
        elif path.endswith("/usage/report"):
            route.fulfill(json=REPORT)
        elif path.endswith("/usage"):
            if state["usage"] is LOADING:
                state["held_usage"].append(route)
            elif state["usage"] is None:
                route.fulfill(status=503, json={"detail": "down"})
            else:
                route.fulfill(json={"agents": state["usage"]})
        elif path.endswith("/models"):
            route.fulfill(json={"agents": ["claude", "codex"], "tiers": ["Medium"],
                                "lead": [{"tier": "Medium", "agent": "codex", "model": None, "effort": None}]})
        elif path.endswith("/files"):
            route.fulfill(json={"entries": [], "git": False, "branch": None,
                                "summary": {"staged": 0, "modified": 0, "untracked": 0, "conflicts": 0}})
        else:
            route.fulfill(json={"turns": [], "tasks": [], "requests": [], "agents": []})

    def chat(socket):
        session = parse_qs(urlsplit(socket.url).query)["workspace"][0]
        state["sockets"][session] = socket
        socket.send(json.dumps({"type": "thread_id", "text": session, "running": False}))

    page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), http)
    page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
    page.goto(f"{BASE}/project-0")
    expect(page.get_by_role("textbox", name="메시지 입력")).to_be_visible()
    # SSR already exposes the composer before hydration opens its socket.
    deadline = time.monotonic() + 10
    while "project-0" not in state["sockets"] and time.monotonic() < deadline:
        page.wait_for_timeout(25)
    assert "project-0" in state["sockets"], "chat socket did not connect"
    expect(page.get_by_text("연결 끊김", exact=True)).to_have_count(0)
    return page, state


def shot(page, name):
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png")


def toggle_sidebar(page):
    page.get_by_role("button", name="프로젝트 목록 열기 또는 닫기").click()


def check_model(page, state, name):
    def send(session, **frame):
        state["sockets"][session].send(json.dumps(frame))

    model = page.get_by_role("button", name=re.compile("^현재 모델"))
    field = page.locator(".prompt-bar__field")
    expect(model).to_have_count(0)
    send("project-0", type="prompt", text="Hello", agent="codex", client_id="one")
    expect(page.get_by_text("Hello", exact=True)).to_be_visible()
    before = field.bounding_box()
    send("project-0", type="route", agent="codex", text="Medium 단계")
    expect(model).to_have_text("Codex")
    send("project-0", type="model", agent="codex", text=LONG_MODEL)
    expect(model).to_have_text(LONG_MODEL)
    expect(model).to_have_attribute("aria-label", f"현재 모델 {LONG_MODEL} · 자동 선택: Medium 단계")
    assert field.bounding_box() == before, "the composer must not move when a route arrives"

    box = model.bounding_box()
    status = page.locator(".conversation-column > [role=status]").bounding_box()
    size = page.viewport_size
    assert box["y"] >= status["y"] + status["height"] >= before["y"] + before["height"], (box, status, before)
    assert abs(box["x"] + box["width"] - before["x"] - before["width"]) <= 24, (box, before)
    assert box["y"] + box["height"] <= size["height"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator("header").get_by_text(LONG_MODEL)).to_have_count(0)
    model.focus()
    expect(page.locator("[data-slot=tooltip-content]")).to_contain_text("자동 선택: Medium 단계")
    shot(page, f"{name}-model")
    model.blur()

    # A failed-over turn names the CLI that took over, and the reply keeps its own label.
    send("project-0", type="text", agent="codex", text="Answer")
    expect(page.locator("[data-answer-message]").locator("..").get_by_text(LONG_MODEL, exact=True)).to_be_visible()
    send("project-0", type="route", agent="claude", text="한도 초과")
    expect(model).to_have_text("Claude Code")
    send("project-0", type="result", agent="claude", duration_ms=1000, total_cost_usd=1.25, total_tokens=3400)
    send("project-0", type="error", agent="opencode", text="호출 실패 테스트")

    send("project-0", type="subagent", task={"id": "native:review", "title": "코드 확인", "agent": "codex",
         "status": "running", "read_only": True, "revision": 1,
         "progress": {"phase": "running", "sequence": 1, "attempt": 1}})
    relay = page.get_by_role("button", name="실행 중인 위임 작업 1개")
    relay.focus()
    expect(relay).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_role("radiogroup", name="위임 작업")).to_be_visible()
    page.keyboard.press("Escape")
    expect(relay).to_have_attribute("aria-expanded", "false")
    model.focus()
    expect(model).to_have_text("Claude Code")


def check_usage(page, state, name):
    mobile = page.viewport_size["width"] < 768
    if mobile:
        toggle_sidebar(page)
    sidebar = page.locator("[data-slot=sidebar][data-mobile=true], [data-slot=sidebar-inner]").first
    footer = sidebar.locator("[data-slot=sidebar-footer]")
    usage = footer.get_by_role("region", name="사용량", exact=True)
    expect(page.get_by_role("region", name="사용량", exact=True)).to_have_count(1)
    toggle = usage.get_by_role("button", name=re.compile("^사용량 한도 81%"))
    expect(toggle).to_contain_text("$1.25 · 3.4K tok")
    details = usage.get_by_role("group", name="사용량 상세")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(details).to_have_count(0)
    if mobile:
        page.wait_for_timeout(300)
        assert toggle.bounding_box()["height"] >= 44
    shot(page, f"{name}-closed")

    closed = toggle.bounding_box()
    toggle.focus()
    page.keyboard.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    for text in ("Claude Code", "5시간 42%", "주간 81%", "$12.50 / $50", "한도 정보 없음", "이번 달 집계",
                 "Claude Code 1.2M tok · $4.50 / 2.0M tok · $10", "Codex 840 tok · 미확인 · 월 예산 초과",
                 "직전 호출 실패: 호출 실패 테스트"):
        expect(details).to_contain_text(text)
    expect(details.get_by_text(re.compile("^초기화"))).to_have_count(3)
    expect(details.get_by_role("progressbar")).to_have_count(3)
    assert abs(toggle.bounding_box()["y"] - closed["y"]) <= 1, "the toggle stays under the pointer"

    projects = sidebar.locator("[data-slot=sidebar-content]")
    listed = projects.bounding_box()
    assert listed["height"] >= 120, listed
    assert listed["y"] + listed["height"] <= footer.bounding_box()["y"] + 1
    assert projects.evaluate("el => el.scrollHeight > el.clientHeight")
    assert details.evaluate("el => el.scrollWidth <= el.clientWidth")
    bottom = usage.bounding_box()
    assert bottom["y"] + bottom["height"] <= page.viewport_size["height"]
    shot(page, f"{name}-open")
    details.focus()
    page.keyboard.press("End")
    page.wait_for_function("el => el.scrollTop >= el.scrollHeight - el.clientHeight - 1",
                           arg=details.element_handle())
    shot(page, f"{name}-monthly")

    sync = usage.get_by_role("button", name="사용량 즉시 동기화")
    sync.focus()
    expect(page.locator("[data-slot=tooltip-content]")).to_contain_text("각 CLI 계정의 한도 API")
    page.keyboard.press("Enter")
    expect(page.get_by_text("사용량 동기화됨", exact=True).first).to_be_visible()
    assert any(method == "POST" and path.endswith("/usage/sync") for method, path in state["calls"])
    toggle.click()
    expect(details).to_have_count(0)


def test_sidebar_usage_and_model():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        for name, width, height, scheme in (
            ("desktop-light", 1440, 900, "light"), ("desktop-dark", 1280, 720, "dark"),
            ("mobile-light", 390, 844, "light"), ("mobile-dark", 320, 640, "dark"),
        ):
            page, state = open_page(browser, width, height, scheme)
            check_model(page, state, name)
            check_usage(page, state, name)
            assert state["errors"] == [], state["errors"]
            page.context.close()
            print(f"PASS {name}")


def test_switch_collapse_and_empty_states():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page, state = open_page(browser, 1280, 800, projects=3)
        model = page.get_by_role("button", name=re.compile("^현재 모델"))
        state["sockets"]["project-0"].send(json.dumps({"type": "route", "agent": "claude", "text": "이유"}))
        expect(model).to_have_text("Claude Code")
        state["sockets"]["project-0"].send(json.dumps({"type": "result", "agent": "claude", "total_tokens": 3400,
                                                     "total_cost_usd": 1.25}))
        usage = page.get_by_role("region", name="사용량", exact=True)
        expect(usage).to_contain_text("$1.25 · 3.4K tok")
        page.get_by_role("button", name="project-1", exact=True).click()
        expect(page).to_have_url(re.compile("/project-1$"))
        expect(model).to_have_count(0)
        expect(usage).not_to_contain_text("3.4K tok")
        page.keyboard.press("Control+b")
        expect(usage).not_to_be_in_viewport()
        page.keyboard.press("Control+b")
        expect(usage).to_be_in_viewport()
        page.context.close()

        page, state = open_page(browser, 1280, 800, usage=LOADING, projects=3)
        usage = page.get_by_role("region", name="사용량", exact=True)
        usage.get_by_role("button", name="사용량", exact=True).click()
        expect(usage.get_by_text("사용량을 불러오는 중…", exact=True)).to_be_visible()
        state["usage"] = {}
        for request in state["held_usage"]:
            request.fulfill(json={"agents": {}})
        expect(usage.get_by_text("아직 집계된 사용량이 없습니다", exact=True)).to_be_visible()
        page.context.close()

        for response, text in (({}, "아직 집계된 사용량이 없습니다"), (None, "사용량을 불러오지 못했습니다")):
            page, _ = open_page(browser, 1280, 800, usage=response, projects=3)
            usage = page.get_by_role("region", name="사용량", exact=True)
            usage.get_by_role("button", name="사용량", exact=True).click()
            expect(usage.get_by_text(text, exact=True)).to_be_visible()
            page.context.close()
        print("PASS session switch, collapsed sidebar keyboard shortcut, loading, empty and failed usage")


if __name__ == "__main__":
    test_sidebar_usage_and_model()
    test_switch_collapse_and_empty_states()
