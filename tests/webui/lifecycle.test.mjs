import test from 'node:test';
import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import { once } from 'node:events';
import { mkdtempSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';
import { capture } from './browser-harness.mjs';

const { chromium } = createRequire(new URL('../../apps/manager/package.json', import.meta.url))('playwright');
const ready = page => page.locator('#connection.connected').waitFor();
const disconnected = page => page.locator('#connection:not(.connected)').waitFor();
const matching = (page, selector, hasText) => page.locator(selector).filter({ hasText }).waitFor();

async function download(page, button) {
  const ready = page.waitForEvent('download');
  await button.click();
  let raw = '';
  for await (const chunk of await (await ready).createReadStream()) raw += chunk.toString();
  return JSON.parse(raw);
}

async function key(page, selector, press = 'Enter') {
  await page.locator(selector).waitFor();
  for (let i = 0; i < 50; i++) {
    if (await page.evaluate(s => document.activeElement.matches(s), selector)) {
      assert.ok(await page.locator(selector).evaluate(el => {
        const r = el.getBoundingClientRect();
        const dialog = el.closest('#jobs')?.getBoundingClientRect();
        if (dialog && (r.top < dialog.top + 3 || r.bottom > dialog.bottom - 3)) return false;
        return el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
      }), 'focused control hidden: ' + selector);
      return page.keyboard.press(press);
    }
    await page.keyboard.press('Tab');
  }
  assert.fail('unreachable via Tab: ' + selector);
}

test('process death after mock write and after review requires fresh consent from a new keyboard client',
  { timeout: 45000 }, async t => {
    const path = mkdtempSync(fileURLToPath(new URL('./test-results/lifecycle-', import.meta.url)));
    let processInfo, browser, base;
    const errors = [];
    async function stop(signal = 'SIGTERM') {
      if (!processInfo) return;
      const { child, closed } = processInfo;
      if (child.exitCode === null && !child.signalCode) child.kill(signal);
      const [code, cause] = await closed;
      processInfo = null;
      if (signal === 'SIGTERM') assert.equal(code, 0);
      else assert.equal(cause, signal);
    }
    t.after(async () => {
      try { await browser?.close(); }
      finally {
        try { await stop('SIGKILL'); }
        finally { rmSync(path, { recursive: true, force: true }); }
      }
    });
    async function start(action) {
      const port = base ? new URL(base).port : '0';
      const child = fork(new URL('./lifecycle-child.mjs', import.meta.url), [action, port],
        { cwd: path, execArgv: [], silent: true });
      const closed = once(child, 'close');
      processInfo = { child, closed };
      let stderr = '', stdout = '';
      child.stderr.on('data', part => { stderr += part; });
      child.stdout.on('data', part => { stdout += part; });
      const address = await Promise.race([once(child, 'message').then(([url]) => url),
        closed.then(() => { throw new Error('mock service exited on startup: ' + stderr); })]);
      assert.match(address, /^http:\/\/127\.0\.0\.1:\d+$/);
      if (base) assert.equal(address, base);
      base = address;
      if (action === 'interrupt') return async () => {
        child.send('advance');
        assert.deepEqual(await closed, [null, 'SIGKILL'], stderr);
        processInfo = null;
        const witness = JSON.parse(stdout);
        assert.equal(witness.hardware_verified, false);
        assert.equal(witness.write_completed, true);
        assert.equal(witness.target_id, 'sim-b');
      };
    }
    async function client(width, height) {
      const page = await browser.newPage({ locale: 'zh-CN', viewport: { width, height } });
      page.setDefaultTimeout(6500);
      page.on('pageerror', e => errors.push(e.message));
      await page.goto(base);
      await ready(page);
      return page;
    }
    const pre = { mode: 'mock', inventory_revision: 'demo-v1' };
    async function api(route, data, status = 200) {
      const response = await fetch(base + '/api/v1' + route, data ? {
        method: 'POST', headers: { Origin: base, 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...pre, ...data }),
      } : {});
      const body = await response.json();
      assert.equal(response.status, status, JSON.stringify(body));
      return body;
    }
    async function enqueue(target_ids) {
      const plan = await api('/deployments/preview', { profile: 'command', target_ids });
      const data = { preview_id: plan.preview_id, plan_digest: plan.plan_digest, idempotency_key: randomUUID() };
      return { data, job: await api('/deployments', data, 202) };
    }

    const interrupt = await start('interrupt');
    browser = await chromium.launch();
    const old = await client(1440, 960);
    const original = await api('/snapshot');
    const first = await enqueue(['sim-a','sim-b','sim-c']);
    const other = await enqueue(['sim-b','sim-d']);
    const jobPath = '/jobs/' + first.job.job_id;
    await matching(old, '#last-job', first.job.job_id.slice(0, 8));
    await old.click('#last-job');
    await matching(old, '#job-summary', '已排队');
    await interrupt();
    await disconnected(old);
    assert.ok(await old.isDisabled('#cancel-job'));

    await start('bad-uid');
    await ready(old);
    await matching(old, '#job-items', '模拟写入结果未知');
    await capture(old, 'lifecycle-recovered');
    const phone = await client(320, 720);
    const recovered = await api('/snapshot');
    assert.notEqual(recovered.service_id, original.service_id);
    assert.equal(recovered.routers[0].fault.job_id, first.job.job_id);
    assert.equal(recovered.routers[0].fault.target_id, 'sim-b');
    const held = await api(jobPath);
    assert.deepEqual(held.items.map(i => i.phase), ['passed','review','not_run']);
    assert.equal(held.items[1].write_unknown, true);
    assert.equal(held.items[1].error, 'RESTART_UNKNOWN');
    assert.deepEqual(await api('/deployments', first.data, 202), held);
    await key(phone, '#open-terminal');
    await matching(phone, '#confirmed', '未知 · 已隔离');
    assert.ok(await phone.isDisabled('#acquire'));
    await phone.keyboard.press('Escape');
    const denied = await api('/sessions', { target_id: 'sim-a', role: 'console', queue: false }, 409);
    assert.equal(denied.code, 'QUARANTINED');
    await api('/deployments/preview', { target_ids: ['sim-d'], profile: 'command' }, 409);
    await key(phone, '#last-job');
    await matching(phone, '#job-items', '模拟写入结果未知');
    assert.ok(await phone.isDisabled('#review-job'));
    await key(phone, '#confirm-review', 'Space');
    const marker = phone.locator('#jobs .sim');
    assert.ok(await marker.evaluate(el => el.getBoundingClientRect().top >= 0));
    await capture(phone, 'lifecycle-review-mobile');
    // Another browser already confirmed the original incident. Hold its
    // next detail read so an obsolete report cannot be used in the gap.
    await old.check('#confirm-review');
    const read = Promise.withResolvers();
    await old.route('**/api/v1' + jobPath, route => read.resolve(route), { times: 1 });
    const rejected = phone.waitForResponse(r => r.url().endsWith(jobPath + '/review'));
    await key(phone, '#review-job:enabled');
    const response = await rejected;
    assert.equal(response.status(), 409);
    assert.equal((await response.json()).code, 'QUARANTINED');
    const confirmation = response.request().postDataJSON();
    assert.equal(confirmation.revision, held.revision);
    assert.equal(confirmation.service_id, recovered.service_id);
    const pending = await read.promise;
    await matching(old, '#job-summary', '正在读取任务');
    assert.ok(!(await old.isChecked('#confirm-review')));
    assert.ok(await old.isDisabled('#review-job'));
    assert.ok(await old.isDisabled('#download-job'));
    assert.equal(await old.locator('#job-items button').count(), 0);
    await pending.continue();

    const failed = await api(jobPath);
    const row = failed.items[1], attempt = row.steps.at(-1);
    assert.equal(failed.revision, String(BigInt(held.revision) + 1n));
    assert.equal(failed.status, 'needs_review');
    assert.deepEqual(failed.counts, held.counts);
    assert.deepEqual(failed.items[0], held.items[0]);
    assert.deepEqual(failed.items[2], held.items[2]);
    assert.deepEqual({ ...row, steps: row.steps.slice(0,-1) }, held.items[1]);
    assert.equal(attempt.phase, 'review');
    assert.equal(attempt.code, 'QUARANTINED');
    assert.notEqual(attempt.generation, row.generation);
    assert.deepEqual(attempt.evidence, {
      stage: 'select', service_id: recovered.service_id, simulated: true, hardware_verified: false,
      route_fault: { generation: attempt.generation, code: 'READBACK_FAILED', actual: 'sim-b',
        expected_uid: 'DEMO-UID-B', actual_uid: 'DEMO-UID-MISMATCH' },
    });
    const rejectedStep = (await api('/targets/sim-b/history')).events.find(e =>
      e.event_type === 'job.step' && e.job_id === held.job_id && e.payload.phase === 'review');
    assert.equal(rejectedStep.payload.generation, attempt.generation);
    assert.equal(rejectedStep.payload.step, row.steps.length);
    const faults = (await api('/targets/sim-b/alerts')).records;
    assert.equal(faults.filter(f => f.code === 'READBACK_FAILED' && f.generation === attempt.generation &&
      f.job_id === held.job_id).length, 1);
    assert.equal((await api(jobPath + '/review', confirmation, 409)).code, 'STALE_REVIEW');
    assert.deepEqual(await api(jobPath), failed);
    for (const page of [old,phone]) {
      await matching(page, '#job-items', 'READBACK_FAILED');
      assert.ok(!(await page.isChecked('#confirm-review')));
      assert.ok(await page.isDisabled('#review-job'));
      assert.ok(await page.isHidden('#retry-job'));
    }
    assert.ok(await phone.locator('.job-review-error').evaluate(note => {
      note.scrollIntoView({ block: 'center' });
      const row = note.closest('.job-row');
      return note.scrollWidth <= note.clientWidth &&
        row.querySelector('button').getBoundingClientRect().top >= note.getBoundingClientRect().bottom;
    }));
    await capture(phone, 'lifecycle-rejected-mobile');
    await old.reload();
    await ready(old);
    await old.click('#last-job');
    await matching(old, '#job-items', 'DEMO-UID-MISMATCH');
    await capture(old, 'lifecycle-rejected-reload');
    assert.deepEqual(await download(old, old.locator('#download-job')), failed);
    assert.deepEqual(await download(phone, phone.locator('#job-items button').nth(1)),
      { ...failed, items: [row], report_target: 'sim-b' });

    // A second process loss cannot hide the failed review or change the
    // meaning of the previous write. Its old confirmation cannot select.
    await stop('SIGKILL');
    await disconnected(phone);
    await start('review');
    await ready(phone);
    await matching(phone, '#job-items', 'DEMO-UID-MISMATCH');
    assert.deepEqual(await api(jobPath), failed);
    assert.deepEqual((await api('/targets/sim-b/alerts')).records, faults);
    const stale = { ...confirmation, revision: failed.revision };
    assert.equal((await api(jobPath + '/review', stale, 409)).code, 'STALE_REVIEW');
    assert.deepEqual(await api('/deployments', first.data, 202), failed);
    assert.equal((await api('/snapshot')).routers[0].fault.job_id, first.job.job_id);
    assert.ok(await phone.isDisabled('#review-job'));
    await key(phone, '#confirm-review', 'Space');
    const accepted = phone.waitForResponse(r => r.url().endsWith(jobPath + '/review'));
    await key(phone, '#review-job:enabled');
    const reviewed = await (await accepted).json();
    await matching(phone, '#job-items', '仅复核身份');
    assert.deepEqual(reviewed.items[1].steps.slice(0, -1), row.steps);
    assert.equal(reviewed.items[1].write_unknown, true);
    assert.equal(reviewed.items[1].error, 'RESTART_UNKNOWN');
    const step = reviewed.items[1].steps.at(-1);
    assert.notEqual(step.generation, attempt.generation);
    assert.equal(step.generation, step.evidence.generation);
    assert.notEqual(step.generation, held.items[1].generation);
    await matching(phone, '#job-items', '路由代次 ' + step.generation);
    const history = await api('/targets/sim-b/history');
    const event = history.events.find(e => e.event_type === 'job.step' &&
      e.job_id === held.job_id && e.payload.code === 'IDENTITY_RECHECKED');
    assert.equal(event?.payload.generation, step.generation);
    assert.ok(history.routes.some(r => r.phase === 'isolated' && r.code === 'READBACK_FAILED' &&
      r.actual_uid === 'DEMO-UID-MISMATCH' && r.generation === attempt.generation && r.job_id === held.job_id));
    assert.deepEqual(history.routes.filter(r => r.phase === 'held' && r.job_id === held.job_id)
      .map(r => r.generation), [step.generation, held.items[1].generation]);
    assert.equal(reviewed.items[1].failed_maintenance, true);
    assert.equal((await api('/jobs/' + other.job.job_id)).status, 'queued');
    await stop('SIGKILL'); // After the review commit, before any dequeue tick.
    await disconnected(phone);

    await start('resume');
    await ready(phone);
    await matching(phone, '#job-items', '仅复核身份');
    await matching(old, '#last-job', other.job.job_id.slice(0, 8) + ' · 失败');
    const resumed = await api('/snapshot');
    assert.notEqual(resumed.service_id, recovered.service_id);
    assert.equal(resumed.routers[0].fault, null);
    assert.equal(resumed.targets.find(item => item.target_id === 'sim-b').maintenance, true);
    const frozen = await api('/sessions', { target_id: 'sim-b', role: 'console', queue: false }, 409);
    assert.equal(frozen.code, 'UNSUPPORTED');
    assert.deepEqual(await api(jobPath), reviewed);
    await api(jobPath + '/review', { confirmed: true, plan_digest: held.plan_digest }, 409);
    const blocked = await api('/deployments', other.data, 202);
    assert.equal(blocked.items[0].error, 'PLAN_CHANGED');
    assert.deepEqual(blocked.items.map(i => i.phase), ['failed','not_run']);
    assert.ok(blocked.items.every(i => !i.generation && i.writes === 0));
    await key(phone, '#job-selector', 'Home');
    await matching(phone, '#job-items', 'PLAN_CHANGED');
    const close = await phone.locator('#close-jobs').boundingBox();
    const title = await phone.locator('#jobs h2').boundingBox();
    assert.ok(close.y <= title.y + title.height, 'close action should stay beside the title');
    await capture(phone, 'lifecycle-expired-mobile');
    await key(phone, '#job-selector', 'End');
    await matching(phone, '#job-items', '仅复核身份');
    await key(phone, '#job-items input[value="sim-c"]', 'Space');
    await capture(phone, 'lifecycle-target-mobile');
    assert.equal(await phone.locator('#job-items input:checked').count(), 1);
    await key(phone, '#retry-job');
    await key(phone, '#preview:enabled');
    await matching(phone, '#plan-items', '已冻结 1 颗');
    const posted = phone.waitForResponse(r => r.url().endsWith(jobPath + '/retry'));
    await key(phone, '#submit-plan:enabled');
    const receipt = await posted;
    assert.equal(receipt.status(), 202);
    const retry = await receipt.json();
    await matching(phone, '#job-summary', '已完成');
    await capture(phone, 'lifecycle-retry-mobile');
    const passed = await api('/jobs/' + retry.job_id);
    assert.equal(passed.retry_of, held.job_id);
    assert.deepEqual(passed.items.map(i => [i.target_id, i.phase, i.writes]), [['sim-b','passed',1]]);
    assert.deepEqual(await api(jobPath + '/retry', receipt.request().postDataJSON(), 202), passed);
    assert.deepEqual(await api(jobPath), reviewed);
    await phone.keyboard.press('Escape');
    await key(phone, '#open-terminal');
    await key(phone, '#terminal-target', 'Home');
    await phone.keyboard.press('ArrowDown');
    assert.equal(await phone.inputValue('#terminal-target'), 'sim-b');
    await key(phone, '#acquire:enabled');
    await matching(phone, '#terminal-status', '本页独占');
    await key(phone, '#release');
    await phone.locator('#acquire:enabled').waitFor();
    await browser.close();
    browser = null;
    await stop();
    await start('resume');
    assert.deepEqual(await api(jobPath), reviewed);
    assert.deepEqual(await api('/deployments', other.data, 202), blocked);
    assert.deepEqual(await api('/jobs/' + retry.job_id), passed);
    assert.deepEqual(errors, []);
    await stop();
  });
