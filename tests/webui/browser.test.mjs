import { test as nodeTest } from 'node:test';

const test = (name, run) => nodeTest(name, { timeout: 30000 }, run);
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';

const { chromium } = createRequire(new URL('../../apps/manager/package.json', import.meta.url))('playwright');
const evidence = fileURLToPath(new URL('./test-results/', import.meta.url));
await mkdir(evidence, { recursive: true });

async function open(t, width = 1440, height = 960) {
  const service = createManager({ tickMs: 500 });
  const base = await service.start(0);
  let browser;
  t.after(async () => {
    try { await browser?.close(); }
    finally { await service.stop(); }
  }, { timeout: 8000 });
  browser = await chromium.launch({ timeout: 12000 });
  const page = await browser.newPage({ viewport: { width, height }, locale: 'zh-CN' });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => {
    if (msg.type() === 'error' && !msg.text().includes('WebSocket connection')) errors.push(msg.text());
  });
  await page.goto(base);
  await page.locator('#connection.connected').waitFor();
  t.after(() => assert.deepEqual(errors, []));
  return { service, base, browser, page };
}

async function capture(page, name) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.screenshot({ path: evidence + name + '.png', fullPage: true });
}

test('desktop renders 4 boards and 5 unique MCUs, filters, drills down and updates', async t => {
  const { page } = await open(t);
  const rows = page.locator('#rows tr:visible');
  assert.equal(await page.locator('#tree details').count(), 4);
  assert.equal(await rows.count(), 5);
  await capture(page, 'desktop');
  await page.locator('#B01 input').check();
  await page.locator('#sim-a input').check();
  await page.locator('#select-all').check();
  assert.match(await page.locator('#selection').innerText(), /已选 5 颗/);
  await page.locator('#metrics [data-state="FAULT"]').click();
  assert.equal(await rows.count(), 1);
  assert.match(await rows.innerText(), /HAZARD/);
  await page.locator('#filter').selectOption('version');
  assert.match(await rows.innerText(), /cmd.041/);
  await page.locator('#tree-sim-d').click();
  assert.match(await page.locator('#properties').innerText(), /过期/);
  assert.equal(await page.locator('#refresh').isDisabled(), true);
  await page.locator('#raw').click();
  assert.match(await page.locator('#data-dialog pre').innerText(), /"source": "report"/);
  await page.keyboard.press('Escape');
  await page.locator('#snapshot').click();
  await page.locator('#connection.connected').waitFor();
  assert.equal(await rows.count(), 5);
  assert.equal(await page.locator('#sim-d .firmware').innerText(), '未知');
  const progress = await page.locator('#sim-a progress').getAttribute('value');
  await page.waitForFunction(p => document.querySelector('#sim-a progress').value !== Number(p), progress);
});

test('mobile device tree, search and detail fit at 390 px', async t => {
  const { page } = await open(t, 390, 844);
  await capture(page, 'mobile');
  await page.locator('#open-side').click();
  await page.locator('#tree-sim-e').click();
  assert.match(await page.locator('#detail-name').innerText(), /MCU 04/);
  await page.locator('#query').fill('B04');
  assert.equal(await page.locator('#rows tr:visible').count(), 1);
  await page.locator('#query').fill('不存在');
  assert.equal(await page.locator('#empty').isVisible(), true);
  await page.locator('#clear-filter').click();
  await page.setViewportSize({ width: 320, height: 640 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test('browser keeps old values offline, replays an interruption and refreshes on service change', async t => {
  const { page, service } = await open(t);
  const { server, cluster } = service;
  let socket, snapshots = 0;
  server.on('upgrade', (_, next) => { socket = next; });
  server.on('request', req => { if (req.url === '/api/v1/snapshot') snapshots++; });
  await page.locator('#snapshot').click();
  await page.locator('#connection.connected').waitFor();
  assert.equal(snapshots, 1);

  const disconnect = async () => {
    socket.destroy();
    await page.locator('#warning').waitFor();
    assert.equal(await page.locator('#rows tr').count(), 5);
    assert.equal(await page.locator('#refresh').isDisabled(), true);
  };
  await disconnect();
  cluster.hostTick('sim-a');
  await page.locator('#connection.connected').waitFor();
  assert.equal(snapshots, 1);
  await disconnect();
  cluster.serviceId = 'new-service';
  await page.locator('#connection.connected').waitFor();
  assert.equal(snapshots, 2);
  assert.equal(await page.locator('#rows tr').count(), 5);
});
