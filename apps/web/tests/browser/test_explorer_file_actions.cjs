/* eslint-disable @typescript-eslint/no-require-imports -- CJS supports existing Playwright via NODE_PATH without installing dependencies. */
// Run with NODE_PATH pointing to an existing playwright-core installation; no server/DB needed.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const base = process.env.ANA_E2E_WEB || 'http://127.0.0.1:3226';
const evidence = process.env.ANA_EVIDENCE_DIR || '/tmp/explorer-file-actions-evidence';
fs.mkdirSync(evidence, { recursive: true });
const ws = id => ({ id, name: id, path: `/tmp/${id}`, last_used_at: '2027-01-01T00:00:00Z', turn_count: 0, total_tokens: 0, archived: false, icon: '', branch: 'main', parent_id: null });
let debugPage;
(async () => {
 const browser = await chromium.launch({ executablePath: process.env.ANA_TEST_CHROMIUM || '/usr/bin/chromium', args: ['--no-sandbox'] });
 const page = await browser.newPage({ viewport: { width: 1500, height: 900 }, reducedMotion: 'reduce' });
 debugPage = page;
 const errors = [], requests = [], disk = { 'README.md': Buffer.from('original') };
 let pending = null, hold = false, pendingMove = null, holdMove = false;
 page.on('pageerror', error => errors.push(String(error)));
 await page.route(/\/(?:threads|workspaces|settings|development|models|usage|agents)(\/|\?|$)/, async route => {
  const req = route.request(), url = new URL(req.url()), path = url.pathname, folder = url.searchParams.get('path') || '';
  if (req.isNavigationRequest()) return route.continue();
  requests.push({ path, method: req.method(), folder });
  const respond = (json, status = 200) => route.fulfill({ json, status });
  if (path === '/workspaces') return respond({ workspaces: [ws('project'), ws('other')] });
  if (path.endsWith('/files/upload')) {
   assert.equal(req.headers()['content-type'], 'application/octet-stream');
   if (hold) { pending = route; return; }
   if (disk[folder]) return respond({ detail: 'duplicate' }, 409);
   if (folder === 'large-server.txt') return respond({ detail: 'too large' }, 413);
   if (folder === 'denied.txt') return respond({ detail: 'denied' }, 403);
   disk[folder] = req.postDataBuffer() || Buffer.alloc(0); return respond({ path: folder }, 201);
  }
  if (path.endsWith('/files/move')) {
   const { path: source, destination } = req.postDataJSON();
   if (disk[destination]) return respond({ detail: 'duplicate' }, 409);
   const finish = () => { disk[destination] = disk[source]; delete disk[source]; return respond({ path: destination }); };
   if (holdMove) { pendingMove = finish; return; } return finish();
  }
  if (path.endsWith('/files/entry')) { delete disk[folder]; return respond({ path: folder }); }
  if (path.endsWith('/files/content')) return respond({ content: (disk[folder] || Buffer.from('content')).toString(), revision: 'r1' });
  if (path.endsWith('/files/history')) return respond({ commits: [], empty: true });
  if (path.endsWith('/files')) {
   const names = Object.keys(disk).filter(name => name.slice(0, name.lastIndexOf('/') + 1) === (folder ? folder + '/' : ''));
   const entries = names.map(name => ({ name: name.split('/').pop(), path: name, directory: false, git_status: null }));
   if (!folder) entries.unshift({ name: 'src', path: 'src', directory: true, git_status: null });
   return respond({ entries, git: true, branch: 'main', summary: { modified: 0, staged: 0, untracked: Object.keys(disk).length - 1, conflicts: 0 } });
  }
  if (path.endsWith('/development/git')) return respond({});
  if (path.endsWith('/turns')) return respond({ turns: [], context: { limit: 1000, recent_tokens: 0, summary_tokens: 0, compacted: false } });
  if (path.endsWith('/models')) return respond({ agents: ['codex'], tiers: ['Medium'], lead: [{ tier: 'Medium', agent: 'codex' }] });
  return respond({ tasks: [], requests: [], agents: {} });
 });
 await page.routeWebSocket(/\/ws\/chat\?workspace=/, socket => socket.onMessage(() => { throw Error('Unexpected auto-send'); }));
 await page.goto(`${base}/project`); console.log('loaded');
 const explorer = page.getByRole('complementary', { name: '프로젝트 탐색기' });
 const button = name => page.getByRole('button', { name, exact: true });
 const visible = async locator => { console.log('WAIT', String(locator)); await locator.waitFor({ state: 'visible', timeout: 15000 }); };
 const text = value => page.getByText(value, { exact: true });
 await visible(explorer.getByRole('button', { name: 'README.md', exact: true }));
 assert.equal(await text('변경 사항 없음').count(), 0);
 const item = name => page.getByRole('menuitem', { name, exact: true });
 const menu = async path => { await explorer.locator(`[data-file-path="${path}"]`).click({ button: 'right' }); await visible(item('이름 변경')); };
 const add = async name => { await button('파일 추가').click(); await page.getByRole('textbox', { name: '파일 경로' }).fill(name); await button('빈 파일 만들기').click(); };
 await add('empty.txt'); await visible(text('1개 파일 추가 완료')); assert.equal(disk['empty.txt'].length, 0);
 await visible(text('새 파일 1'));
 await add('empty.txt'); await visible(page.getByRole('alert').filter({ hasText: /\S/ })); assert.match(await page.getByRole('alert').filter({ hasText: /\S/ }).innerText(), /덮어쓰지/); await button('취소').click(); await page.getByRole('dialog', { name: /파일|이름/ }).waitFor({ state: 'hidden' });
 await button('파일 추가').click();
 await page.locator('input[type=file]').setInputFiles([{ name: 'bytes.bin', mimeType: 'application/octet-stream', buffer: Buffer.from([0, 255, 1]) }, { name: 'denied.txt', mimeType: 'text/plain', buffer: Buffer.from('x') }]);
 await visible(page.getByRole('alert').filter({ hasText: /\S/ })); assert.match(await page.getByRole('alert').filter({ hasText: /\S/ }).innerText(), /권한/); assert.deepEqual(disk['bytes.bin'], Buffer.from([0, 255, 1])); await button('취소').click(); await page.getByRole('dialog', { name: /파일|이름/ }).waitFor({ state: 'hidden' });
 async function drop(target, filename, content = 'drop') {
  await target.evaluate((el, [filename, content]) => { const data = new DataTransfer(); data.items.add(new File([content], filename)); for (const type of ['dragover', 'drop']) el.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: data })); }, [filename, content]);
 }
 await drop(explorer.getByRole('button', { name: 'src', exact: true }), 'nested.txt');
 await explorer.getByRole('button', { name: 'src', exact: true }).click(); await visible(button('nested.txt')); assert.equal(disk['src/nested.txt'].toString(), 'drop');
 await drop(page.getByRole('tabpanel', { name: '파일', exact: true }), 'root.txt'); await visible(button('root.txt'));
 const noMoveNotice = async () => { await text('파일 변경 중…').waitFor({ state: 'hidden' }); assert.equal(await page.getByText('이동했습니다').count(), 0); };
 // Internal drag uses the existing trusted drag session and moves between folders.
 await button('root.txt').dragTo(explorer.getByRole('button', { name: 'src', exact: true })); await visible(explorer.locator('[data-file-path="src/root.txt"]')); await noMoveNotice(); assert.ok(disk['src/root.txt']); assert.ok(!disk['root.txt']);
 // Return to root and verify duplicate move is refused without overwriting.
 await button('root.txt').dragTo(page.getByRole('tabpanel', { name: '파일', exact: true }), { targetPosition: { x: 10, y: 400 } });
 await visible(explorer.locator('[data-file-path="root.txt"]')); await noMoveNotice(); assert.ok(disk['root.txt']);
 await menu('root.txt'); await item('이름 변경').click(); await page.getByRole('textbox', { name: '파일 경로' }).fill('empty.txt'); await button('변경').click();
 await visible(page.getByRole('alert').filter({ hasText: /\S/ })); assert.match(await page.getByRole('alert').filter({ hasText: /\S/ }).innerText(), /덮어쓰지/); await button('취소').click(); await page.getByRole('dialog', { name: /파일|이름/ }).waitFor({ state: 'hidden' });
 await drop(page.getByRole('tabpanel', { name: '파일', exact: true }), 'large-server.txt'); await visible(page.getByRole('alert').filter({ hasText: /\S/ })); assert.match(await page.getByRole('alert').filter({ hasText: /\S/ }).innerText(), /10 MiB/);
 await page.locator('input[type=file]').setInputFiles({ name: 'too-big.bin', mimeType: 'application/octet-stream', buffer: Buffer.alloc(10 * 1024 * 1024 + 1) });
 await visible(page.getByRole('alert').filter({ hasText: /\S/ })); assert.ok(!requests.some(req => req.folder === 'too-big.bin'));
 const beforeForged = requests.filter(req => req.method === 'POST').length;
 await page.getByRole('tabpanel', { name: '파일', exact: true }).evaluate(el => { const data = new DataTransfer(); data.setData('application/x-ana-file-6f74686572', 'README.md'); for (const type of ['dragover', 'drop']) el.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: data })); });
 assert.equal(requests.filter(req => req.method === 'POST').length, beforeForged);
 await button('README.md').click({ button: 'right' }); await visible(item('이름 변경')); await page.keyboard.press('Escape'); await page.getByRole('menu').waitFor({ state: 'hidden' });
 await button('README.md').focus(); await page.keyboard.press('Shift+F10'); await visible(item('이름 변경')); await page.keyboard.press('Escape'); await page.getByRole('menu').waitFor({ state: 'hidden' });
 const composer = page.getByRole('textbox', { name: '메시지 입력' }); await composer.fill('keep draft');
 await menu('README.md'); await item('대화에 올리기').click(); await visible(text('README.md 대화 첨부 완료')); assert.equal(await composer.inputValue(), 'keep draft'); assert.equal(await page.locator('.prompt-bar__chip-name').innerText(), 'README.md');
 // Keep drag-to-chat unchanged.
 await button('empty.txt').dragTo(page.locator('.prompt-bar__field')); assert.equal(await page.locator('.prompt-bar__chip-name').count(), 2);
 await button('README.md').click();
 await menu('README.md'); await item('이름 변경').click(); await page.getByRole('textbox', { name: '파일 경로' }).fill('renamed.ts'); holdMove = true; await button('변경').click(); await visible(text('파일 경로를 변경하는 중입니다. 잠시 기다려 주세요.')); assert.ok(await page.locator('[inert]').count()); await pendingMove(); holdMove = false; await visible(button('renamed.ts')); await page.waitForURL('**/files/project/renamed.ts'); await noMoveNotice();
 await menu('renamed.ts'); await item('대화에 올리기').click(); await visible(page.getByRole('alert').filter({ hasText: /\S/ })); assert.match(await page.getByRole('alert').filter({ hasText: /\S/ }).innerText(), /대화 탭/);
 const editor = page.getByRole('textbox', { name: 'renamed.ts 편집' }); await visible(editor); await editor.press('Control+End'); await page.keyboard.insertText('dirty');
 await menu('renamed.ts'); await item('삭제').click(); await button('영구 삭제').click(); await visible(page.getByRole('alert').filter({ hasText: /\S/ })); assert.match(await page.getByRole('alert').filter({ hasText: /\S/ }).innerText(), /미저장 초안/); assert.ok(disk['renamed.ts']); await button('취소').click(); await page.getByRole('dialog', { name: /파일|이름/ }).waitFor({ state: 'hidden' });
 await menu('empty.txt'); await item('삭제').click(); await visible(text('이 파일을 영구 삭제합니다. 되돌릴 수 없습니다.')); await button('취소').click(); await page.getByRole('dialog', { name: /파일|이름/ }).waitFor({ state: 'hidden' }); assert.ok(disk['empty.txt']);
 await menu('empty.txt'); await item('삭제').click(); await button('영구 삭제').click(); await button('empty.txt').waitFor({ state: 'hidden' }); assert.ok(!disk['empty.txt']);
 await explorer.getByRole('tab', { name: 'Git 이력' }).click(); const group = page.getByRole('group', { name: '원격 Git 동기화' }); await visible(group); assert.equal(await group.getByRole('button').count(), 2);
 for (const name of ['Fetch', 'Pull', 'Push']) { await button(name).click(); await visible(text(`${name === 'Fetch' ? '원격 정보 갱신' : name} 완료`)); }
 await page.screenshot({ path: `${evidence}/desktop.png` });
 // Pending upload then workspace switch: no subsequent queued upload is sent.
 await explorer.getByRole('tab', { name: '파일', exact: true }).click(); hold = true;
 await page.locator('input[type=file]').setInputFiles([{ name: 'pending.txt', mimeType: 'text/plain', buffer: Buffer.from('x') }, { name: 'never.txt', mimeType: 'text/plain', buffer: Buffer.from('x') }]);
 await page.waitForFunction(() => document.body.textContent.includes('파일 추가 중'));
 await page.goto(`${base}/other`); if (pending) await pending.fulfill({ status: 201, json: { path: 'pending.txt' } }).catch(() => {}); hold = false;
 await visible(explorer); assert.ok(!requests.some(req => req.folder === 'never.txt'));
 await page.setViewportSize({ width: 390, height: 844 }); await button('프로젝트 탐색기 열기').click();
 await button('파일 추가').focus(); await page.keyboard.press('Enter'); await page.getByRole('textbox', { name: '파일 경로' }).fill('mobile.txt'); await page.keyboard.press('Enter'); await visible(text('1개 파일 추가 완료')); await page.getByRole('dialog', { name: '파일 추가' }).waitFor({ state: 'hidden' });
 assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
 await page.screenshot({ path: `${evidence}/mobile.png` }); assert.deepEqual(errors, []);
 fs.writeFileSync(`${evidence}/results.json`, JSON.stringify({ result: 'PASS', requests, errors }, null, 2));
 console.log('PASS uploads, duplicate/partial errors, folder/root drop, move, menus, chat, dirty protection, rename/delete, Git, keyboard, workspace switch, 390px'); await browser.close();
})().catch(async error => { console.error(error); if (debugPage) { console.error(await debugPage.locator('body').innerText()); await debugPage.screenshot({path: `${evidence}/failure.png`}); } process.exit(1); });
