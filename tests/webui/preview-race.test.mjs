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
  await page.locator(button).evaluate(el => {
    const click = el.onclick;
    el.onclick = event => {
      el.onclick = click;
      window.pendingClick = click.call(el, event);
    };
  });
  await page.click(button);
  const { route, response } = await held.promise;
  assert.equal(response.ok(), true);
  return { record: await response.json(), async deliver(options = { response }) {
    await route.fulfill(options);
    await page.evaluate(() => window.pendingClick);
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
