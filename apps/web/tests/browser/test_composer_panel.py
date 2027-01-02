"""Pending requests and the reply quote share one panel tucked behind the prompt bar.

Mocked HTTP/WS APIs against a Next dev server (no live server, DB or Docker):
  ANA_E2E_WEB=http://127.0.0.1:3278 \
  ANA_TEST_CHROMIUM=/usr/bin/chromium \
  python3 apps/web/tests/browser/test_composer_panel.py

Set ANA_TEST_SHOTS to a directory to keep screenshots.
"""
import json
import os
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3278")
SHOTS = os.environ.get("ANA_TEST_SHOTS")
CONTEXT = {"limit": 1000, "recent_tokens": 100, "summary_tokens": 0, "compacted": False}
ANSWER = "Answer to quote."
LONG_ANSWER = "긴 답변 문장입니다. " * 60 + "x" * 300
QUEUE = [{"client_id": "q-1", "text": "첫 번째 대기 요청", "agent": "codex", "started_at": 1},
         {"client_id": "q-2", "text": "두 번째 대기 요청\n둘째 줄", "agent": "codex", "started_at": 2}]
MANY = [{"client_id": f"m-{i}", "text": f"대기 {i} " + ("긴 요청 내용 " * 20 + "y" * 200 if i % 3 == 0 else ""),
         "agent": "codex", "started_at": i} for i in range(20)]

GEOMETRY = """() => {
  const box = el => { const r = el.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height}; };
  const field = document.querySelector('.prompt-bar__field');
  const bar = field.closest('.prompt-bar');
  const panel = document.querySelector('[data-slot=composer-panel]');
  const meter = document.querySelector('button[aria-label^="대화 컨텍스트 예산"]');
  const style = panel && getComputedStyle(panel);
  const hit = r => document.elementFromPoint((r.left + r.right) / 2, r.bottom - 3);
  return {
    field: box(field), fieldRadius: getComputedStyle(field).borderTopLeftRadius,
    fieldBackground: getComputedStyle(field).backgroundColor,
    barZ: Number(getComputedStyle(bar).zIndex), wrapperTop: bar.parentElement.getBoundingClientRect().top,
    meter: meter && box(meter),
    panel: panel && {...box(panel), z: Number(style.zIndex),
      radii: [style.borderTopLeftRadius, style.borderTopRightRadius,
              style.borderBottomRightRadius, style.borderBottomLeftRadius],
      content: box(panel.firstElementChild),
      coveredByPrompt: field.contains(hit(panel.getBoundingClientRect()))},
    overflow: document.documentElement.scrollWidth > innerWidth, viewport: innerHeight,
  };
}"""


def open_chat(browser, context=CONTEXT, answer=ANSWER, **options):
    page = browser.new_context(reduced_motion="reduce", **options).new_page()
    state = {"errors": [], "sent": [], "sockets": [], "offline": False}
    page.on("pageerror", lambda error: state["errors"].append(str(error)))
    page.on("console", lambda msg: state["errors"].append(msg.text) if msg.type == "error" else None)

    def http(route):
        path = urlsplit(route.request.url).path
        if route.request.is_navigation_request():
            route.continue_()
        elif path.endswith("/turns"):
            route.fulfill(json={"context": context, "turns": [
                {"id": 1, "prompt": "Fixture prompt", "response": answer, "agent": "codex",
                 "created_at": "2026-12-17T10:00:00Z", "meta": {"blocks": [{"kind": "text", "text": answer}]}}]})
        elif path.endswith("/models"):
            route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                "lead": [{"tier": "Medium", "agent": "codex"}]})
        else:
            route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {},
                                "paths": ["README.md"], "files": []})

    def chat(socket):
        if state["offline"]:
            socket.close(code=1011, reason="fixture offline")
            return
        session = parse_qs(urlsplit(socket.url).query)["workspace"][0]
        state["sockets"].append(socket)
        socket.on_message(lambda message: state["sent"].append(json.loads(message)))
        socket.send(json.dumps({"type": "thread_id", "text": session, "session_id": session,
                                "is_error": False, "server_now": time.time()}))

    page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), http)
    page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
    page.goto(f"{BASE}/panel?pane=1")
    expect(page.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()
    expect(page.locator("[data-answer-text]")).to_be_visible()
    expect(page.get_by_text("연결 중 · 초안 저장됨")).to_have_count(0)
    return page, state


def queue(state, items):
    state["sockets"][-1].send(json.dumps({"type": "queue", "items": items, "session_id": None, "is_error": False}))


def quote(page):
    page.locator("[data-answer-text] p").evaluate("""el => {
      const range = document.createRange(); range.selectNodeContents(el);
      const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range);
    }""")
    page.get_by_role("button", name="질문하기", exact=True).click()


def shot(page, name):
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png")


def check_panel(page, has_context=True):
    g = page.evaluate(GEOMETRY)
    panel, field = g["panel"], g["field"]
    radius = g["fieldRadius"]
    assert panel["radii"] == [radius, radius, "0px", "0px"] and radius != "0px", g
    assert abs(panel["left"] - field["left"]) < 1 and abs(panel["right"] - field["right"]) < 1, g
    assert panel["bottom"] - field["top"] >= float(radius[:-2]) - 0.5, g
    assert panel["bottom"] < field["bottom"] and panel["z"] < g["barZ"] and panel["coveredByPrompt"], g
    assert panel["content"]["bottom"] <= field["top"] + 0.5, g
    assert not re.search(r"rgba\(.*, 0(\.\d+)?\)|/ 0", g["fieldBackground"]), g
    assert field["bottom"] <= g["viewport"] and not g["overflow"], g
    assert (g["meter"] is not None) == has_context, g
    if has_context:
        assert abs(g["meter"]["bottom"] - panel["top"]) < 1 and g["meter"]["top"] >= 0, g
    return g


def check_empty(page):
    expect(page.locator("[data-slot=composer-panel]")).to_have_count(0)
    g = page.evaluate(GEOMETRY)
    assert abs(g["wrapperTop"] - g["field"]["top"]) < 1, g
    return g


def check_reachable(locator):
    """The control's centre is not covered by the prompt bar or clipped."""
    locator.scroll_into_view_if_needed()
    assert locator.evaluate("""el => { const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
      return el === hit || el.contains(hit); }""")


def test_layout():
    variants = {
        "desktop": {"viewport": {"width": 1200, "height": 850}},
        "mobile": {"viewport": {"width": 375, "height": 667}, "has_touch": True, "is_mobile": True},
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        for device, options in variants.items():
            for scheme in ("light", "dark"):
                name = f"{device}-{scheme}"
                page, state = open_chat(browser, color_scheme=scheme, **options)
                pending = page.get_by_role("region", name="대기 중인 요청")
                preview = page.get_by_role("figure", name="답변 인용")
                empty = check_empty(page)
                shot(page, f"{name}-neither")

                queue(state, QUEUE)
                expect(pending.get_by_role("listitem")).to_have_count(2)
                check_panel(page)
                shot(page, f"{name}-queue")

                quote(page)
                expect(preview).to_be_visible()
                expect(page.locator("[data-slot=composer-panel]")).to_have_count(1)
                check_panel(page)
                assert pending.bounding_box()["y"] + pending.bounding_box()["height"] <= preview.bounding_box()["y"] + 1
                shot(page, f"{name}-both")

                queue(state, [])
                expect(pending).to_have_count(0)
                check_panel(page)
                shot(page, f"{name}-quote")
                check_reachable(preview.get_by_role("button", name="인용 제거"))
                preview.get_by_role("button", name="인용 제거").click()
                assert check_empty(page)["field"] == empty["field"]
                assert not state["errors"], state["errors"]
                page.context.close()

        page, state = open_chat(browser, context=None, **variants["desktop"])
        check_empty(page)
        queue(state, QUEUE)
        quote(page)
        check_panel(page, has_context=False)
        assert not state["errors"], state["errors"]
        browser.close()


def test_crowded_small_screens():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        for width, height in ((320, 568), (667, 375)):
            page, state = open_chat(browser, answer=LONG_ANSWER, has_touch=True, is_mobile=True,
                                    viewport={"width": width, "height": height})
            quote(page)
            queue(state, MANY)
            pending = page.get_by_role("region", name="대기 중인 요청")
            expect(pending.get_by_role("listitem")).to_have_count(20)
            page.get_by_role("textbox", name="메시지 입력").fill("1\n2\n3\n4\n5\n6")
            shot(page, f"crowded-{width}x{height}")
            check_panel(page)
            buttons = pending.get_by_role("button", name="지금 바로 보내기")
            check_reachable(buttons.last)
            check_reachable(buttons.first)
            check_reachable(page.get_by_role("button", name="인용 제거"))
            check_reachable(page.get_by_role("button", name="메시지 보내기"))
            assert not state["errors"], state["errors"]
            page.context.close()
        browser.close()


def test_interactions():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page, state = open_chat(browser, viewport={"width": 1200, "height": 850})
        editor = page.get_by_role("textbox", name="메시지 입력")
        preview = page.get_by_role("figure", name="답변 인용")
        pending = page.get_by_role("region", name="대기 중인 요청")
        sent = lambda kind: [item for item in state["sent"] if item.get("type") == kind]

        queue(state, QUEUE)
        quote(page)
        expect(editor).to_be_focused()

        # Context popover still opens above the panel.
        meter = page.get_by_role("button", name=re.compile("대화 컨텍스트 예산"))
        meter.click()
        popup = page.get_by_role("dialog", name="대화 컨텍스트 예산")
        expect(popup).to_be_visible()
        page.keyboard.press("Escape")
        expect(popup).to_have_count(0)

        # The prompt menu opens over the panel and its rows take the click.
        page.get_by_role("button", name="파일 및 소스 추가").click()
        option = page.get_by_role("option", name="파일 경로 삽입")
        check_reachable(option)
        editor.press("Escape")
        expect(option).to_have_count(0)

        # Priority needs confirmation and names the chosen request.
        second = pending.get_by_role("button", name="지금 바로 보내기").nth(1)
        messages = []
        page.once("dialog", lambda dialog: (messages.append(dialog.message), dialog.dismiss()))
        second.click()
        assert "현재 작업을 중단" in messages[0] and not sent("prioritize")
        page.once("dialog", lambda dialog: dialog.accept())
        second.click()
        page.wait_for_timeout(100)
        assert [item["client_id"] for item in sent("prioritize")] == ["q-2"]

        # Shift+Enter adds a line; Enter sends the quote with the draft.
        editor.fill("질문")
        editor.press("Shift+Enter")
        expect(editor).to_have_value("질문\n")
        check_panel(page)
        editor.fill("질문")
        editor.press("Enter")
        expect(page.get_by_role("button", name="메시지 보내기")).to_be_disabled()
        prompt = [item for item in state["sent"] if item.get("prompt")][-1]
        assert prompt["prompt"] == f"> {ANSWER}\n\n질문", prompt
        state["sockets"][-1].send(json.dumps({"type": "prompt_ack", "client_id": prompt["client_id"], "accepted": True}))
        expect(preview).to_have_count(0)
        expect(editor).to_have_value("")
        expect(pending).to_be_visible()

        # Offline keeps both items but blocks priority; removing a quote still works.
        quote(page)
        state["offline"] = True
        state["sockets"][-1].close(code=1011, reason="fixture disconnect")
        expect(page.get_by_text("연결 중 · 초안 저장됨")).to_be_visible()
        expect(pending.get_by_role("button", name="지금 바로 보내기").first).to_be_disabled()
        check_panel(page)
        preview.get_by_role("button", name="인용 제거").click()
        expect(preview).to_have_count(0)
        expect(editor).to_be_focused()
        expect(pending).to_be_visible()
        assert not state["errors"], state["errors"]
        browser.close()


if __name__ == "__main__":
    for test in (test_layout, test_crowded_small_screens, test_interactions):
        test()
        print(f"PASS {test.__name__}")
