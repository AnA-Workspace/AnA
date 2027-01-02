"""Render HTML in a real markdown file preview, and check chat still shows it as text."""
import base64
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3275")
WORKSPACE = "markdown-html"
SHOTS = os.environ.get("ANA_E2E_SHOTS")
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jLmQAAAAASUVORK5CYII=")

README = """<h1 align="center">Centered title</h1>

<p align="center">
  <img src="./assets/logo.png" alt="Logo" width="120" height="60">
  <br>
  <a href="https://example.com/docs" title="Docs">Documentation</a>
</p>

<div align="center">

**Bold inside a div** and ~~gone~~

</div>

[Jump](#inside-details) and a note[^1].

<details>
<summary>More <b>details</b></summary>

### Inside details

- [x] done
- [ ] todo

```ts
const html = "<b>literal</b>";
```

</details>

Press <kbd>Ctrl</kbd>, H<sub>2</sub>O, x<sup>2</sup>, one<br>two, `<b>inline</b>`.

<table>
  <thead><tr><th colspan="2" align="center">Wide</th></tr></thead>
  <tbody>
    <tr><td rowspan="2" valign="middle">Tall</td><td>A</td></tr>
    <tr><td align="right">B</td></tr>
  </tbody>
</table>

<table valign="middle">
  <thead valign="bottom">
    <tr><th>Header bottom</th><th valign="top">Header top</th><th>one<br>two<br>three<br>four</th></tr>
  </thead>
  <tbody valign="bottom">
    <tr><td>Group bottom</td><td valign="top">Cell top</td><td>one<br>two<br>three<br>four</td></tr>
    <tr valign="middle"><td>Row middle</td><td valign="bottom">Cell bottom</td><td>one<br>two<br>three<br>four</td></tr>
    <tr valign="baseline"><td>Row baseline</td><td valign="middle">Cell middle</td><td>one<br>two<br>three<br>four</td></tr>
  </tbody>
  <tfoot valign="top">
    <tr><td>Footer top</td><td>Footer peer</td><td>one<br>two<br>three<br>four</td></tr>
  </tfoot>
</table>

| Left | Right |
| :--- | ----: |
| a <kbd>K</kbd> | b |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="/dark.png">
  <img src="/light.png" alt="Themed" width="20">
</picture>

<pre>plain <b>bold</b> tail</pre>

[^1]: The footnote.
"""

HOSTILE = """Before

<script>window.pwned = 1; document.title = "SCRIPTTEXT"</script>
<style>body { display: none } /* STYLETEXT */</style>
<img src="x.png" alt="evt" onerror="window.pwned = 2" onload="window.pwned = 3">
<img src="data:image/svg+xml,<svg onload=alert(1)>" alt="data">
<img src="javascript:window.pwned=4" alt="js">
<picture><source srcset="javascript:window.pwned=5, data:image/png;base64,AAAA 2x"><img src="x.png" alt="set"></picture>
<svg onload="window.pwned = 6"><script>window.pwned = 7</script></svg>
<math><mtext><table><mglyph><style><img src=x onerror="window.pwned=8"></style></mglyph></table></mtext></math>
<iframe src="https://evil.example/frame" srcdoc="<script>parent.pwned=9</script>"></iframe>
<object data="https://evil.example/o"></object><embed src="https://evil.example/e">
<video src="https://evil.example/v" autoplay></video><audio src="https://evil.example/a"></audio>
<form action="https://evil.example/f" method="post"><input name="secret" value="v"><button formaction="javascript:1">Send</button><textarea>t</textarea><select><option>o</option></select></form>
<link rel="stylesheet" href="https://evil.example/c.css"><meta http-equiv="refresh" content="0;url=https://evil.example/m"><base href="https://evil.example/">

<p style="position:fixed;inset:0" class="fixed inset-0" id="location" onclick="window.pwned = 10">styled</p>

<a href="javascript:window.pwned=11">js link</a>
<a href="JaVa&#x09;Script:window.pwned=12">mixed link</a>
<a href="data:text/html,<script>1</script>">data link</a>
<a href="vbscript:x">vb link</a>
[md link](javascript:window.pwned=13)
<a href="https://example.com/ok" target="_self" ping="https://evil.example/p" onmouseover="window.pwned = 14">good link</a>

After
"""
CHAT = 'Chat <kbd>Ctrl</kbd> text\n\n<details><summary>S</summary>body</details>\n\n**bold**'


def test_markdown_file_html():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        for width in (1150, 390):
            for scheme in ("light", "dark"):
                check(browser, width, scheme)
        browser.close()


def check(browser, width, scheme):
    context = browser.new_context(viewport={"width": width, "height": 850}, color_scheme=scheme, reduced_motion="reduce")
    page = context.new_page()
    errors, images, external = [], [], []
    files = {"docs/README.md": README, "hostile.md": HOSTILE}
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text)
            if message.type == "error" and "Failed to load resource" not in message.text else None)

    def api(route):
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if url.path.endswith("/files/preview"):
            images.append(query["path"][0])
            route.fulfill(content_type="image/png", body=PNG)
        elif route.request.is_navigation_request():
            route.continue_()
        elif url.path.endswith("/files/content"):
            route.fulfill(json={"content": files[query["path"][0]], "revision": "r1"})
        elif url.path.endswith("/turns"):
            route.fulfill(json={"turns": [{"id": 1, "prompt": "Hi", "response": CHAT, "agent": "codex",
                                           "created_at": "2026-12-17T10:00:00Z"}]})
        elif url.path.endswith("/models"):
            route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"], "lead": [{"tier": "Medium", "agent": "codex"}]})
        else:
            route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {}})

    def outside(route):
        external.append(route.request.url)
        route.abort()

    page.route(re.compile(r"/(?:threads|workspaces|settings|routing|usage|agents)(/|\?|$)"), api)
    context.route(re.compile(r"^https://"), outside)
    page.route_web_socket(re.compile(r"/ws/chat"), lambda ws: ws.send(json.dumps({
        "type": "thread_id", "text": WORKSPACE, "running": False})))

    page.goto(f"{WEB}/files/{WORKSPACE}/docs/README.md")
    doc = page.locator(".markdown-file")
    expect(doc.get_by_role("heading", name="Centered title")).to_have_css("text-align", "center")
    expect(doc.locator("div[align=center] strong")).to_have_text("Bold inside a div")
    expect(doc.locator("div[align=center] del")).to_have_text("gone")

    logo = doc.get_by_role("img", name="Logo")
    expect(logo).to_have_js_property("naturalWidth", 1)
    box = logo.bounding_box()
    assert (round(box["width"]), round(box["height"])) == (120, 60), box
    holder = logo.locator("..").bounding_box()
    assert abs(box["x"] + box["width"] / 2 - holder["x"] - holder["width"] / 2) < 2
    link = doc.get_by_role("link", name="Documentation")
    expect(link).to_have_attribute("href", "https://example.com/docs")
    expect(link).to_have_attribute("title", "Docs")
    expect(link).to_have_attribute("rel", "noreferrer")

    details = doc.locator("details")
    inside = details.get_by_role("heading", name="Inside details")
    expect(details.locator("summary b")).to_have_text("details")
    expect(inside).to_be_hidden()
    details.locator("summary").click()
    expect(inside).to_be_visible()
    details.locator("summary").press("Enter")
    expect(inside).to_be_hidden()
    doc.get_by_role("link", name="Jump").click()
    expect(inside).to_be_visible()
    expect(inside).to_be_focused()
    boxes = details.get_by_role("checkbox")
    expect(boxes).to_have_count(2)
    expect(boxes.first).to_be_checked()
    expect(boxes.first).to_be_disabled()
    expect(details.locator("pre code")).to_have_text('const html = "<b>literal</b>";')
    expect(details.locator('pre [data-syntax="keyword"]')).to_have_text("const")

    expect(doc.locator("p kbd")).to_have_text("Ctrl")
    expect(doc.locator("sub")).to_have_text("2")
    expect(doc.locator("p > sup").filter(has_text=re.compile("^2$"))).to_have_count(1)
    expect(doc.locator("p code")).to_have_text("<b>inline</b>")
    expect(doc.locator("pre").last).to_have_text("plain bold tail")
    expect(doc.locator("pre b")).to_have_text("bold")

    expect(doc.locator("th[colspan='2']")).to_have_css("text-align", "center")
    expect(doc.locator("td[rowspan='2']")).to_have_css("vertical-align", "middle")
    expect(doc.get_by_role("cell", name="B", exact=True)).to_have_css("text-align", "right")
    expect(doc.get_by_role("cell", name="b", exact=True)).to_have_css("text-align", "right")
    expect(doc.locator("td kbd")).to_have_text("K")

    for text, alignment in (("Header bottom", "bottom"), ("Header top", "top"),
                            ("Group bottom", "bottom"), ("Cell top", "top"),
                            ("Row middle", "middle"), ("Cell bottom", "bottom"),
                            ("Row baseline", "baseline"), ("Cell middle", "middle"),
                            ("Footer top", "top")):
        cell = doc.get_by_role("columnheader" if text.startswith("Header") else "cell", name=text, exact=True)
        expect(cell).to_have_css("vertical-align", alignment)
        # Check the text position too: an attribute alone does not prove layout.
        gaps = cell.evaluate("""node => {
            const range = document.createRange();
            range.selectNodeContents(node);
            const text = range.getBoundingClientRect(), cell = node.getBoundingClientRect();
            return { top: text.top - cell.top, bottom: cell.bottom - text.bottom };
        }""")
        if alignment in ("top", "baseline"):
            assert gaps["top"] < gaps["bottom"] - 20, (text, gaps)
        elif alignment == "bottom":
            assert gaps["bottom"] < gaps["top"] - 20, (text, gaps)
        else:
            assert abs(gaps["top"] - gaps["bottom"]) < 4, (text, gaps)
    for tag in ("table", "thead", "tbody", "tfoot", "tr", "th", "td"):
        expect(doc.locator(f"{tag}[valign]").first).to_have_count(1)

    doc.locator("[data-footnote-ref]").click()
    expect(doc.locator("li[id='user-content-fn-1']")).to_be_focused()
    assert page.url.endswith("/docs/README.md"), page.url
    # Jumping scrolls the document only, not the toolbar above it.
    expect(page.get_by_role("button", name="편집", exact=True)).to_be_in_viewport(ratio=1)

    themed = doc.get_by_role("img", name="Themed")
    themed.scroll_into_view_if_needed()
    wanted = "dark.png" if scheme == "dark" else "light.png"
    page.wait_for_function("([node, name]) => node.currentSrc.endsWith(name)", arg=[themed.element_handle(), wanted])
    assert "docs/assets/logo.png" in images, images
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert doc.evaluate("node => node.scrollWidth <= node.clientWidth")
    # Switching theme keeps what the reader opened.
    page.emulate_media(color_scheme="light" if scheme == "dark" else "dark")
    page.wait_for_function("([node, name]) => !node.currentSrc.endsWith(name)", arg=[themed.element_handle(), wanted])
    expect(inside).to_be_visible()
    page.emulate_media(color_scheme=scheme)
    if SHOTS:
        doc.locator("h1").first.scroll_into_view_if_needed()
        page.screenshot(path=f"{SHOTS}/readme-{width}-{scheme}.png")
        doc.locator("table").first.scroll_into_view_if_needed()
        page.screenshot(path=f"{SHOTS}/tables-{width}-{scheme}.png")
        doc.locator("table").nth(1).scroll_into_view_if_needed()
        page.screenshot(path=f"{SHOTS}/alignment-{width}-{scheme}.png")

    page.goto(f"{WEB}/files/{WORKSPACE}/hostile.md")
    expect(doc.get_by_text("After", exact=True)).to_be_visible()
    expect(doc.locator("script, style, svg, math, iframe, object, embed, video, audio, form, input, button, "
                       "textarea, select, link, meta, base")).to_have_count(0)
    attributes = doc.evaluate("""node => [...node.querySelectorAll('*')].flatMap(item =>
        [...item.attributes].map(({ name, value }) => [item.tagName, name, value]))""")
    for tag, name, value in attributes:
        assert not name.startswith("on") and name not in {"ping", "srcdoc", "formaction", "action"}, (tag, name)
        assert not re.match(r"\s*(?:javascript|data|vbscript):", value, re.I), (tag, name, value)
    styled = doc.get_by_text("styled", exact=True)
    assert styled.evaluate("node => [node.getAttribute('style'), node.className, node.id]") == [None, "", "user-content-location"]
    styled.click()
    for text in ("js link", "mixed link", "data link", "vb link", "md link"):
        link = doc.get_by_text(text, exact=True)
        assert not link.get_attribute("href"), text
        link.click()
    good = doc.get_by_role("link", name="good link")
    expect(good).to_have_attribute("target", "_blank")
    good.hover()
    for text in ("SCRIPTTEXT", "STYLETEXT"):
        expect(doc).not_to_contain_text(text)
    assert page.evaluate("window.pwned") is None
    assert not external, external
    assert len(context.pages) == 1

    page.goto(f"{WEB}/{WORKSPACE}")
    answer = page.locator("[data-answer-text]")
    expect(answer.locator("strong")).to_have_text("bold")
    expect(answer).to_contain_text("<kbd>Ctrl</kbd>")
    expect(answer).to_contain_text("<details><summary>S</summary>body</details>")
    expect(answer.locator("kbd, details, summary")).to_have_count(0)
    assert not errors, errors
    context.close()


if __name__ == "__main__":
    test_markdown_file_html()
    print("PASS markdown file HTML, sanitizing, and literal HTML in chat")
