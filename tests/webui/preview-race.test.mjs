import test from 'node:test';
import assert from 'node:assert/strict';
import { open } from './browser-harness.mjs';

const checked = page => page.locator('#pick-targets input:checked').evaluateAll(list => list.map(v => v.value));
const visible = (page, selector, hasText) => page.locator(selector).filter({ hasText }).waitFor();

async function choose(page, id) {
  if (await page.isVisible('#jobs')) {
    await page.keyboard.press('Escape');
    await page.locator('#jobs').waitFor({ state: 'hidden' });
  }
  await page.click('#' + id + ' .node');
  await page.click('#open-jobs');
  await visible(page, '#catalog', '命令节点');
  assert.deepEqual(await checked(page), [id]);
}

// Deliver the request to the real loopback manager immediately. Hold just
// its response, then wait for the original click handler to finish, without
// relying on an arbitrary delay after the browser receives the final byte.
async function delayedClick(page, button, path) {
  const held = Promise.withResolvers();
  await page.route('**/api/v1' + path, async route => {
    const response = await route.fetch();
    held.resolve({ route, response });
  }, { times: 1 });
  const pending = await page.locator(button).evaluateHandle(el => {
    const action = {};
    const click = el.onclick;
    el.onclick = event => {
      el.onclick = click;
      action.done = click.call(el, event);
    };
    return action;
  });
  await page.click(button);
  const { route, response } = await held.promise;
  assert.equal(response.ok(), true);
  return { record: await response.json(), async deliver(options = { response }) {
    await route.fulfill(options);
    await pending.evaluate(action => action.done);
    await pending.dispose();
  } };
}

test('Escape retires an in-flight preview before a different target is selected', { timeout: 30000 }, async t => {
  const { page, service } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  await choose(page, 'sim-a');
  const first = await delayedClick(page, '#preview', '/deployments/preview');
  assert.equal(first.record.items[0].target_id, 'sim-a');
  await choose(page, 'sim-b');
  await first.deliver();
  assert.deepEqual(await checked(page), ['sim-b']);
  assert.ok(await page.isHidden('#plan'), 'a late MCU 00 plan replaced the MCU 01 selection');
  assert.ok(await page.isDisabled('#submit-plan'));
  assert.equal(service.cluster.jobs.length, 0);
  await page.click('#preview');
  await visible(page, '#plan-items', 'MCU 01');
  await page.click('#submit-plan');
  await visible(page, '#job-items', 'MCU 01');
  const [job] = service.cluster.jobs;
  assert.equal(service.cluster.jobs.length, 1);
  assert.deepEqual(service.queue.get(job.job_id).items.map(i => i.target_id), ['sim-b']);
  assert.equal(service.router.adapter.history.length, 0);
});

test('a late retry receipt keeps its job and cannot switch a reopened plan back to history',
  { timeout: 30000 }, async t => {
    const { page, service: { queue, cluster, router } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
    const original = queue.preview({ target_ids: ['sim-a', 'sim-b'], profile: 'command' });
    const old = queue.submit({ preview_id: original.preview_id, plan_digest: original.plan_digest,
      idempotency_key: 'pending-retry' });
    queue.cancel(old.job_id);
    await page.click('#last-job');
    await page.uncheck('#job-items input[value=sim-a]');
    await page.click('#retry-job');
    await page.click('#preview');
    await visible(page, '#plan-items', 'MCU 01');
    const retry = await delayedClick(page, '#submit-plan', '/jobs/' + old.job_id + '/retry');
    assert.equal(retry.record.retry_of, old.job_id);
    assert.deepEqual(retry.record.items.map(i => i.target_id), ['sim-b']);
    await choose(page, 'sim-c');
    await retry.deliver();
    assert.ok(await page.isVisible('#new-plan'), 'an older retry changed the reopened panel');
    assert.deepEqual(await checked(page), ['sim-c']);
    assert.ok(await page.isHidden('#plan'));
    await page.click('#preview');
    await visible(page, '#plan-items', 'MCU 02');
    assert.equal(cluster.jobs.length, 2);
    assert.equal(queue.get(old.job_id).status, 'cancelled');
    assert.equal(queue.get(retry.record.job_id).status, 'queued');
    assert.equal(router.adapter.history.length, 0);
  });

test('a replacement service invalidates a frozen plan and any late preflight on the same inventory',
  { timeout: 30000 }, async t => {
    const session = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
    const { page } = session;
    const restart = async () => {
      const prior = session.service.cluster.serviceId;
      const fresh = page.waitForResponse('**/api/v1/snapshot');
      await session.restart();
      assert.notEqual((await (await fresh).json()).service_id, prior);
      await page.locator('#connection.connected').waitFor();
      await visible(page, '#catalog', '命令节点');
    };
    await choose(page, 'sim-b');
    await page.click('#preview');
    await page.locator('#submit-plan:enabled').waitFor();
    await restart();
    assert.ok(await page.isHidden('#plan'), 'restarted service inherited an old confirmation');
    assert.ok(await page.isDisabled('#submit-plan'));
    assert.deepEqual(await checked(page), ['sim-b']);
    const pending = await delayedClick(page, '#preview', '/deployments/preview');
    await restart();
    await pending.deliver();
    assert.ok(await page.isHidden('#plan'));
    assert.ok(await page.isDisabled('#submit-plan'));
    assert.equal(session.service.cluster.jobs.length, 0);
    await page.click('#preview');
    await visible(page, '#plan-items', 'MCU 01');
    await page.click('#submit-plan');
    await visible(page, '#job-items', 'MCU 01');
    assert.equal(session.service.cluster.jobs.length, 1);
    assert.equal(session.service.router.adapter.history.length, 0);
  });

test('a mismatched target or retry lineage cannot arm the current submit button', { timeout: 30000 }, async t => {
  const { page, service } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  await choose(page, 'sim-a');
  for (const patch of [{ retry_of: 'unrelated' }, { scenario: 'wrong_uid' }, { mode: 'real' }]) {
    const preview = await delayedClick(page, '#preview', '/deployments/preview');
    await preview.deliver({ json: { ...preview.record, ...patch } });
    assert.ok(await page.isHidden('#plan'));
    assert.ok(await page.isDisabled('#submit-plan'));
    assert.ok(await page.isVisible('#job-warning'));
  }
  const preview = await delayedClick(page, '#preview', '/deployments/preview');
  await preview.deliver({ json: service.queue.preview({ profile: 'command', target_ids: ['sim-b'] }) });
  assert.ok(await page.isHidden('#plan'));
  assert.ok(await page.isDisabled('#submit-plan'));
  await page.click('#preview');
  await visible(page, '#plan-items', 'MCU 00');
  // Exercise the final guard even if no change event reached the panel.
  await page.locator('#pick-targets input[value=sim-b]').evaluate(input => { input.checked = true; });
  await page.click('#submit-plan');
  await page.locator('#job-warning').waitFor();
  assert.ok(await page.isHidden('#plan'));
  assert.equal(service.cluster.jobs.length, 0);
  assert.equal(service.router.adapter.history.length, 0);
});

test('refresh keeps the REPORT receipt off a different stale target', { timeout: 15000 }, async t => {
  const { page, service: { cluster } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  const before = structuredClone(cluster.get('sim-d').fields);
  await page.click('#sim-c .node');
  const prior = await delayedClick(page, '#refresh', '/targets/sim-c/refresh');
  assert.equal(prior.record.target_id, 'sim-c');
  await page.click('#sim-a .node');
  const canRefreshHost = await page.isEnabled('#refresh');
  await page.click('#sim-d .node');
  await prior.deliver();
  assert.match(await page.innerText('#detail-name'), /MCU 03/);
  assert.match(await page.innerText('#sim-d .badge'), /数据过期/);
  assert.ok(await page.isHidden('#notice'), 'a late MCU 02 REPORT appeared on MCU 03');
  assert.deepEqual(cluster.get('sim-d').fields, before);
  assert.ok(canRefreshHost, 'a pending REPORT blocked a different Host target');
});

test('refresh still deduplicates a revisited target and drops a late error', { timeout: 15000 }, async t => {
  const { page, service: { router } } = await open(t, 390, 844, undefined, '', { tickMs: 0 });
  await page.click('#sim-c .node');
  const prior = await delayedClick(page, '#refresh', '/targets/sim-c/refresh');
  await page.click('#sim-a .node');
  await page.click('#sim-c .node');
  assert.ok(await page.isDisabled('#refresh'));
  await prior.deliver({ status: 422, json: { message: 'late error' } });
  assert.ok(await page.isHidden('#notice'), 'the previous visit leaked its error');
  assert.equal(router.adapter.history.length, 1);
  await page.click('#refresh');
  await visible(page, '#notice', 'MCU 02 · 已收到模拟 REPORT');
  await page.click('#sim-a .node');
  assert.ok(await page.isHidden('#notice'));
  await page.click('#refresh');
  await visible(page, '#notice', 'MCU 00 · 模拟 Host 已返回观测');
  await page.click('#sim-c .node');
  await page.click('#refresh');
  await visible(page, '#notice', 'MCU 02 · 已收到模拟 REPORT');
  const wrong = await delayedClick(page, '#refresh', '/targets/sim-c/refresh');
  assert.ok(await page.isHidden('#notice'), 'a previous success was still shown during the next request');
  await wrong.deliver({ json: { ...wrong.record, target_id: 'sim-b' } });
  await visible(page, '#notice', 'MCU 02 · 刷新应答目标不符');
});

for (const replace of [false, true]) {
  test('refresh ignores an older response after ' + (replace ? 'service replacement' : 'reconnection'),
    { timeout: 20000 }, async t => {
      const session = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
      const { page, service } = session;
      // Keep interception enabled until both one-shot responses arrive.
      // Otherwise Chromium may send the second POST again on its own.
      await page.route('**/api/v1/targets/sim-c/refresh', route => route.continue());
      let socket;
      if (!replace) {
        service.server.once('upgrade', (_, client) => { socket = client; });
        await page.click('#snapshot');
        await page.locator('#connection.connected').waitFor();
      }
      await page.click('#sim-c .node');
      const prior = await delayedClick(page, '#refresh', '/targets/sim-c/refresh');
      if (replace) {
        const next = page.waitForResponse('**/api/v1/snapshot');
        await session.restart();
        assert.notEqual((await (await next).json()).service_id, service.cluster.serviceId);
      } else {
        socket.destroy();
        await page.locator('#warning').waitFor();
      }
      await page.locator('#connection.connected').waitFor();
      assert.ok(await page.isEnabled('#refresh'), 'the previous connection kept the refresh button locked');
      const current = await delayedClick(page, '#refresh', '/targets/sim-c/refresh');
      const message = await page.textContent('#notice');
      await prior.deliver();
      assert.ok(await page.isDisabled('#refresh'), 'the older response unlocked the new request');
      assert.equal(await page.textContent('#notice'), message);
      await current.deliver();
      assert.ok(await page.isEnabled('#refresh'));
      await visible(page, '#notice', 'MCU 02 · 已收到模拟 REPORT');
      assert.equal(service.router.status().poll.targets[0].attempts, replace ? 1 : 2);
      assert.equal(session.service.router.status().poll.targets[0].attempts, replace ? 1 : 2);
      assert.equal(session.service.cluster.jobs.length, 0);
    });
}
