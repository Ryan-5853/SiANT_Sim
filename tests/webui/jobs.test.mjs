import { test } from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdirSync, unlinkSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { Arbiter } from '../../apps/manager/debug/arbiter.mjs';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { Queue } from '../../apps/manager/jobs/queue.mjs';
import { Journal } from '../../apps/manager/jobs/journal.mjs';
import { applyEvent, versionState } from '../../apps/webui/state.mjs';
import { focusedJob } from '../../apps/webui/jobs.mjs';

// This test double checks the sequence and injection boundary independently
// of the fixed FW3 CLI exercised by the Linux API/browser tests.
class Probe {
  calls = [];
  revision = 'demo-report';
  flash = { origin: 0x08000000, bytes: 524288, sector_bytes: 131072, reserved_sectors: [] };

  catalog() {
    return {
      build_id: 'cmd.043', part: 'STM32H723ZET6', firmware_revision: this.revision,
      capabilities: { board_id: 'h723-lab', revision: 'A' }, resources: { flash: this.flash },
    };
  }

  stage(phase, item, previous, fault) {
    const order = ['preflight', 'identity', 'writing', 'verify', 'reset', 'startup', 'self_test'];
    assert.equal(previous?.phase, order[order.indexOf(phase) - 1]);
    this.calls.push([phase, item.target_id]);
    const code = item.actual_uid && item.actual_uid !== item.expected_uid ? 'UID_MISMATCH' : fault || 'OK';
    const artifact = {
      simulated: true, deployable: false, part: item.part, node_id: item.node_id, target_id: item.target_id,
      profile: 'command', board_id: 'h723-lab', board_revision: 'A', build_id: 'cmd.043',
      image_sha256: String(item.node_id).repeat(64), flash: this.flash, affected_sectors: [0],
      image_bytes: 350, input_sha256: 'a'.repeat(64), format: 'siant-mock-text-v1',
    };
    return { ok: code === 'OK', code, evidence: { phase }, artifact };
  }
}

function rig(t, file) {
  const cluster = new Cluster();
  const firmware = new Probe();
  const journal = new Journal(file);
  const router = new Arbiter(cluster, undefined, journal);
  const queue = new Queue(cluster, router, { journal, firmware });
  t.after(() => journal.close());
  const preview = (data = {}) => queue.preview({
    target_ids: ['sim-a', 'sim-b', 'sim-c', 'sim-d'], profile: 'command', ...data,
  });
  const request = (plan, key = 'request-01') => ({
    preview_id: plan.preview_id, plan_digest: plan.plan_digest, idempotency_key: key,
  });
  function finish() {
    for (let attempt = 0; attempt < 60; attempt++) queue.tick();
  }
  return { cluster, router, queue, firmware, journal, preview, request, finish };
}

test('per-target deployments paginate beyond the dashboard, retain old jobs and survive a service restart', t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const path = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  t.after(() => unlinkSync(path));
  const { preview, request, queue, finish, journal, cluster } = rig(t, path);
  const submit = (name, n) => {
    const plan = preview({ target_ids: [name] });
    return queue.submit(request(plan, 'history-' + n)).job_id;
  };
  const ids = [submit('sim-a', 0)];
  finish();
  for (let i = 1; i < 27; i++) ids.push(submit('sim-a', i));
  const other = submit('sim-b', 28);
  assert.equal(cluster.jobs.length, 25);
  assert.equal(cluster.jobs.some(j => j.job_id === ids[0]), false);
  let before;
  const found = [];
  do {
    const page = queue.history('sim-a', before);
    assert.equal(page.total, 27);
    assert.equal(page.offset, found.length);
    assert.ok(page.deployments.length <= 8);
    found.push(...page.deployments.map(row => row.job_id));
    before = page.next;
  } while (before);
  assert.deepEqual(found, [...ids].reverse());
  assert.equal(queue.history('sim-a', ids[1]).deployments[0].phase, 'passed');
  assert.equal(queue.history('sim-a').deployments[0].phase, 'skipped');
  assert.throws(() => queue.history('sim-a', other), { code: 'NO_JOB' });
  assert.throws(() => queue.history('other'), { code: 'NO_TARGET' });
  journal.close();
  const next = rig(t, path);
  assert.equal(next.queue.history('sim-a').total, 27);
  assert.equal(next.queue.history('sim-a', ids[1]).deployments[0].job_id, ids[0]);
  assert.ok(next.queue.history('sim-a').routes.some(entry => entry.phase === 'released'));
  assert.equal(next.queue.history('sim-a').events.length, 0);
});

test('queued plans never renew a diagnostic receipt and exact fresh evidence gates a verified version', t => {
  const { cluster, queue, request, preview, finish } = rig(t);
  const target = cluster.get('sim-a');
  const state = () => versionState(target, cluster.clock());
  assert.equal(state(), 'build_only');
  const snapshot = cluster.snapshot();
  const before = cluster.recent('sim-a').observations;
  const plan = preview({ target_ids: ['sim-a'] });
  const job = queue.submit(request(plan));
  const events = cluster.replay(snapshot.service_id, snapshot.cursor);
  assert.ok(events.some(e => e.event_type === 'device.planned'));
  for (const event of events) assert.equal(applyEvent(snapshot, event), 'updated');
  assert.deepEqual(snapshot.targets[0].pending_update, { job_id: job.job_id, phase: 'queued', count: 1 });
  assert.deepEqual(snapshot.targets[0].fields, target.fields);
  assert.deepEqual(cluster.recent('sim-a').observations, before);
  assert.equal(state(), 'build_mismatch');
  finish();
  assert.equal(target.pending_update, null);
  assert.equal(state(), 'verified');
  assert.equal(versionState(target, cluster.clock() + 3600000), 'unknown');
  const observed = changes => cluster.observe('sim-a', 'diagnostic', changes);
  observed({ running_image_sha256: 'f'.repeat(64) });
  assert.equal(state(), 'digest_mismatch');
  observed({ running_image_sha256: target.planned_image_sha256, running_input_sha256: 'b'.repeat(64) });
  assert.equal(state(), 'digest_mismatch');
  observed({ running_input_sha256: target.planned_input_sha256, self_check: '模拟自检失败' });
  assert.equal(state(), 'failed');
  observed({ self_check: null });
  assert.equal(state(), 'unknown');
  cluster.observe('sim-a', 'report', { self_check: '模拟命令自检通过' });
  assert.equal(state(), 'unknown');
});

test('an old reservation stays accessible even after the recent list rotates', t => {
  const { cluster, router, preview, request, queue } = rig(t);
  const lease = router.acquire('sim-b', 'console');
  const list = [];
  for (let i = 0; i < 27; i++) {
    list.push(queue.submit(request(preview({ target_ids: ['sim-a'] }), 'queued-id-' + i)));
  }
  const pending = cluster.snapshot();
  assert.equal(pending.jobs.some(j => j.job_id === list[0].job_id), false);
  assert.equal(focusedJob(pending).job_id, list[0].job_id);
  assert.equal(focusedJob(pending).status, 'reserved');
  assert.deepEqual(pending.targets[0].pending_update, { job_id: list[0].job_id, phase: 'queued', count: 27 });
  queue.cancel(list[0].job_id);
  assert.deepEqual(cluster.get('sim-a').pending_update, { job_id: list[1].job_id, phase: 'queued', count: 26 });
  assert.equal(focusedJob(cluster.snapshot()).job_id, list[1].job_id);
  router.release(lease, lease.token);
  queue.tick();
  assert.equal(cluster.get('sim-a').pending_update.phase, 'identity');
  assert.equal(focusedJob(cluster.snapshot()).job_id, list[1].job_id);
});

test('activity streams only committed step indices, never raw job evidence, and groups identity alerts', t => {
  const { cluster, queue, journal, preview, request, finish } = rig(t);
  const baseline = cluster.snapshot();
  const received = [];
  cluster.on('event', e => {
    if (e.event_type === 'job.step') {
      const job = journal.history().find(row => row.job_id === e.job_id);
      const item = job.items.find(row => row.target_id === e.target_id);
      assert.equal(item.steps[e.payload.step-1].code, e.payload.code);
      assert.equal(job.revision, e.revision);
      assert.equal(e.payload.evidence, undefined);
    }
    received.push(e);
  });
  const job = queue.submit(request(preview({ scenario: 'wrong_uid' })));
  finish();
  const failures = queue.history('sim-b').events.filter(e => e.event_type === 'alert.raised');
  assert.deepEqual(failures.map(e => e.payload.source), ['job', 'router']);
  assert.equal(failures[0].payload.code, 'UID_MISMATCH');
  assert.equal(failures[0].job_id, job.job_id);
  const archived = queue.alerts('sim-b').records;
  assert.deepEqual(archived.map(row => row.source), ['job', 'router']);
  assert.ok(archived.every(row => row.job_id === job.job_id));
  assert.equal(queue.alerts('sim-a').records.length, 0);
  assert.equal(queue.history('sim-c').deployments[0].phase, 'not_run');
  const steps = received.filter(e => e.event_type === 'job.step' && e.target_id === 'sim-a');
  assert.deepEqual(steps.map(e => e.payload.phase), queue.get(job.job_id).items[0].steps.map(s => s.phase));
  for (const e of received) assert.equal(applyEvent(baseline, e), 'updated');
  assert.equal(applyEvent(baseline, received.at(-1)), 'duplicate');
  assert.equal(baseline.cursor, String(cluster.cursor));
});

test('frozen board expansion, duplicate prevention, unsupported profiles, stale plans and changed mapping', t => {
  const { preview, request, queue, cluster, firmware } = rig(t);
  const plan = preview({ board_ids: ['B04', 'B01', 'B01'] });
  assert.deepEqual(plan.items.map(i => i.target_id), ['sim-a', 'sim-b', 'sim-c', 'sim-d', 'sim-e']);
  assert.equal(new Set(plan.items.map(i => i.artifact.image_sha256)).size, 5);
  plan.items.pop();
  assert.equal(queue.submit(request(plan)).items.length, 5);
  assert.equal(queue.submit(request(plan)).job_id, cluster.jobs[0].job_id);
  assert.throws(() => queue.submit(request(plan, 'another-id')), { code: 'SUBMITTED' });
  assert.throws(() => queue.submit(request(preview())), { code: 'IDEMPOTENCY_CONFLICT' });
  assert.throws(() => preview({ target_ids: ['sim-a', 'board-real'] }), { code: 'INVALID_PLAN' });
  assert.throws(() => preview({ profile: 'inference' }), { code: 'INVALID_PLAN' });
  assert.throws(() => preview({ target_ids: [] }), { code: 'INVALID_PLAN' });
  const second = preview();
  firmware.revision = 'changed';
  assert.throws(() => queue.submit(request(second, 'changed-firmware')), { code: 'FIRMWARE_CHANGED' });
  firmware.revision = 'demo-report';
  cluster.get('sim-b').expected_uid = 'replacement';
  assert.throws(() => queue.submit(request(second, 'changed-map')), { code: 'MAPPING_CHANGED' });
  firmware.flash.reserved_sectors = [0];
  assert.throws(() => preview(), { code: 'INCOMPATIBLE' });
});

test('confirmed skips require fresh matching image, inputs and self-check at submission', t => {
  const { preview, request, queue, cluster, finish, firmware } = rig(t);
  const targets = { target_ids: ['sim-a'] };
  queue.submit(request(preview(targets)));
  finish();
  const target = cluster.get('sim-a');
  const old = structuredClone(target.fields);
  for (const [key, value] of [
    ['running_image_sha256', 'f'.repeat(64)], ['running_input_sha256', 'b'.repeat(64)],
    ['self_check', '模拟自检失败'], ['running_build', null],
  ]) {
    target.fields = structuredClone(old);
    const before = preview(targets);
    assert.equal(before.items[0].skip, true);
    cluster.observe('sim-a', 'diagnostic', { [key]: value });
    assert.throws(() => queue.submit(request(before, 'fresh-plan')), { code: 'PLAN_CHANGED' });
    assert.equal(preview(targets).items[0].skip, false);
  }
  target.fields = old;
  const plan = preview(targets);
  target.fields.self_check.received_at_ms -= target.fields.self_check.ttl_ms;
  assert.throws(() => queue.submit(request(plan, 'expired-skip')), { code: 'PLAN_CHANGED' });
  finish();
  assert.equal(firmware.calls.filter(([phase]) => phase === 'writing').length, 1);
});

test('A runs while B owns the terminal, C reserves the route, polling and terminals wait until C passes', t => {
  const { queue, router, cluster, preview, request, finish, firmware } = rig(t);
  const s = cluster.snapshot();
  const b = router.acquire('sim-b', 'console');
  const job = queue.submit(request(preview({ target_ids: ['sim-c'] })));
  queue.tick();
  assert.equal(router.status().waiting_job.target_id, 'sim-c');
  assert.equal(router.status().confirmed_target, 'sim-b');
  assert.equal(router.refresh('sim-c').queued, true);
  cluster.hostTick();
  assert.equal(cluster.get('sim-a').fields.progress.value, 19);
  router.release(b, b.token);
  assert.throws(() => router.acquire('sim-a', 'console'), { code: 'BUSY' });
  queue.tick();
  const before = router.status().generation;
  for (const phase of ['identity', 'writing', 'verify', 'reset', 'startup', 'self_test']) {
    assert.equal(queue.get(job.job_id).items[0].phase, phase);
    assert.equal(router.status().confirmed_target, 'sim-c');
    assert.equal(router.status().generation, before);
    assert.equal(router.status().owner, 'deployment');
    assert.throws(() => router.acquire('sim-b', 'console'), { code: 'BUSY' });
    router.tick();
    queue.tick();
  }
  finish();
  assert.equal(queue.get(job.job_id).counts.passed, 1);
  assert.equal(router.status().owner, null);
  assert.equal(cluster.get('sim-c').fields.running_build.value, 'cmd.043');
  assert.equal(firmware.calls.filter(([phase]) => phase === 'writing').length, 1);
  for (const event of cluster.history) assert.equal(applyEvent(s, event), 'updated');
  assert.deepEqual(s.jobs, cluster.jobs);
  assert.equal(preview({ target_ids: ['sim-c'] }).items[0].skip, true);
});

test('second identity mismatch stops group before writing, blocks retry and needs explicit read-only review', t => {
  const { queue, router, preview, request, finish, firmware } = rig(t);
  const job = queue.submit(request(preview({ scenario: 'wrong_uid' })));
  finish();
  const result = queue.get(job.job_id);
  assert.equal(result.status, 'needs_review');
  assert.deepEqual(result.items.map(i => i.writes), [1, 0, 0, 0]);
  assert.deepEqual(result.items.map(i => i.phase), ['passed', 'review', 'not_run', 'not_run']);
  assert.equal(result.items[1].error, 'UID_MISMATCH');
  assert.equal(router.status().fault.actual_uid, 'DEMO-UID-MISMATCH');
  assert.throws(() => router.acquire('sim-a', 'console'));
  assert.throws(() => preview(), { code: 'QUARANTINED' });
  assert.throws(() => queue.review(job.job_id, {}), { code: 'REVIEW_REQUIRED' });
  queue.review(job.job_id, { confirmed: true, plan_digest: job.plan_digest });
  assert.equal(router.status().fault, null);
  assert.equal(firmware.calls.filter(([phase]) => phase === 'writing').length, 1);
  assert.throws(() => preview({ retry_of: job.job_id, target_ids: ['sim-a'] }), { code: 'NOT_RETRYABLE' });
  const retry = preview({ retry_of: job.job_id, target_ids: ['sim-b', 'sim-c', 'sim-d'] });
  const next = queue.submit(request(retry, 'retry-second'), job.job_id);
  finish();
  assert.equal(queue.get(next.job_id).counts.passed, 3);
  assert.equal(queue.get(job.job_id).items[1].error, 'UID_MISMATCH');
});

test('safe cancellation stops queued work; writing through self-test retains its route and actual outcome', t => {
  const { queue, router, preview, request, finish } = rig(t);
  const early = queue.submit(request(preview()));
  queue.tick();
  queue.cancel(early.job_id);
  queue.tick();
  assert.equal(queue.get(early.job_id).counts.not_run, 4);
  const job = queue.submit(request(preview(), 'cancel-after-write'));
  for (let i = 0; i < 3; ++i) queue.tick();
  assert.equal(queue.get(job.job_id).items[0].writes, 1);
  queue.cancel(job.job_id);
  assert.equal(router.status().confirmed_target, 'sim-a');
  assert.equal(queue.get(job.job_id).counts.not_run, 3);
  finish();
  assert.equal(queue.get(job.job_id).status, 'cancelled');
  assert.equal(queue.get(job.job_id).counts.passed, 1);
  assert.equal(router.status().owner, null);
});

test('failed self-check is not mistaken for a verified version, only the selected failed target retries', t => {
  const { queue, preview, request, finish } = rig(t);
  const job = queue.submit(request(preview({ scenario: 'self_test_failure' })));
  finish();
  const failed = queue.get(job.job_id);
  assert.deepEqual(failed.items.map(i => i.phase), ['passed', 'failed', 'not_run', 'not_run']);
  assert.equal(failed.items[1].error, 'SELF_TEST_FAILED');
  const retry = preview({ retry_of: job.job_id, target_ids: ['sim-b'] });
  assert.equal(retry.items[0].skip, false);
  const second = queue.submit(request(retry, 'retry-self-test'), job.job_id);
  finish();
  assert.equal(queue.get(second.job_id).counts.passed, 1);
});

test('a cancelled retry cannot put a previously failed node back in service', t => {
  const { cluster, queue, router, preview, request, finish } = rig(t);
  const initial = queue.submit(request(preview({ scenario: 'self_test_failure' })));
  finish();
  assert.equal(cluster.get('sim-b').maintenance, true);
  const plan = preview({ retry_of: initial.job_id, target_ids: ['sim-b'] });
  const retry = queue.submit(request(plan, 'retry-cancel'), initial.job_id);
  queue.tick();
  queue.cancel(retry.job_id);
  queue.tick();
  assert.equal(queue.get(retry.job_id).status, 'cancelled');
  assert.equal(cluster.get('sim-b').maintenance, true);
  assert.throws(() => router.acquire('sim-b', 'console'), { code: 'UNSUPPORTED' });
  queue.submit(request(preview({ target_ids: ['sim-b'] }), 'retry-complete'));
  finish();
  assert.equal(cluster.get('sim-b').maintenance, false);
});

test('maintenance waits for command, DMA, windows and dependencies before selecting an update route', t => {
  const { cluster, queue, router, preview, request, finish } = rig(t);
  const lease = cluster.host.submit('sim-a', ['command', 'dma', 'window', 'dependency']);
  const job = queue.submit(request(preview({ target_ids: ['sim-a'] })));
  const item = () => queue.get(job.job_id).items[0];
  queue.tick();
  assert.equal(item().phase, 'draining');
  assert.equal(cluster.get('sim-a').host.state, 'draining');
  assert.equal(cluster.host.submit('sim-a'), null);
  assert.equal(cluster.host.complete({ ...lease, target_id: 'sim-b' }, 'command'), false);
  assert.equal(cluster.host.complete({ ...lease, service_id: 'old' }, 'command'), false);
  assert.equal(cluster.host.complete({ ...lease, generation: '0' }, 'command'), false);
  for (const kind of ['command', 'window', 'dependency']) {
    assert.equal(cluster.host.complete(lease, kind), true);
    assert.equal(cluster.host.complete(lease, kind), false);
    queue.tick();
    assert.equal(item().phase, 'draining');
    assert.equal(router.adapter.history.length, 0);
    assert.throws(() => router.hold(job.job_id, 'sim-a'), { code: 'HOST_PENDING' });
  }
  assert.deepEqual(cluster.host.inspect('sim-a').pending, { command: 0, dma: 1, window: 0, dependency: 0 });
  assert.equal(cluster.host.complete(lease, 'dma'), true);
  queue.tick();
  assert.equal(item().phase, 'identity');
  assert.equal(router.status().confirmed_target, 'sim-a');
  assert.equal(cluster.get('sim-a').host.state, 'maintenance');
  assert.equal(cluster.host.complete(lease, 'dma'), false);
  assert.equal(cluster.host.submit('sim-a'), null);
  finish();
  assert.equal(item().phase, 'passed');
  assert.equal(cluster.get('sim-a').host.state, 'host');
  assert.ok(cluster.host.submit('sim-a'));
  const evidence = item().steps.find(step => step.phase === 'draining' && step.code === 'OK').evidence;
  assert.equal(evidence.simulated, true);
  assert.deepEqual(evidence.pending, { command: 0, dma: 0, window: 0, dependency: 0 });
});

test('drain cancellation leaves existing callbacks valid but a deadline blocks route acquisition', t => {
  const { cluster, queue, router, preview, request } = rig(t);
  const pending = cluster.host.submit('sim-e');
  const first = queue.submit(request(preview({ target_ids: ['sim-e'] })));
  queue.tick();
  queue.cancel(first.job_id);
  queue.tick();
  assert.equal(queue.get(first.job_id).status, 'cancelled');
  assert.equal(cluster.get('sim-e').maintenance, false);
  assert.equal(cluster.host.complete(pending, 'command'), true);
  assert.equal(router.adapter.history.length, 0);
  cluster.host.availability('sim-e', false);
  assert.throws(() => cluster.refresh('sim-e'), { code: 'HOST_UNAVAILABLE' });
  const second = queue.submit(request(preview({ target_ids: ['sim-e'] }), 'drain-timeout'));
  queue.tick();
  const started = queue.get(second.job_id).items[0].drain_started_ms;
  cluster.clock = () => started + 15000;
  queue.tick();
  assert.equal(queue.get(second.job_id).items[0].error, 'HOST_TIMEOUT');
  assert.equal(cluster.get('sim-e').maintenance, true);
  assert.equal(router.adapter.history.length, 0);
  cluster.host.availability('sim-e', true);
  assert.equal(cluster.get('sim-e').host.state, 'maintenance');
  assert.equal(cluster.host.submit('sim-e'), null);
});

test('losing host maintenance after selection stops dispatch and blocks review until synchronized', t => {
  const { cluster, queue, router, preview, request, firmware } = rig(t);
  const job = queue.submit(request(preview({ target_ids: ['sim-a', 'sim-b'] })));
  queue.tick();
  queue.tick();
  cluster.host.availability('sim-a', false);
  queue.tick();
  const result = queue.get(job.job_id);
  assert.equal(result.status, 'needs_review');
  assert.equal(firmware.calls.some(([phase]) => phase === 'writing'), false);
  assert.equal(router.status().fault.job_id, job.job_id);
  const review = () => queue.review(job.job_id, { confirmed: true, plan_digest: job.plan_digest });
  assert.throws(review, { code: 'HOST_PENDING' });
  cluster.host.availability('sim-a', true);
  review();
  assert.equal(router.status().fault, null);
  assert.equal(cluster.get('sim-a').maintenance, true);
});

test('reopening a quarantined job keeps its original incidents and audit checkpoint without repeated alerts', t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const path = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  const first = rig(t, path);
  const job = first.queue.submit(first.request(first.preview({ scenario: 'wrong_uid' })));
  first.finish();
  const incidents = first.queue.alerts('sim-b').records;
  const routes = first.journal.routes();
  assert.ok(incidents.some(row => row.code === 'UID_MISMATCH'));
  first.journal.close();
  for (let round = 0; round < 2; round++) {
    const restored = rig(t, path);
    assert.equal(restored.router.status().fault.job_id, job.job_id);
    assert.equal(restored.queue.get(job.job_id).status, 'needs_review');
    assert.deepEqual(restored.queue.alerts('sim-b').records, incidents);
    assert.deepEqual(restored.journal.routes(), routes);
    assert.throws(() => restored.queue.recoverRouter({ confirmed: true }), { code: 'REVIEW_REQUIRED' });
    if (round === 1) {
      restored.queue.review(job.job_id, { confirmed: true, plan_digest: job.plan_digest });
      assert.equal(restored.router.status().fault, null);
    }
    restored.journal.close();
  }
  unlinkSync(path);
});

test('SQLite restart retains idempotency and prevents replay of unknown work or a switch to another target', t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const path = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  const first = rig(t, path);
  const request = first.request(first.preview());
  const job = first.queue.submit(request);
  assert.throws(() => new Journal(path), /locked/);
  for (let i = 0; i < 3; ++i) first.queue.tick();
  first.journal.close();
  const next = rig(t, path);
  const restored = next.queue.get(job.job_id);
  assert.equal(restored.status, 'needs_review');
  assert.equal(next.router.status().fault.job_id, job.job_id);
  assert.throws(() => next.router.recover(), { code: 'REVIEW_REQUIRED' });
  assert.throws(() => next.queue.recoverRouter({ confirmed: true }), { code: 'REVIEW_REQUIRED' });
  assert.equal(restored.items[0].writes, 1);
  assert.equal(restored.items[0].error, 'RESTART_UNKNOWN');
  assert.equal(next.queue.submit(request).job_id, job.job_id);
  next.finish();
  assert.deepEqual(next.firmware.calls, []);
  assert.equal(next.router.adapter.history.length, 0);
  next.queue.review(job.job_id, { confirmed: true, plan_digest: job.plan_digest });
  assert.equal(next.queue.get(job.job_id).items[0].phase, 'failed');
  assert.equal(next.queue.get(job.job_id).counts.not_run, 3);
  next.journal.close();
  unlinkSync(path);
});

test('restart between acquiring a job route and first identity checkpoint is reviewed in the original job', t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const path = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  const first = rig(t, path);
  const job = first.queue.submit(first.request(first.preview()));
  const id = job.items[0].target_id;
  first.cluster.maintenance(id, true);
  first.router.hold(job.job_id, id);
  first.journal.close();
  const next = rig(t, path);
  assert.equal(next.queue.get(job.job_id).status, 'needs_review');
  assert.equal(next.router.status().fault.job_id, job.job_id);
  assert.throws(() => next.queue.recoverRouter({ confirmed: true }), { code: 'REVIEW_REQUIRED' });
  next.finish();
  assert.deepEqual(next.firmware.calls, []);
  next.queue.review(job.job_id, { confirmed: true, plan_digest: job.plan_digest });
  assert.equal(next.queue.get(job.job_id).items[0].writes, 0);
  assert.equal(next.queue.get(job.job_id).items[0].phase, 'failed');
  assert.equal(next.router.status().fault, null);
  next.journal.close();
  unlinkSync(path);
});
