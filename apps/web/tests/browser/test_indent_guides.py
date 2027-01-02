"""Indent guides in the real CodeMirror editor; every application API is mocked.

Guide positions are read from screenshot pixels and compared with the text
positions the browser reports. Uses the ANA_E2E_WEB, ANA_TEST_CHROMIUM and
ANA_EDITOR_EVIDENCE settings described in test_live_code_editor.py.
"""

import base64

from playwright.sync_api import expect

from test_live_code_editor import command, editor_page, open_file, record

# Returns, per rendered line, the columns where a one-pixel guide was painted.
READ_GUIDES = """async ({ image, top, height, right }) => {
  const picture = new Image();
  picture.src = `data:image/png;base64,${image}`;
  await picture.decode();
  const canvas = document.createElement('canvas');
  canvas.width = picture.width; canvas.height = picture.height;
  const context = canvas.getContext('2d');
  context.drawImage(picture, 0, 0);
  const row = (y) => context.getImageData(0, Math.floor(y), canvas.width, 1).data;
  return [...document.querySelectorAll('.cm-line')].flatMap((line) => {
    const box = line.getBoundingClientRect();
    if (box.top < top || box.bottom > top + height) return [];
    const edge = Math.floor(Math.min(box.right, right)) - 30;
    const start = box.left + parseFloat(getComputedStyle(line).paddingLeft);
    const rows = [row(box.top + 1), row(box.top + box.height / 2), row(box.bottom - 2)];
    const found = rows.map((data) => {
      const at = (x) => data.slice(x * 4, x * 4 + 3).join();
      const plain = at(edge);
      const hits = [];
      for (let x = Math.floor(box.left) + 2; x < edge; x++) if (at(x) !== plain) hits.push(x);
      return hits;
    });
    // Measure the real width of one column from a monospace probe.
    const probe = document.createElement('span');
    probe.textContent = ' '.repeat(100);
    probe.style.cssText = 'position:absolute;white-space:pre;visibility:hidden';
    line.parentElement.parentElement.append(probe);
    const column = probe.getBoundingClientRect().width / 100;
    probe.remove();
    return [{ text: line.textContent, rows: found, offsets: found[0].map((x) => (x - start) / column), column }];
  });
}"""


def guides(page):
    """Columns of the guides on each visible line, after checking pixel alignment."""
    # Hide everything but line backgrounds, so that only guides differ from the page color.
    style = page.add_style_tag(content="""
      .cm-line, .cm-line * { color: transparent !important; text-decoration: none !important; outline: none !important }
      .cm-line > * , .cm-activeLine { background-color: transparent !important }
      .cm-layer, .cm-tooltip, .cm-foldPlaceholder { visibility: hidden !important }
    """)
    box = page.locator(".cm-scroller").bounding_box()
    image = base64.b64encode(page.screenshot()).decode()
    lines = page.evaluate(READ_GUIDES, {"image": image, "top": box["y"], "height": box["height"], "right": box["x"] + box["width"]})
    style.evaluate("element => element.remove()")
    result = []
    for line in lines:
        assert line["rows"][0] == line["rows"][1] == line["rows"][2], ("guide must span the full line", line)
        columns = [round(offset) for offset in line["offsets"]]
        for offset, column in zip(line["offsets"], columns):
            # A guide starts on the pixel next to the exact, possibly fractional, column edge.
            assert abs(offset - column) * line["column"] < 1, ("misaligned", line)
        assert len(set(columns)) == len(columns), ("guide wider than one pixel", line)
        result.append(columns)
    return result


def test_alignment():
    files = {
        "two.ts": "function a() {\n  if (b) {\n    if (c) {\n      d();\n\n      e();\n    }\n  }\n\n  f();\n}\n\nconst g = 1;",
        "four.py": "class A:\n\n    def b(self):\n        if c:\n            d()\n\n\n    def e(self):\n        pass\n\nf = 1",
        "tabs.go": "func a() {\n\tif b {\n\t\tif c {\n\t\t\td()\n\t\t}\n\t}\n}",
        "mixed.go": "a {\n\tb\n  \tc\n    \td\n\t  e\n        f\n}",
        "deep.ts": "a\n" + "\n".join("  " * depth + "b" for depth in range(1, 21)),
        "strings.ts": "const a = 'x    y';\n  const b = 1;    // c        d",
    }
    with editor_page(files) as (page, writes):
        open_file(page, "two.ts", "TypeScript")
        assert guides(page) == [[], [0], [0, 2], [0, 2, 4], [0, 2, 4], [0, 2, 4], [0, 2], [0], [0], [0], [], [], []]
        open_file(page, "four.py", "Python")
        assert guides(page) == [[], [0], [0], [0, 4], [0, 4, 8], [0], [0], [0], [0, 4], [], []]
        open_file(page, "tabs.go", "Go")
        assert guides(page) == [[], [0], [0, 4], [0, 4, 8], [0, 4], [0], []]
        # Spaces before a tab are absorbed by its tab stop.
        open_file(page, "mixed.go", "Go")
        assert guides(page) == [[], [0], [0], [0, 4], [0, 4], [0, 4], []]
        # Rounding must not accumulate over many levels.
        open_file(page, "deep.ts", "TypeScript")
        assert guides(page) == [[]] + [list(range(0, depth * 2, 2)) for depth in range(1, 21)]
        open_file(page, "strings.ts", "TypeScript")
        assert guides(page) == [[], [0]]
        record(page, "indent-alignment", {"files": list(files)})
        assert not writes


def test_editing_keeps_content():
    source = "if (a) {\n\tb();\n}\n"
    with editor_page({"edit.ts": source}) as (page, writes):
        code = open_file(page, "edit.ts", "TypeScript")
        assert guides(page) == [[], [0], [], []]
        code.press("Control+Home")
        code.press("ArrowDown")
        code.press("Tab")
        assert guides(page)[1] == [0, 4]
        code.press("Shift+Tab")
        code.press("Shift+Tab")
        assert guides(page)[1] == []
        code.press("Tab")
        code.press("End")
        code.press("Enter")
        # The new line holds only its automatic indentation.
        assert guides(page) == [[], [0], [0], [], []]
        code.press_sequentially("const local = b", delay=30)
        code.press("Escape")
        code.press("Shift+Home")
        expect(page.get_by_role("group", name="편집기 도구")).to_contain_text("15자 선택")
        expect(page.locator(".cm-selectionBackground").first).to_be_visible()
        code.press("End")
        code.press("Enter")
        code.press_sequentially("loc", delay=60)
        option = page.get_by_role("option").filter(has_text="local").first
        expect(option).to_be_visible()
        page.wait_for_timeout(100)
        code.press("Tab")
        assert guides(page) == [[], [0], [0], [0], [], []]
        code.press("Control+s")
        expect(page.get_by_role("button", name="저장", exact=True)).to_be_disabled()
        assert [write["content"] for write in writes] == ["if (a) {\n\tb();\n\tconst local = b\n\tlocal\n}\n"]
        record(page, "indent-editing", {"saved": writes[0]["content"]})


def test_scroll_and_folding():
    block = "function a() {\n  if (b) {\n    c();\n  }\n}\n"
    with editor_page({"long.ts": block * 2000, "fold.ts": block}) as (page, writes):
        code = open_file(page, "long.ts", "TypeScript")
        scroller = page.locator(".cm-scroller")
        expected = {"function a() {": [], "  if (b) {": [0], "    c();": [0, 2], "  }": [0], "}": [], "": []}
        for position in [0, 0.5, 1]:
            scroller.evaluate("(el, position) => { el.scrollTop = el.scrollHeight * position }", position)
            page.wait_for_timeout(200)
            texts = page.evaluate("""() => {
              const box = document.querySelector('.cm-scroller').getBoundingClientRect();
              return [...document.querySelectorAll('.cm-line')].filter((line) => {
                const { top, bottom } = line.getBoundingClientRect();
                return top >= box.top && bottom <= box.bottom;
              }).map((line) => line.textContent);
            }""")
            assert len(texts) > 10
            assert guides(page) == [expected[text] for text in texts]
            assert page.locator(".cm-indentGuides").count() < 300

        code = open_file(page, "fold.ts", "TypeScript")
        command(page, code, "모두 접기")
        expect(page.locator(".cm-foldPlaceholder")).to_be_visible()
        assert guides(page) == [[], []]
        command(page, code, "모두 펼치기")
        assert guides(page) == [[], [0], [0, 2], [0], [], []]
        assert not writes


def test_themes():
    source = "export function visit(nodes: string[]) {\n  for (const node of nodes) {\n    if (node) {\n      console.log(node);\n\n      continue;\n    }\n  }\n}\n"
    with editor_page({"theme.ts": source}) as (page, writes):
        code = open_file(page, "theme.ts", "TypeScript")
        images = []
        for theme in ["light", "dark"]:
            page.evaluate("theme => { document.documentElement.classList.remove('light', 'dark'); document.documentElement.classList.add(theme) }", theme)
            assert guides(page)[3:6] == [[0, 2, 4]] * 3
            images.append(code.locator(".cm-indentGuides").first.evaluate("el => getComputedStyle(el).backgroundImage"))
            code.press("Control+a")
            record(page, f"indent-{theme}", {"background": images[-1]})
            code.press("Control+Home")
        assert images[0] != images[1], images
        page.set_viewport_size({"width": 390, "height": 844})
        assert guides(page)[3] == [0, 2, 4]
        record(page, "indent-narrow", {})
        assert not writes


if __name__ == "__main__":
    test_alignment()
    test_editing_keeps_content()
    test_scroll_and_folding()
    test_themes()
