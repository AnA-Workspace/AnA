/** Real Next routes and xterm; HTTP and WebSockets never reach a live server.
 * ANA_PLAYWRIGHT_MODULE may point to an already installed playwright-core.
 */
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
const playwright = await import(createRequire(import.meta.url).resolve(process.env.ANA_PLAYWRIGHT_MODULE || "playwright"));
const { chromium } = playwright.default ?? playwright;
const WEB = process.env.ANA_E2E_WEB || "http://127.0.0.1:3221";
const evidence = process.env.ANA_SHELL_EVIDENCE || path.resolve(fileURLToPath(new URL(".", import.meta.url)), "../../.next/shell-evidence", new Date().toISOString().replaceAll(":", "-"));

const workspace = (id) => ({ id, name: id, path: `/tmp/${id}`, archived: false, icon: "", parent_id: null,
  branch: "", base_branch: "", turn_count: 0, total_tokens: 0, container_enabled: false, container_ports: [] });

async function main() {
  await fs.mkdir(evidence, { recursive: true });
  const browser = await chromium.launch({ executablePath: process.env.ANA_TEST_CHROMIUM || "/usr/bin/chromium", headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce" });
  const errors = [], requests = [], terminals = [], messages = [], results = [];
  const check = (label) => { results.push(label); console.log(`PASS ${label}`); };
  context.on("page", (page) => page.on("pageerror", (error) => errors.push(error.message)));
  await context.route(/\/(?:threads|workspaces|settings|development|models|usage|agents)(\/|\?|$)/, async (route) => {
    const url = new URL(route.request().url());
    if (route.request().isNavigationRequest()) return route.continue();
    requests.push(`${route.request().method()} ${url.pathname}`);
    let body = { tasks: [], requests: [], agents: {} };
    if (url.pathname.endsWith("/workspaces")) body = { workspaces: [workspace("Shell-A"), workspace("Shell-B"),
      { ...workspace("Shell-feature"), parent_id: "Shell-A", branch: "feat/kept" }] };
    else if (url.pathname.endsWith("/files")) body = { entries: [{ name: "README.md", path: "README.md", directory: false }], git: true, branch: "main", summary: {} };
    else if (url.pathname.endsWith("/files/history")) body = { commits: [] };
    else if (url.pathname.endsWith("/search")) body = { paths: ["README.md"] };
    else if (url.pathname.endsWith("/files/content")) body = { content: "# Shell fixture", revision: "r1" };
    else if (url.pathname.endsWith("/turns")) body = { turns: [], context: { limit: 1000, recent_tokens: 0, summary_tokens: 0, compacted: false } };
    else if (url.pathname.endsWith("/models")) body = { agents: ["codex"], tiers: ["Medium"], lead: [{ tier: "Medium", agent: "codex" }] };
    else if (url.pathname.endsWith("/development/pending")) body = { requests: [{ id: "q1", thread_id: "Shell-A", workspace: "Shell-A", kind: "question" }] };
    await route.fulfill({ json: body });
  });
  await context.routeWebSocket(/\/ws\/chat\?/, (socket) => socket.onMessage(() => {}));
  await context.routeWebSocket(/\/ws\/workspace-terminal\?/, (socket) => {
    const id = new URL(socket.url()).searchParams.get("workspace");
    const record = { id, socket, closed: false };
    terminals.push(record);
    socket.onClose(() => { record.closed = true; });
    socket.onMessage((message) => messages.push({ id, ...JSON.parse(String(message)) }));
    socket.send(Buffer.from(`\r\n${id} READY\r\n$ `));
  });
  const page = await context.newPage();
  const panel = () => page.locator('[data-slot="terminal-panel"]:visible');
  const open = () => page.getByRole("button", { name: "터미널 열기", exact: true });
  const close = () => page.getByRole("button", { name: "터미널 닫기", exact: true });
  const expect = async (fn) => {
    const end = Date.now() + 15000;
    while (!await fn()) {
      if (Date.now() > end) throw new Error(`Timed out: ${fn}`);
      await page.waitForTimeout(50);
    }
  };
  try {
    await page.goto(`${WEB}/Shell-A`);
    await open().waitFor();
    await page.getByRole("textbox", { name: "메시지 입력" }).fill("초안 보존");
    assert.equal(terminals.length, 0);
    assert.equal(await page.locator('[data-slot="tab-strip"]').count(), 1);
    for (const name of ["작업 공간 대화", "작업 공간 도구", "브랜치 추가"]) assert.equal(await page.getByRole("button", { name, exact: true }).count(), 0);
    await open().focus();
    await page.keyboard.press("Enter");
    await panel().waitFor();
    await expect(() => messages.some((m) => m.id === "Shell-A" && m.type === "resize" && m.cols > 2));
    assert.equal(page.url(), `${WEB}/Shell-A`);
    await expect(() => page.locator(".xterm-helper-textarea:focus").count());
    await page.keyboard.type("echo SHELL_INPUT");
    await expect(() => messages.some((m) => m.type === "input" && m.text.includes("e")));
    await expect(() => panel().innerText().then((text) => text.includes("Shell-A READY")));
    check("single header; removed entries; terminal opens by keyboard without navigation; real xterm input/output and resize");

    const separator = page.getByRole("separator", { name: "터미널 높이 조절" });
    await separator.focus();
    await page.keyboard.press("ArrowUp");
    assert.equal(await separator.getAttribute("aria-valuenow"), "45");
    await page.keyboard.press("Home");
    assert.equal(await separator.getAttribute("aria-valuenow"), "20");
    await page.keyboard.press("End");
    assert.equal(await separator.getAttribute("aria-valuenow"), "75");
    await page.keyboard.press("ArrowDown");
    const box = await separator.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + 90, { steps: 4 });
    await page.mouse.up();
    assert.ok(Number(await separator.getAttribute("aria-valuenow")) < 70);
    const initialCount = terminals.length;
    await page.getByRole("button", { name: "터미널 접기", exact: true }).click();
    await open().waitFor();
    assert.equal(await panel().count(), 0);
    await page.keyboard.press("Control+Backquote");
    await panel().waitFor();
    assert.equal(terminals.length, initialCount);
    assert.equal(terminals.at(-1).closed, false);
    assert.equal(await page.getByRole("textbox", { name: "메시지 입력" }).inputValue(), "초안 보존");
    await page.keyboard.press("Control+Backquote");
    await open().waitFor();
    assert.equal(await open().evaluate((el) => el === document.activeElement), true);
    check("keyboard/pointer panel resize; collapse preserves socket, scrollback and chat draft; shortcut restores focus");

    await page.getByRole("button", { name: "Shell-B", exact: true }).click();
    await page.waitForURL(`${WEB}/Shell-B`);
    await open().waitFor();
    assert.equal(terminals.length, initialCount);
    await open().click();
    await panel().waitFor();
    await expect(() => terminals.some((item) => item.id === "Shell-B"));
    assert.equal(await panel().getAttribute("data-workspace"), "Shell-B");
    await expect(() => panel().innerText().then((text) => text.includes("Shell-B READY")));
    assert.ok(!(await panel().innerText()).includes("Shell-A READY"));
    const afterB = terminals.length;
    await page.getByRole("button", { name: "Shell-A", exact: true }).click();
    await open().waitFor();
    assert.equal(terminals.length, afterB);
    await open().click();
    await expect(() => panel().innerText().then((text) => text.includes("Shell-A READY")));
    await close().click();
    check("workspace switch never starts a shell; each workspace retains its own panel, output and connection");

    const beforeBranch = terminals.length;
    await page.getByRole("button", { name: "Shell-feature", exact: true }).click();
    await page.waitForURL(`${WEB}/Shell-feature`);
    await open().waitFor();
    assert.equal(terminals.length, beforeBranch);
    await page.getByRole("button", { name: "Shell-A", exact: true }).click();
    await page.waitForURL(`${WEB}/Shell-A`);
    assert.equal(await page.getByRole("textbox", { name: "메시지 입력" }).inputValue(), "초안 보존");
    check("existing branch navigation and workspace drafts remain available without a branch creation entry");

    await page.getByRole("button", { name: "입력 대기 1건", exact: true }).click();
    await page.getByRole("dialog", { name: "내 입력 필요" }).waitFor();
    await page.keyboard.press("Escape");
    await page.getByRole("tab", { name: "Git 이력", exact: true }).click();
    await page.getByText("아직 커밋이 없습니다.", { exact: true }).waitFor();
    await page.keyboard.press("Control+k");
    await page.getByPlaceholder("작업 공간, 탭 또는 파일").fill("README");
    await page.getByRole("option", { name: "README.md", exact: true }).click();
    await page.waitForURL(`${WEB}/files/Shell-A/README.md`);
    await page.getByRole("button", { name: "현재 탭 오른쪽에 분할", exact: true }).click();
    await expect(() => page.locator('[data-slot="pane-frame"]').count().then((n) => n === 2));
    assert.equal(await page.locator('[data-slot="tab-strip"]').count(), 2);
    assert.equal(await open().count(), 1);
    await expect(() => page.frames().some((f) => f.url().includes("/Shell-A?pane=1")));
    const frame = page.frames().find((f) => f.url().includes("/Shell-A?pane=1"));
    assert.ok(frame, "chat split frame");
    await frame.getByRole("textbox", { name: "메시지 입력" }).fill("분할 초안");
    // The iframe's server markup is editable before its client handlers hydrate.
    await expect(() => frame.getByRole("button", { name: "메시지 보내기", exact: true }).isEnabled());
    await frame.getByRole("textbox", { name: "메시지 입력" }).focus();
    await page.keyboard.press("Control+Backquote");
    await panel().waitFor();
    await close().click();
    await frame.getByRole("textbox", { name: "메시지 입력" }).focus();
    await page.keyboard.press("Control+k");
    await page.getByRole("dialog", { name: "빠른 이동" }).waitFor();
    await page.keyboard.press("Escape");
    check("pending input, Git history and file search retained; split panes keep one set of controls and forward shortcuts");

    // Saved layouts from previous releases must not reopen removed tool pages.
    await page.evaluate(() => {
      const retired = "/development/Shell-A/changes";
      const layout = { kind: "leaf", id: "p90", tabs: [retired], active: retired };
      const saved = { tabs: [{ href: retired, title: "변경 검토" }], layout, focused: "p90", scope: "Shell-A",
        workspaceLayouts: [["Shell-A", { tabs: [{ href: retired, title: "변경 검토" }], layout, focused: "p90", lastHref: retired }]] };
      sessionStorage.setItem("ana_tabs", JSON.stringify(saved));
    });
    await page.goto(`${WEB}/development/Shell-A/changes`);
    await page.waitForURL(`${WEB}/Shell-A`);
    await open().waitFor();
    assert.equal(await page.locator('[data-slot="tab"][data-href^="/development/"]').count(), 0);
    for (const tool of ["run", "terminal", "links", "activity"]) {
      const response = await page.request.get(`${WEB}/development/Shell-A/${tool}`, { maxRedirects: 0 });
      assert.equal(response.status(), 307);
      assert.ok(response.headers().location.endsWith("/Shell-A"));
    }
    assert.deepEqual(requests.filter((r) => /development\/(changes|remote|process|activity)|branch-capability|branch-name-suggestion/.test(r)), []);
    check("old URLs redirect; retired persisted tabs are removed; removed tool and branch APIs are never requested");

    // Rejected sockets keep the server reason and let the user reconnect.
    await open().click();
    await panel().waitFor();
    await expect(() => terminals.at(-1).id === "Shell-A");
    terminals.at(-1).socket.close({ code: 1008, reason: "실행 제한" });
    await panel().getByRole("status").filter({ hasText: "연결 종료" }).waitFor();
    assert.equal(await panel().getByRole("button", { name: "셸 종료", exact: true }).isDisabled(), true);
    const beforeReconnect = terminals.length;
    await panel().getByRole("button", { name: "다시 연결", exact: true }).click();
    await expect(() => terminals.length > beforeReconnect);
    await panel().getByRole("status").filter({ hasText: "연결됨" }).waitFor();
    await page.screenshot({ path: path.join(evidence, "desktop-light.png") });
    await page.getByRole("button", { name: "라이트", exact: true }).click();
    await page.waitForFunction(() => document.documentElement.classList.contains("dark"));
    await page.waitForTimeout(250);
    await page.screenshot({ path: path.join(evidence, "desktop-dark.png") });
    check("connection rejection disables stop; explicit reconnect restores terminal; light/dark screenshots captured");

    await close().click();
    await page.getByRole("button", { name: "프로젝트 탐색기 닫기", exact: true }).click();
    await page.getByRole("button", { name: "프로젝트 목록 열기 또는 닫기", exact: true }).click();
    const device = await context.newCDPSession(page);
    await device.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
    assert.equal(await page.evaluate(() => matchMedia("(pointer: coarse)").matches), true);
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(() => page.locator('[data-slot="tab-strip"]').count().then((n) => n === 1));
      const header = page.locator('[data-slot="tab-strip"]');
      const bounds = await header.boundingBox();
      assert.ok(bounds.height <= 52, `single compact header at ${width}px: ${bounds.height}`);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `no overflow at ${width}`);
      for (const button of [open(), page.getByRole("button", { name: "빠른 이동", exact: true })]) {
        const rect = await button.boundingBox();
        assert.ok(rect.x >= 0 && rect.x + rect.width <= width + 1);
      }
      await open().click();
      await panel().waitFor();
      assert.ok((await panel().boundingBox()).height >= 160);
      assert.equal(await page.locator(".xterm-helper-textarea:focus").count(), 0, "opening a terminal on touch must not summon the keyboard");
      await page.screenshot({ path: path.join(evidence, `mobile-${width}.png`) });
      await close().click();
    }
    check("390px/320px touch: one compact row, no overflow, reachable controls, usable terminal and no automatic keyboard");
    assert.deepEqual(errors, []);
    check("zero browser page errors");
    await fs.writeFile(path.join(evidence, "results.json"), JSON.stringify({ web: WEB, results, requests, errors }, null, 2));
    console.log(`Evidence: ${evidence}`);
  } catch (error) {
    console.error(error);
    await page.screenshot({ path: path.join(evidence, "failure.png") }).catch(() => {});
    await fs.writeFile(path.join(evidence, "failure.txt"), `${error.stack}\n${JSON.stringify({ terminals: terminals.map(({ id, closed }) => ({ id, closed })), messages, errors })}\n${await page.locator("body").innerText().catch(() => "page closed")}`);
    throw error;
  } finally { await browser.close(); }
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
