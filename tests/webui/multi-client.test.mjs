import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { setImmediate } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { Journal } from '../../apps/manager/jobs/journal.mjs';
import { capture } from './browser-harness.mjs';

const { chromium } = createRequire(new URL('../../apps/manager/package.json', import.meta.url))('playwright');
const ready = page => page.locator('#connection.connected').waitFor();
const matching = (page, selector, hasText) => page.locator(selector).filter({ hasText }).waitFor();
const hex = text => Buffer.from(text).toString('hex');

async function connect(browser, service, base) {
  // Independent storage, network state and WebSocket. Only the manager is shared.
  const context = await browser.newContext({ locale: 'zh-CN', viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const client = { page, frames: [], snapshots: 0, sends: 0, errors: [] };
  page.on('pageerror', error => client.errors.push(error.message));
  page.on('request', request => {
    if (request.url().endsWith('/snapshot')) client.snapshots++;
    if (request.url().endsWith('/messages')) client.sends++;
  });
  page.on('websocket', socket => socket.on('framereceived', ({ payload }) => {
    client.frames.push(JSON.parse(payload));
  }));
  service.server.once('upgrade', (_, socket) => { client.initial = socket; });
  await page.goto(base);
  await ready(page);
  return client;
}

async function disconnect(client) {
  await client.page.context().setOffline(true);
  client.initial.destroy();
  await client.page.locator('#connection:not(.connected)').waitFor();
}

async function request(page, path, data, method = 'POST', token) {
  return page.evaluate(async ({ path, data, method, token }) => {
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers.Authorization = 'Bearer ' + token;
    const response = await fetch('/api/v1' + path, { method, headers, body: JSON.stringify(data) });
    return { status: response.status, body: await response.json() };
  }, { path, data, method, token });
}

async function submit(page, ids, scenario, loseReceipt = false) {
  await page.click('#open-jobs');
  for (const input of await page.locator('#pick-targets input').all()) {
    await input.setChecked(ids.includes(await input.inputValue()));
  }
  await page.selectOption('#scenario', scenario);
  await page.click('#preview');
  await page.locator('#submit-plan').waitFor();
  assert.equal(await page.locator('#plan-items .job-row').count(), ids.length);
  // Let the manager durably commit the POST, then lose only its reply.
  let original;
  if (loseReceipt) {
    await page.route('**/api/v1/deployments', async route => {
      const committed = await route.fetch();
      original = { data: route.request().postDataJSON(), job: await committed.json() };
      await route.abort('timedout');
    }, { times: 1 });
    await page.click('#submit-plan');
    await page.locator('#job-warning').waitFor();
    await page.locator('#submit-plan:enabled').waitFor();
  }
  const response = page.waitForResponse(r => r.url().endsWith('/deployments'));
  await page.click('#submit-plan');
  const accepted = await response;
  assert.equal(accepted.status(), 202);
  await page.locator('#cancel-job').waitFor();
  const result = { data: accepted.request().postDataJSON(), job: await accepted.json() };
  if (loseReceipt) assert.deepEqual(result, original);
  return result;
}

async function acquire(page, id) {
  await page.click('#open-terminal');
  await page.selectOption('#terminal-target', id);
  const response = page.waitForResponse(r => r.url().endsWith('/sessions'));
  await page.click('#acquire');
  await matching(page, '#terminal-status', '本页独占');
  return (await response).json();
}

async function send(page, text) {
  await page.fill('#draft', text);
  await page.click('#send');
  await matching(page, '.frame.rx', text);
}

function checkReplay(client, job, cursor) {
  const start = BigInt(client.frames.find(e => e.event_type === 'ready').cursor);
  const events = client.frames.filter(e => e.payload);
  assert.equal(events.length, Number(cursor - start));
  assert.ok(events.every((e, i) => BigInt(e.cursor) === start + BigInt(i + 1)));
  for (const item of job.items) {
    const emitted = events.filter(e => e.event_type === 'job.step' &&
      e.job_id === job.job_id && e.target_id === item.target_id);
    assert.deepEqual(emitted.map(e => [e.payload.step, e.payload.phase, e.payload.code]),
      item.steps.map((step, i) => [i + 1, step.phase, step.code]));
    assert.ok(emitted.every(e => !Object.hasOwn(e.payload, 'evidence')));
  }
}

async function download(page, button) {
  const pending = page.waitForEvent('download');
  await button.click();
  const stream = await (await pending).createReadStream();
  let json = '';
  for await (const part of stream) json += part.toString();
  return JSON.parse(json);
}

test('three independent clients isolate terminal tails, replay events and recover interrupted deployments',
  { timeout: 65000 }, async t => {
    const build = fileURLToPath(new URL('../../build/', import.meta.url));
    mkdirSync(build, { recursive: true });
    const dir = mkdtempSync(join(build, 'webui-clients-'));
    // Drive the actual mock stages at known checkpoints. No timer races or device access.
    const now = Date.now();
    const start = () => createManager({ tickMs: 0,
      cluster: new Cluster({ clock: () => now, historySize: 64 }),
      journal: new Journal(join(dir, 'mock.sqlite')) });
    let browser, service;
    t.after(async () => {
      try { await browser?.close(); }
      finally {
        try { await service?.stop(); }
        finally { rmSync(dir, { recursive: true, force: true }); }
      }
    });
    service = start();
    const base = await service.start(0);
    browser = await chromium.launch();
    const clients = [];
    for (let i = 0; i < 3; i++) clients.push(await connect(browser, service, base));
    const [a, b, c] = clients.map(client => client.page);
    const { cluster, queue, router } = service;
    const pre = { mode: 'mock', inventory_revision: cluster.revision };
    const claim = { ...pre, target_id: 'sim-a', role: 'console', queue: false };
    const old = await acquire(a, 'sim-a');
    await send(a, 'alpha-private');
    await matching(b, '#occupancy', '终端独占');
    await a.click('#release');
    await a.locator('#acquire:enabled').waitFor();
    const current = await acquire(b, 'sim-b');
    await send(b, 'bravo-private');
    assert.notEqual(old.generation, current.generation);
    assert.equal(router.receive(old, Buffer.from('late-alpha'), 'old'), false);
    const prior = { ...pre, session_id: old.session_id, generation: old.generation, target_id: old.target_id };
    const session = '/sessions/' + old.session_id;
    const late = await request(a, session + '/messages', { ...prior, client_message_id: 'stale',
      length: 10, hex: hex('late-alpha'), format: 'text' }, 'POST', old.token);
    assert.equal(late.body.code, 'STALE_SESSION');
    assert.equal((await request(a, session, prior, 'DELETE', old.token)).body.code, 'STALE_SESSION');
    assert.equal(router.status().generation, current.generation);
    assert.equal(router.status().confirmed_target, 'sim-b');
    assert.ok(await a.locator('#send').isDisabled());

    // FW4 changes are a preview only. Modifying its stream cannot seize the
    // occupied route or change the preflight source used in the next job.
    await c.click('#open-configuration');
    await c.locator('#config-status.valid').waitFor();
    await c.selectOption('#config-rx_stream', '7');
    await c.click('#check-configuration');
    await c.locator('#config-status.valid').waitFor();
    const preview = await download(c, c.locator('#export-configuration'));
    assert.equal(preview.settings.rx_stream, 7);
    assert.equal(preview.hardware_verified, false);
    assert.equal(preview.deployable, false);
    const baseline = await request(a, '/firmware/preview', { ...pre, settings: {} });
    assert.equal(baseline.body.settings.rx_stream, 0);
    assert.notEqual(baseline.body.input_sha256, preview.input_sha256);
    await c.click('#close-configuration');
    assert.equal(router.adapter.history.length, 2);
    assert.equal(cluster.jobs.length, 0);

    await disconnect(clients[1]);
    assert.ok(await b.locator('#send').isDisabled());
    assert.equal(router.receive(current, Buffer.from('bravo-replayed'), 'queued'), true);
    const { data, job } = await submit(c, ['sim-a','sim-b','sim-c','sim-d'], 'self_test_failure', true);
    const id = job.job_id;
    assert.deepEqual(job.items.map(r => r.target_id), ['sim-a','sim-b','sim-c','sim-d']);
    const duplicate = async page => {
      const replay = await request(page, '/deployments', data);
      assert.equal(replay.status, 202);
      assert.equal(replay.body.job_id, id);
      return replay.body;
    };
    await duplicate(a);
    const conflict = await request(a, '/deployments', { ...data, plan_digest: '0'.repeat(64) });
    assert.equal(conflict.body.code, 'IDEMPOTENCY_CONFLICT');
    assert.equal((await request(a, '/targets/sim-c/refresh', pre)).body.queued, true);
    cluster.hostTick('sim-a');
    router.tick();
    queue.tick();
    assert.equal(router.status().owner, 'terminal');
    assert.equal(router.status().confirmed_target, 'sim-b');
    assert.equal(router.status().waiting_job.job_id, id);
    assert.equal(queue.get(id).status, 'queued');
    await b.context().setOffline(false);
    await ready(b);
    await matching(b, '.frame.rx', 'bravo-replayed');
    assert.equal(await b.locator('.frame').count(), 3);
    assert.equal(clients[1].snapshots, 1);
    assert.equal(clients[1].sends, 1);
    assert.deepEqual(clients[1].frames.filter(e => e.event_type === 'terminal.subscribed')
      .map(e => e.frames.map(f => f.frame_seq)), [[], [3]]);
    await matching(b, '#last-job', id.slice(0, 8));
    await Promise.all([a, b].map(duplicate));
    assert.equal(cluster.jobs.length, 1);
    await b.click('#close-terminal');
    await b.locator('#terminal').waitFor({ state: 'hidden' });
    assert.equal(router.receive(current, Buffer.from('late-bravo'), 'expired'), false);
    assert.equal((await request(a, '/sessions', claim)).body.code, 'BUSY');
    await b.click('#last-job');
    await matching(b, '#job-summary', '已排队');

    // The submitter goes offline. One other page sees every public update;
    // the submitted job must retain its route and run exactly once.
    await matching(c, '#cursor', '游标 ' + cluster.cursor);
    await disconnect(clients[2]);
    assert.ok(await c.locator('#cancel-job').isDisabled());
    const beforeGap = cluster.cursor;
    const history = router.adapter.history;
    for (const [i, target] of ['sim-a','sim-b'].entries()) {
      for (const phase of ['identity','writing','verify','reset','startup','self_test']) {
        queue.tick();
        router.tick();
        await setImmediate(); // Allow real HTTP and WebSocket traffic between synchronous FW3 stages.
        const item = queue.get(id).items[i];
        assert.equal(item.phase, phase);
        const route = router.status();
        assert.equal(route.owner, 'deployment');
        assert.equal(route.confirmed_target, target);
        assert.equal(route.generation, item.generation);
        assert.equal(history.length, 3 + i);
        if (phase === 'writing') {
          assert.equal((await request(a, '/sessions', claim)).body.code, 'BUSY');
          assert.equal(router.receive(old, Buffer.from('late-alpha'), 'expired'), false);
          await matching(a, '#occupancy', '更新独占');
          assert.ok(await a.locator('#acquire').isDisabled());
        }
      }
      queue.tick();
    }
    const failed = queue.get(id);
    assert.equal(failed.status, 'failed');
    assert.deepEqual(failed.items.map(r => [r.phase, r.writes]),
      [['passed',1], ['failed',1], ['not_run',0], ['not_run',0]]);
    assert.equal(cluster.get('sim-b').maintenance, true);
    assert.equal(cluster.get('sim-b').fields.self_check.value, '模拟自检失败');
    assert.equal(router.status().owner, null);
    assert.equal(history.length, 4);
    await matching(b, '#job-items', 'SELF_TEST_FAILED');
    assert.equal(clients[1].frames.filter(e => e.event_type === 'alert.raised' &&
      e.payload.code === 'SELF_TEST_FAILED').length, 1);
    for (let i = 0; i <= cluster.historySize; i++) cluster.hostTick('sim-e');
    await c.context().setOffline(false);
    await ready(c);
    await matching(c, '#job-items', 'SELF_TEST_FAILED');
    assert.equal(clients[2].snapshots, 2);
    assert.deepEqual(clients[2].frames.filter(e => e.reason === 'history_lost').map(e => e.missing),
      [[String(beforeGap + 1n), String(cluster.cursor - BigInt(cluster.historySize))]]);
    for (const client of clients.slice(0, 2)) {
      await matching(client.page, '#cursor', '游标 ' + cluster.cursor);
      checkReplay(client, failed, cluster.cursor);
    }
    assert.equal(await c.locator('#rows tr').count(), 5);
    const exported = await download(c, c.locator('#job-items .job-row').nth(1).locator('button'));
    assert.equal(exported.job_id, id);
    assert.equal(exported.report_target, 'sim-b');
    assert.deepEqual(exported.items, [failed.items[1]]);
    const step = exported.items[0].steps.at(-1);
    assert.equal(step.code, 'SELF_TEST_FAILED');
    assert.equal(step.evidence.hardware_verified, false);
    assert.equal(step.evidence.fill_copy_ok, false);
    assert.notEqual(step.evidence.source_hex, step.evidence.destination_hex);
    assert.equal(await c.locator('#job-items input').count(), 3);
    await capture(c, 'clients-self-test-failure');
    for (const [i, client] of clients.entries()) {
      const payload = JSON.stringify(client.frames);
      assert.ok(!payload.includes(old.token) && !payload.includes(current.token));
      for (const secret of ['alpha-private','bravo-private','bravo-replayed','late-alpha','late-bravo']) {
        const expected = i === 0 && secret === 'alpha-private' || i === 1 && secret.startsWith('bravo-');
        assert.equal(payload.includes(hex(secret)), expected, 'private frame scope: client ' + i);
        assert.ok(!JSON.stringify(exported).includes(hex(secret)));
      }
    }

    // Stop the original service after the write and before verification.
    // Reopen the same private SQLite file at the original loopback address.
    await c.click('#close-jobs');
    const second = await submit(c, ['sim-c','sim-d'], 'normal');
    for (let i = 0; i < 3; i++) queue.tick();
    const interrupted = second.job.job_id;
    assert.equal(queue.get(interrupted).items[0].phase, 'verify');
    await c.locator('#job-items [data-phase=verify]').waitFor();
    await matching(a, '#occupancy', '更新独占');
    const snapshots = clients.map(client => client.snapshots);
    await service.stop();
    service = null;
    await Promise.all([a, b, c].map(page => page.locator('#connection:not(.connected)').waitFor()));
    service = start();
    assert.equal(await service.start(Number(new URL(base).port)), base);
    assert.notEqual(cluster.serviceId, service.cluster.serviceId);
    await Promise.all([a, b, c].map(page => page.locator('#connection.connected').waitFor({ timeout: 10000 })));
    await matching(c, '#job-items', 'RESTART_UNKNOWN');
    await matching(b, '#job-items', 'SELF_TEST_FAILED');
    await matching(a, '#confirmed', '未知 · 已隔离');
    assert.ok(await a.locator('#acquire').isDisabled());
    assert.ok(await c.locator('#cancel-job').isHidden());
    assert.ok(await c.locator('#retry-job').isHidden());
    assert.ok(await c.locator('#review-job').isDisabled());
    assert.ok(await c.locator('#confirm-review').isVisible());
    await capture(c, 'clients-after-restart');
    for (const [i, client] of clients.entries()) {
      assert.equal(client.snapshots, snapshots[i] + 1);
      assert.ok(client.frames.some(e => e.reason === 'service_changed'));
      assert.equal(await client.page.locator('#rows tr').count(), 5);
      assert.deepEqual(client.errors, []);
    }
    assert.equal(service.router.status().fault.job_id, interrupted);
    assert.equal((await request(a, '/sessions', claim)).body.code, 'QUARANTINED');
    for (const page of [a, b, c]) {
      assert.deepEqual(await duplicate(page), failed);
      const replay = await request(page, '/deployments', second.data);
      assert.equal(replay.body.job_id, interrupted);
      assert.equal(replay.body.status, 'needs_review');
    }
    service.queue.tick();
    service.router.tick();
    assert.equal(service.router.adapter.history.length, 0);
    assert.equal(service.cluster.jobs.length, 2);
    assert.deepEqual(service.queue.get(interrupted).items.map(r => [r.phase, r.writes]),
      [['review',1], ['not_run',0]]);
    assert.equal(service.queue.alerts('sim-b').records.filter(r => r.code === 'SELF_TEST_FAILED').length, 1);
    assert.equal(service.cluster.get('sim-b').maintenance, true);
    assert.equal(service.cluster.get('sim-b').fields.self_check.value, '模拟自检失败');
  });
