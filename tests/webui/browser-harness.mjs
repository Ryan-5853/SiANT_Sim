import assert from 'node:assert/strict';
import { after } from 'node:test';
import { createRequire } from 'node:module';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';

const { chromium } = createRequire(new URL('../../apps/manager/package.json', import.meta.url))('playwright');
const evidence = fileURLToPath(new URL('./test-results/', import.meta.url));
await mkdir(evidence, { recursive: true });

// Node runs each test file in a separate worker. Reuse only its Chromium
// process. Cookies, storage, offline mode and open pages belong to a fresh
// context per client. Closing it also closes any tabs created by the test.
let launched;
after(async () => {
  if (launched) await (await launched).close();
}, { timeout: 8000 });

export async function open(t, width = 1440, height = 960, simulation, route = '', options = {}) {
  const settings = { tickMs: 500, stageMs: 180, simulation, ...options };
  let service = createManager(settings);
  const base = await service.start(0);
  const clients = [];
  t.after(async () => {
    try { await Promise.all(clients.map(context => context.close())); }
    finally { await service.stop(); }
  }, { timeout: 8000 });
  const browser = await (launched ??= chromium.launch({ timeout: 12000 }));
  async function newClient(width, height) {
    const context = await browser.newContext({ viewport: { width, height }, locale: 'zh-CN' });
    clients.push(context);
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    return page;
  }
  const page = await newClient(width, height);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => {
    if (msg.type() === 'error' && !msg.text().includes('WebSocket connection') &&
        !msg.text().includes('422 (Unprocessable Entity)')) errors.push(msg.text());
  });
  await page.goto(base + route);
  await page.locator('#connection.connected').waitFor();
  t.after(() => assert.deepEqual(errors, []));
  async function restart(overrides) {
    await service.stop();
    service = createManager({ ...settings, ...overrides });
    return service.start(Number(new URL(base).port));
  }
  return { get service() { return service; }, base, browser, page, newClient, restart };
}

export async function capture(page, name) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.screenshot({ path: evidence + name + '.png', fullPage: ['desktop', 'mobile'].includes(name) });
  if (name.startsWith('simulation')) await page.screenshot({ path: evidence + name + '-full.png', fullPage: true });
}
