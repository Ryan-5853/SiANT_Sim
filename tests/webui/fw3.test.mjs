import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdirSync, unlinkSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';
import { Journal } from '../../apps/manager/jobs/journal.mjs';

async function service(t, path) {
  const manager = createManager({ tickMs: 0, journal: new Journal(path) });
  const url = await manager.start(0);
  let closed = false;
  async function close() {
    if (!closed) {
      closed = true;
      await manager.stop();
    }
  }
  t.after(close);
  async function request(route, data, status = 200) {
    // advance() runs the FW3 CLI synchronously on the HTTP server's event
    // loop. Don't reuse a socket whose idle deadline can elapse mid-batch.
    const headers = { Connection: 'close' };
    const response = await fetch(url + '/api/v1' + route, data ? {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json', Origin: url },
      body: JSON.stringify({ mode: 'mock', inventory_revision: manager.cluster.revision, ...data }),
    } : { headers });
    const result = await response.json();
    assert.equal(response.status, status, JSON.stringify(result));
    return result;
  }
  const preview = args => request('/deployments/preview', { profile: 'command', ...args });
  const advance = (n = 50) => { for (let i = 0; i < n; i++) manager.queue.tick(); };
  return { manager, request, preview, advance, close };
}

const submission = plan => ({
  preview_id: plan.preview_id, plan_digest: plan.plan_digest, idempotency_key: randomUUID(),
});

test('FW1 and FW3 via HTTP freeze 5 command artifacts; retries with an identical key cannot reprogram', async t => {
  const { manager, request, preview, advance } = await service(t);
  const catalog = await request('/artifacts');
  assert.equal(catalog.capabilities.status, 'planned');
  assert.equal(catalog.capabilities.deployable, false);
  assert.equal(catalog.resources.uart.actual_baud, 3000000);
  assert.equal(catalog.resources.memory.partition, '00');
  await request('/deployments/preview', { profile: 'inference', target_ids: ['sim-a'] }, 400);
  await request('/deployments/preview', { profile: 'command', target_ids: ['node0'] }, 400);
  await request('/deployments/preview', { profile: 'command', target_ids: ['sim-a'], command: 'build' }, 400);
  const plan = await preview({ board_ids: ['B04', 'B02', 'B01', 'B03'], target_ids: ['sim-a', 'sim-d'] });
  assert.equal(plan.items.length, 5);
  assert.equal(new Set(plan.items.map(i => i.artifact.input_sha256)).size, 5);
  assert.equal(new Set(plan.items.map(i => i.artifact.image_sha256)).size, 5);
  assert.equal(manager.router.adapter.history.length, 0);
  const body = submission(plan);
  const [first, again] = await Promise.all([request('/deployments', body, 202), request('/deployments', body, 202)]);
  assert.equal(first.job_id, again.job_id);
  await request('/deployments', { ...body, plan_digest: 'modified' }, 409);
  advance();
  const result = await request('/jobs/' + first.job_id);
  assert.equal(result.counts.passed, 5);
  assert.equal(manager.router.adapter.history.length, 5);
  for (const item of result.items) {
    assert.equal(item.writes, 1);
    const steps = Object.fromEntries(item.steps.map(s => [s.phase, s.evidence]));
    assert.equal(steps.preflight.identity_pending, true);
    assert.deepEqual(steps.preflight.affected_sectors, [0]);
    assert.equal(steps.identity.probe, 'DEMO-PROBE');
    assert.equal(steps.identity.flash_bytes, catalog.resources.flash.device_bytes);
    assert.deepEqual(steps.writing.affected_sectors, steps.preflight.affected_sectors);
    assert.equal(steps.writing.bytes_written, item.artifact.image_bytes);
    assert.equal(steps.verify.readback_sha256, item.artifact.image_sha256);
    assert.equal(steps.startup.running_build, 'cmd.043');
    assert.equal(steps.self_test.source_hex, 'a5'.repeat(32));
    assert.equal(steps.self_test.destination_hex, 'a5'.repeat(32));
    assert.equal(steps.self_test.next_frame_accepted, true);
    assert.equal(steps.self_test.command_passed, true);
    assert.equal(steps.self_test.hardware_verified, false);
  }
  assert.equal((await request('/deployments', body, 202)).job_id, first.job_id);
  assert.equal(manager.router.adapter.history.length, 5);
});

test('HTTP Host admission rechecks actual FW3 evidence with immutable permissions and no new route', async t => {
  const { manager, preview, request, advance } = await service(t);
  const { cluster, router } = manager;
  cluster.host.allowAdmission('sim-a', false);
  const job = await request('/deployments', submission(await preview({ target_ids: ['sim-a'] })), 202);
  advance();
  const address = '/jobs/' + job.job_id;
  const held = await request(address);
  assert.equal(held.status, 'awaiting_host');
  assert.equal(held.items[0].admission.code, 'HOST_DENIED');
  assert.equal(held.items[0].admission.expires_ms - held.items[0].admission.observed_at_ms, 60000);
  const data = { service_id: cluster.serviceId, confirmed: true, revision: held.revision, plan_digest: held.plan_digest };
  for (const forbidden of [{ permission: true }, { target_id: 'sim-b' }, { evidence: {} }]) {
    await request(address + '/admit', { ...data, ...forbidden }, 400);
  }
  assert.equal((await request(address + '/admit', data, 409)).code, 'HOST_DENIED');
  cluster.host.allowAdmission('sim-a', true);
  const passed = await request(address + '/admit', data);
  assert.equal(passed.status, 'completed');
  assert.equal(passed.items[0].admission.accepted, true);
  assert.equal(passed.items[0].writes, 1);
  assert.equal(cluster.get('sim-a').fields.state.value, 'IDLE');
  assert.equal(cluster.get('sim-a').fields.task, undefined);
  await request(address + '/admit', data, 409);
  assert.equal(router.adapter.history.length, 1);
});

test('FW3 write timeout survives restart and holds the group until explicit review, no automatic retry', async t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const file = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  const first = await service(t, file);
  const plan = await first.preview({ target_ids: ['sim-a', 'sim-b', 'sim-c'], scenario: 'write_timeout' });
  const body = submission(plan);
  const job = await first.request('/deployments', body, 202);
  first.advance();
  const path = '/jobs/' + job.job_id;
  const stopped = await first.request(path);
  assert.equal(stopped.status, 'needs_review');
  assert.equal(stopped.items[1].error, 'WRITE_TIMEOUT');
  assert.equal(stopped.items[1].write_unknown, true);
  assert.equal(stopped.items[1].steps.at(-1).evidence.requires_review, true);
  assert.equal(stopped.items[2].phase, 'not_run');
  await first.close();
  const next = await service(t, file);
  next.advance();
  assert.deepEqual(await next.request(path), stopped);
  assert.equal(next.manager.router.adapter.history.length, 0);
  await next.request('/sessions', { target_id: 'sim-a', role: 'console', queue: false }, 409);
  assert.equal((await next.request('/deployments', body, 202)).job_id, job.job_id);
  const review = { confirmed: true, plan_digest: plan.plan_digest };
  const service_id = next.manager.cluster.serviceId, revision = stopped.revision;
  for (const invalid of [{ confirmed: false }, { plan_digest: 'bad' }, { revision }, { service_id },
    { revision: 0, service_id }, { revision, service_id: randomUUID() }]) {
    await next.request(path + '/review', { ...review, ...invalid }, 409);
  }
  await next.request(path + '/review', { ...review, target_id: 'sim-c' }, 400);
  assert.deepEqual(await next.request(path), stopped);
  assert.equal(next.manager.router.adapter.history.length, 0);
  assert.equal(next.manager.router.status().fault.target_id, 'sim-b');
  await next.request(path + '/review', { confirmed: true, plan_digest: plan.plan_digest });
  next.advance();
  assert.equal(next.manager.router.adapter.history.length, 1);
  assert.equal(next.manager.cluster.get('sim-b').maintenance, true);
  const retry = await next.preview({ retry_of: job.job_id, target_ids: ['sim-b'] });
  const followup = await next.request(path + '/retry', submission(retry), 202);
  next.advance();
  assert.equal((await next.request('/jobs/' + followup.job_id)).counts.passed, 1);
  assert.equal(next.manager.cluster.get('sim-b').maintenance, false);
  assert.equal((await next.request(path)).items[1].error, 'WRITE_TIMEOUT');
  await next.close();
  unlinkSync(file);
});

test('FW3 negative self-test evidence stays available, cancellation keeps an in-flight writer reserved', async t => {
  const { manager, request, preview, advance } = await service(t);
  const targets = ['sim-a', 'sim-b', 'sim-c'];
  const fault = await preview({ target_ids: targets, scenario: 'self_test_failure' });
  const failed = await request('/deployments', submission(fault), 202);
  advance();
  const result = await request('/jobs/' + failed.job_id);
  assert.equal(result.items[1].steps.at(-1).evidence.fill_copy_ok, false);
  assert.equal(result.items[1].error, 'SELF_TEST_FAILED');
  assert.equal(result.items[2].phase, 'not_run');
  const plan = await preview({ target_ids: ['sim-b', 'sim-c'] });
  const job = await request('/deployments', submission(plan), 202);
  advance(3);
  const cancellation = await request('/jobs/' + job.job_id + '/cancel', {});
  assert.equal(cancellation.status, 'running');
  assert.equal(cancellation.cancel_requested, true);
  assert.equal(manager.router.status().confirmed_target, 'sim-b');
  await request('/sessions', { target_id: 'sim-a', role: 'console', queue: false }, 409);
  advance();
  const done = await request('/jobs/' + job.job_id);
  assert.equal(done.status, 'cancelled');
  assert.equal(done.counts.passed, 1);
  assert.equal(done.counts.not_run, 1);
  assert.equal(manager.router.status().owner, null);
});
