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
  size = 350;
  sectors = [0];
  flash = { origin: 0x08000000, bytes: 524288, device_bytes: 524288, sector_bytes: 131072, reserved_sectors: [] };

  catalog() {
    return {
      build_id: 'cmd.043', part: 'STM32H723ZET6', firmware_revision: this.revision,
      capabilities: { board_id: 'h723-lab', revision: 'A', synthetic: true, deployable: false,
        hardware_verified: false, profile: 'command', data_port: false, isa: '0.1', max_batch: 16,
        ops: ['NOP','HALT','RESET','REPORT','COPY','FILL'],
        pools: { axi: { bytes: 262144 }, dtcm: { bytes: 98304 } } }, resources: { flash: this.flash },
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
      image_sha256: String(item.node_id).repeat(64), flash: this.flash, affected_sectors: [...this.sectors],
      image_bytes: this.size, input_sha256: 'a'.repeat(64), format: 'siant-mock-text-v1',
    };
    const evidence = {
      phase, code, ok: code === 'OK', node_id: item.node_id, target_id: item.target_id,
      image_sha256: artifact.image_sha256, build_id: artifact.build_id, generation: Number(item.generation ?? 0),
      simulated: true, hardware_verified: false,
    };
    if (phase === 'preflight') Object.assign(evidence, {
      identity_pending: true, affected_sectors: [...artifact.affected_sectors],
    });
    if (phase === 'identity') Object.assign(evidence, {
      probe: 'DEMO-PROBE', expected_uid: item.expected_uid, actual_uid: item.actual_uid, part: item.part,
      board_revision: item.board_revision, flash_bytes: this.flash.device_bytes, partition: '00', matches: 1, boost: false,
    });
    if (phase === 'writing') Object.assign(evidence, { write_started: true, write_completed: true,
      bytes_written: artifact.image_bytes, affected_sectors: artifact.affected_sectors });
    if (phase === 'reset') evidence.reset_completed = true;
    if (phase === 'verify') Object.assign(evidence, { content_verified: true, readback_sha256: artifact.image_sha256 });
    if (phase === 'startup') Object.assign(evidence, { startup_observed: true, running_build: artifact.build_id });
    if (phase === 'self_test') Object.assign(evidence, { profile: 'command', command_passed: code === 'OK',
      fill_copy_ok: true, bad_crc_dropped: true, next_frame_accepted: true,
      report: { node_id: item.node_id, state: 'IDLE', axi_bytes: 262144, dtcm_bytes: 98304 } });
    return { ok: code === 'OK', code, evidence, artifact };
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

test('a backwards clock cannot create a fresh skip, enlarge a preview or block an idempotent receipt', t => {
  const { queue, preview, request, cluster, finish, firmware } = rig(t);
  const targets = { target_ids: ['sim-a'] };
  const initial = request(preview(targets));
  const job = queue.submit(initial);
  finish();
  const target = cluster.get('sim-a');
  const valid = preview(targets);
  assert.equal(valid.items[0].skip, true);
  const before = valid.issued_ms - 1;
  cluster.clock = () => before;
  assert.throws(() => queue.submit(request(valid, 'clock-rollback')), { code: 'EXPIRED' });
  assert.equal(queue.submit(initial).job_id, job.job_id);
  cluster.clock = () => valid.issued_ms;
  target.fields.self_check.received_at_ms = valid.issued_ms + 1;
  assert.equal(versionState(target, cluster.clock()), 'unknown');
  assert.throws(() => preview(targets), { code: 'CLOCK_CHANGED' });
  assert.throws(() => queue.submit(request(valid, 'future-evidence')), { code: 'CLOCK_CHANGED' });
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

test('Flash coverage follows a continuous text image through every sector boundary', t => {
  const sector = 131072;
  for (const [size, sectors] of [[1,[0]], [sector,[0]], [sector + 1,[0,1]],
    [2 * sector,[0,1]], [4 * sector,[0,1,2,3]]]) {
    const { queue, preview, request, finish, firmware } = rig(t);
    Object.assign(firmware, { size, sectors });
    const id = queue.submit(request(preview({ target_ids: ['sim-a'] }))).job_id;
    finish();
    const item = queue.get(id).items[0];
    assert.equal(item.phase, 'passed');
    assert.deepEqual(item.preflight.affected_sectors, sectors);
    assert.deepEqual(item.steps.find(s => s.phase === 'writing').evidence.affected_sectors, sectors);
  }
  for (const [size, sectors] of [[1,[]], [1,[1]], [1,[0,0]], [sector,[0,1]], [sector + 1,[0]],
    [sector + 1,[1,0]], [sector + 1,[0,2]], [sector + 1,[0,'1']], [sector + 1,[0,1,1]]]) {
    const { preview, firmware, router } = rig(t);
    Object.assign(firmware, { size, sectors });
    assert.throws(() => preview({ target_ids: ['sim-a'] }), { code: 'INCOMPATIBLE' });
    assert.deepEqual(firmware.calls, [['preflight','sim-a']]);
    assert.equal(router.adapter.history.length, 0);
  }
  for (const invalid of [{ origin: 0x08020000 }, { sector_bytes: 0 }, { sector_bytes: sector / 2 },
    { bytes: sector + 1 }, { device_bytes: 1048576 }, { bytes: sector, reserved_sectors: [1,1] },
    { bytes: sector, reserved_sectors: [4] }, { bytes: sector, reserved_sectors: ['1'] },
    { bytes: 2 * sector, reserved_sectors: [1] }]) {
    const { preview, firmware } = rig(t);
    Object.assign(firmware.flash, invalid);
    assert.throws(() => preview({ target_ids: ['sim-a'] }), { code: 'INCOMPATIBLE' });
  }
});

test('inconsistent preflight evidence cannot issue a plan or release a quarantined route', t => {
  const { queue, router, preview, request, finish, firmware, cluster } = rig(t);
  const stage = firmware.stage.bind(firmware);
  let patch;
  firmware.stage = (...args) => {
    const result = stage(...args);
    if (args[0] === 'preflight') Object.assign(result.evidence, patch);
    return result;
  };
  for (const invalid of [{ affected_sectors: [1] }, { identity_pending: false }, { generation: 1 },
    { target_id: 'sim-e' }, { build_id: 'wrong' }]) {
    patch = invalid;
    assert.throws(() => preview({ target_ids: ['sim-a'] }), { code: 'COMMAND_EVIDENCE' });
  }
  patch = {};
  const job = queue.submit(request(preview({ target_ids: ['sim-a','sim-b'], scenario: 'wrong_uid' })));
  finish();
  const data = { confirmed: true, plan_digest: job.plan_digest };
  const fault = router.status().fault;
  const calls = firmware.calls.length;
  patch = { affected_sectors: [2] };
  assert.throws(() => queue.review(job.job_id, data), { code: 'COMMAND_EVIDENCE' });
  assert.deepEqual(firmware.calls.slice(calls), [['preflight','sim-b']]);
  assert.deepEqual(router.status().fault, fault);
  assert.equal(cluster.host.submit('sim-b'), null);
  patch = {};
  queue.review(job.job_id, data);
  assert.equal(router.status().fault, null);
  assert.equal(queue.get(job.job_id).items[1].writes, 0);
});

test('reserved sectors shrink the application without changing the device identity', t => {
  const { queue, firmware, request, preview, finish, cluster } = rig(t);
  const target = { target_ids: ['sim-a'] };
  Object.assign(firmware.flash, { bytes: 262144, reserved_sectors: [2, 3] });
  const id = queue.submit(request(preview(target))).job_id;
  finish();
  const item = queue.get(id).items[0];
  assert.equal(item.writes, 1);
  assert.equal(item.steps.find(s => s.phase === 'identity').evidence.flash_bytes, 524288);
  assert.equal(item.artifact.flash.bytes, 262144);
  assert.equal(versionState(cluster.get('sim-a'), cluster.clock()), 'verified');

  const baseline = firmware.stage.bind(firmware);
  for (const invalid of [{ image_bytes: 262145 }, { affected_sectors: [0, 2] }]) {
    firmware.stage = (...args) => {
      const result = baseline(...args);
      Object.assign(result.artifact, invalid);
      return result;
    };
    assert.throws(() => preview({ target_ids: ['sim-b'] }), { code: 'INCOMPATIBLE' });
  }
  firmware.stage = baseline;
  for (const total of [undefined, 131072]) {
    firmware.flash.device_bytes = total;
    assert.throws(() => preview({ target_ids: ['sim-b'] }), { code: 'INCOMPATIBLE' });
  }
});

test('an application length reported as the physical capacity is rejected before writing', t => {
  const { queue, firmware, request, preview, finish, cluster } = rig(t);
  Object.assign(firmware.flash, { bytes: 262144, reserved_sectors: [2, 3] });
  const stage = firmware.stage.bind(firmware);
  firmware.stage = (...args) => {
    const result = stage(...args);
    if (args[0] === 'identity') result.evidence.flash_bytes = firmware.flash.bytes;
    return result;
  };
  const id = queue.submit(request(preview({ target_ids: ['sim-a'] }))).job_id;
  finish();
  const item = queue.get(id).items[0];
  assert.equal(item.error, 'COMMAND_EVIDENCE');
  assert.equal(item.writes, 0);
  assert.equal(firmware.calls.at(-1)[0], 'identity');
  assert.equal(cluster.host.submit('sim-a'), null);
});

test('a successful flag cannot override contradictory readback, identity or pool evidence during admission', t => {
  for (const [phase, corrupt] of [
    ['verify', e => e.readback_sha256 = 'b'.repeat(64)],
    ['identity', e => e.actual_uid = 'DEMO-UID-OTHER'],
    ['identity', e => e.probe = 'DEMO-OTHER'],
    ['identity', (_, a) => a.affected_sectors = [1]],
    ['identity', e => e.generation = String(e.generation)],
    ['writing', e => e.affected_sectors = [0,1]],
    ['writing', (_, a) => a.affected_sectors = [2]],
    ['writing', e => e.bytes_written++],
    ['writing', e => e.write_completed = false],
    ['reset', e => e.reset_completed = false],
    ['startup', e => e.running_build = 'old'],
    ['self_test', e => e.report.axi_bytes = 0],
    ['self_test', e => e.report.node_id = 11],
    ['self_test', e => e.command_passed = false],
  ]) {
    const { cluster, queue, firmware, request, preview, finish } = rig(t);
    const original = firmware.stage.bind(firmware);
    firmware.stage = (...args) => {
      const result = original(...args);
      if (args[0] === phase) corrupt(result.evidence, result.artifact);
      return result;
    };
    const id = queue.submit(request(preview({ target_ids: ['sim-a'] }))).job_id;
    finish();
    const item = queue.get(id).items[0];
    assert.equal(item.error, 'COMMAND_EVIDENCE');
    assert.equal(item.phase, 'review');
    if (phase === 'identity') assert.equal(item.writes, 0);
    if (phase === 'writing') assert.equal(item.write_unknown, true);
    assert.equal(firmware.calls.at(-1)[0], phase);
    assert.equal(item.admission, undefined);
    assert.equal(cluster.host.submit('sim-a'), null);
    assert.notEqual(versionState(cluster.get('sim-a'), cluster.clock()), 'verified');
  }
});

function waitingForHost(t, file) {
  const kit = rig(t, file);
  const { cluster, queue, request, preview, finish } = kit;
  cluster.host.allowAdmission('sim-a', false);
  const requestBody = request(preview({ target_ids: ['sim-a','sim-b'] }));
  const id = queue.submit(requestBody).job_id;
  finish();
  const job = queue.get(id);
  assert.equal(job.status, 'awaiting_host');
  const confirmation = { service_id: cluster.serviceId, revision: job.revision, confirmed: true, plan_digest: job.plan_digest };
  return { ...kit, id, confirmation, requestBody, job };
}

test('admission waits for the Host after releasing the route and never replays a write or old execution', t => {
  const { id, confirmation, requestBody, job, cluster, queue, router, firmware, journal, preview } = waitingForHost(t);
  const target = cluster.get('sim-a');
  assert.equal(target.maintenance, true);
  assert.equal(job.counts.awaiting_host, 1);
  assert.equal(job.counts.review, 0);
  assert.equal(job.counts.not_run, 1);
  assert.equal(target.pending_update.phase, 'awaiting_host');
  assert.equal(target.fields.task, undefined);
  assert.equal(target.fields.state, undefined);
  assert.equal(cluster.host.submit('sim-a'), null);
  assert.equal(router.status().owner, null);
  assert.equal(router.status().fault, null);
  assert.equal(queue.submit(requestBody).job_id, id);
  assert.throws(() => preview({ target_ids: ['sim-a'] }), { code: 'HOST_ADMISSION' });
  assert.throws(() => queue.admit(id, confirmation), { code: 'HOST_DENIED' });
  assert.throws(() => queue.review(id, confirmation), { code: 'REVIEW_REQUIRED' });
  cluster.host.allowAdmission('sim-a', true);
  for (const change of [{ service_id: 'old' }, { revision: '0' }, { confirmed: false }, { plan_digest: 'old' }]) {
    assert.throws(() => queue.admit(id, { ...confirmation, ...change }), { code: 'STALE_ADMISSION' });
  }
  const terminal = router.acquire('sim-b', 'console');
  const calls = firmware.calls.length;
  const selects = router.adapter.history.length;
  const save = journal.save;
  journal.save = () => { throw new Error('mock storage full'); };
  assert.throws(() => queue.admit(id, confirmation), /mock storage full/);
  journal.save = save;
  assert.equal(queue.get(id).status, 'awaiting_host');
  assert.equal(target.maintenance, true);
  const resumed = queue.admit(id, confirmation);
  assert.equal(resumed.status, 'stopped');
  assert.equal(resumed.items[0].phase, 'passed');
  assert.equal(resumed.items[0].admission.accepted, true);
  assert.equal(resumed.items[0].writes, 1);
  assert.equal(resumed.items[1].phase, 'not_run');
  assert.equal(firmware.calls.length, calls);
  assert.equal(router.adapter.history.length, selects);
  assert.equal(router.status().confirmed_target, 'sim-b');
  assert.equal(target.maintenance, false);
  assert.equal(target.fields.state.value, 'IDLE');
  cluster.hostTick();
  assert.equal(target.fields.progress, undefined);
  assert.equal(target.fields.task, undefined);
  assert.equal(target.pending_update, null);
  assert.ok(cluster.host.submit('sim-a'));
  assert.throws(() => queue.admit(id, confirmation), { code: 'STALE_ADMISSION' });
  assert.throws(() => preview({ target_ids: ['sim-a'], retry_of: id }), { code: 'NOT_RETRYABLE' });
  assert.equal(preview({ target_ids: ['sim-b'], retry_of: id }).items.length, 1);
  router.release(terminal, terminal.token);
});

test('Host admission rejects expired, replaced or invalid observations and incompatible capabilities', t => {
  for (const [expected, mutate] of [
    ['ADMISSION_EXPIRED', ({ cluster, job }) => { cluster.clock = () => job.items[0].admission.expires_ms; }],
    ['ADMISSION_EXPIRED', ({ cluster, job }) => { cluster.clock = () => job.items[0].admission.observed_at_ms - 1; }],
    ['ADMISSION_EXPIRED', ({ cluster }) => { cluster.maintenance('sim-a', false); cluster.maintenance('sim-a', true); }],
    ['COMMAND_EVIDENCE', ({ cluster }) => cluster.observe('sim-a', 'diagnostic', { running_image_sha256: 'f'.repeat(64) })],
    ['COMMAND_EVIDENCE', ({ firmware }) => { firmware.revision = 'new-revision'; }],
    ['MAPPING_CHANGED', ({ cluster }) => { cluster.get('sim-a').mcu_slot = 'U5'; }],
  ]) {
    const kit = waitingForHost(t);
    kit.cluster.host.allowAdmission('sim-a', true);
    mutate(kit);
    assert.throws(() => kit.queue.admit(kit.id, kit.confirmation), { code: expected });
    assert.equal(kit.cluster.get('sim-a').maintenance, true);
    assert.equal(kit.queue.get(kit.id).items[0].writes, 1);
    assert.equal(kit.router.adapter.history.length, 1);
  }
});

test('restart rejects stale preflight sectors before draining the Host or selecting a route', t => {
  const { queue, firmware, preview, request, journal } = rig(t);
  const id = queue.submit(request(preview({ target_ids: ['sim-a'] }))).job_id;
  const [job] = journal.history();
  job.items[0].preflight.affected_sectors = [2];
  job.items[0].steps[0].evidence.affected_sectors = [2];
  journal.save(job);
  const cluster = new Cluster(), router = new Arbiter(cluster, undefined, journal);
  const resumed = new Queue(cluster, router, { journal, firmware });
  resumed.tick();
  const item = resumed.get(id).items[0];
  assert.equal(item.phase, 'failed');
  assert.equal(item.error, 'COMMAND_EVIDENCE');
  assert.equal(item.writes, 0);
  assert.deepEqual(firmware.calls, [['preflight','sim-a']]);
  assert.equal(router.adapter.history.length, 0);
  assert.equal(cluster.get('sim-a').maintenance, false);
});

test('restart restores only coherent command receipts in journal order without changing audit or invoking tools', t => {
  const { queue, preview, request, journal, cluster, finish } = rig(t);
  const target = { target_ids: ['sim-a'] };
  for (const key of ['history-1','history-2']) {
    cluster.observe('sim-a', 'diagnostic', { self_check: '模拟自检失败' });
    queue.submit(request(preview(target), key));
    finish();
  }
  const history = journal.history();
  assert.deepEqual(history.map(job => job.items[0].phase), ['passed','passed']);
  const offline = { catalog: () => assert.fail('read catalog'), stage: () => assert.fail('ran firmware') };
  for (const [index, phase] of [[-1], [0,'writing'], [1,'writing'], [1,'identity'], [1,'preflight']]) {
    const records = structuredClone(history);
    if (phase) {
      const item = records[index].items[0];
      const receipt = item.steps.find(s => s.phase === phase).evidence;
      if (phase === 'identity') receipt.probe = 'DEMO-OTHER';
      else receipt.affected_sectors = [1];
    }
    for (const record of records) journal.save(record);
    const current = new Cluster(), router = new Arbiter(current, undefined, journal);
    const resumed = new Queue(current, router, { journal, firmware: offline });
    const restored = current.get('sim-a');
    assert.equal(restored.maintenance, index === 1);
    assert.equal(versionState(restored, current.clock()), index === 1 ? 'unknown' : 'verified');
    assert.equal(!!current.host.submit('sim-a'), index !== 1);
    assert.equal(router.adapter.history.length, 0);
    assert.deepEqual(journal.history(), records);
    assert.equal(resumed.get(history[1].job_id).items[0].phase, 'passed');
  }
});

test('restart retains an unconsumed admission as history but never treats it as current authority', t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const path = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  const original = waitingForHost(t, path);
  original.journal.close();
  const restored = rig(t, path);
  const target = restored.cluster.get('sim-a');
  const data = { ...original.confirmation, service_id: restored.cluster.serviceId };
  assert.throws(() => restored.queue.admit(original.id, data), { code: 'ADMISSION_EXPIRED' });
  restored.finish();
  assert.equal(target.maintenance, true);
  assert.equal(target.fields.progress, undefined);
  assert.equal(target.fields.task, undefined);
  assert.equal(restored.queue.get(original.id).status, 'awaiting_host');
  assert.equal(restored.router.status().fault, null);
  assert.equal(restored.router.adapter.history.length, 0);
  assert.deepEqual(restored.firmware.calls, []);
  restored.journal.close();
  unlinkSync(path);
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

test('a backwards clock while draining keeps maintenance active without selecting or writing', t => {
  const { cluster, queue, router, preview, request, firmware } = rig(t);
  cluster.host.availability('sim-e', false);
  const job = queue.submit(request(preview({ target_ids: ['sim-e'] })));
  queue.tick();
  const started = queue.get(job.job_id).items[0].drain_started_ms;
  cluster.clock = () => started - 1;
  queue.tick();
  assert.equal(queue.get(job.job_id).items[0].error, 'CLOCK_CHANGED');
  assert.equal(cluster.get('sim-e').maintenance, true);
  assert.equal(router.adapter.history.length, 0);
  assert.equal(firmware.calls.some(([phase]) => phase === 'writing'), false);
});

test('deployment keeps the first failing route readback across isolation and a later successful review', t => {
  for (const scenario of ['transient_uid', 'other_target', 'offline', 'stale']) {
    const { cluster, queue, router, preview, request, finish, firmware, journal } = rig(t);
    const job = queue.submit(request(preview({ target_ids: ['sim-a','sim-b'] })));
    queue.tick();
    queue.tick();
    const selected = queue.get(job.job_id).items[0];
    assert.equal(selected.phase, 'writing');
    assert.equal(selected.actual_uid, 'DEMO-UID-A');
    const adapter = router.adapter;
    const inspect = adapter.inspect.bind(adapter);
    let samples = 0;
    adapter.inspect = () => {
      const reading = inspect();
      if (++samples > 1) return reading;
      if (scenario === 'transient_uid') reading.selected.uid = 'DEMO-UID-REPLACED';
      if (scenario === 'other_target') Object.assign(reading.selected, { target_id: 'sim-b', uid: 'DEMO-UID-B' });
      if (scenario === 'stale') reading.observed_at_ms -= 5000;
      return reading;
    };
    if (scenario === 'offline') adapter.fault = 'offline';
    finish();
    const report = queue.get(job.job_id);
    const failed = report.items[0];
    const expected = scenario === 'transient_uid' ? 'DEMO-UID-REPLACED' :
      scenario === 'other_target' ? 'DEMO-UID-B' : null;
    const code = scenario === 'offline' ? 'CAPABILITY_CHANGED' : 'READBACK_FAILED';
    assert.equal(report.status, 'needs_review');
    assert.equal(failed.actual_uid, 'DEMO-UID-A');
    assert.deepEqual(failed.route_fault, {
      code, generation: selected.generation, expected_uid: 'DEMO-UID-A', actual_uid: expected,
      actual: scenario === 'other_target' ? 'sim-b' : expected ? 'sim-a' : null,
    });
    assert.equal(report.items[1].phase, 'not_run');
    assert.equal(cluster.host.submit('sim-a'), null);
    assert.equal(adapter.history.length, 1);
    assert.equal(router.status().fault.actual_uid, expected);
    assert.equal(router.status().confirmed_target, null);
    const records = journal.routes().filter(row => row.phase === 'isolated');
    assert.equal(records.length, 1);
    assert.equal(records[0].code, code);
    assert.equal(records[0].actual_uid, expected);
    const alerts = queue.alerts('sim-a').records.filter(row => row.source === 'router');
    assert.deepEqual(alerts.map(row => row.code), [code]);
    assert.throws(() => router.acquire('sim-b', 'console'));
    adapter.inspect = inspect;
    adapter.fault = null;
    const reviewed = queue.review(job.job_id, { confirmed: true, plan_digest: job.plan_digest });
    assert.equal(router.status().fault, null);
    assert.deepEqual(reviewed.items[0].route_fault, failed.route_fault);
    assert.equal(firmware.calls.some(([phase]) => phase === 'writing'), false);
    assert.equal(adapter.history.length, 2);
  }
});

test('failed reviews append only their own stage and fresh route evidence without renewing consent', t => {
  const { queue, firmware, router, cluster, journal, preview, request, finish } = rig(t);
  const { job_id, plan_digest } = queue.submit(request(preview({ scenario: 'write_timeout' })));
  finish();
  const original = queue.get(job_id);
  assert.equal(original.items[1].write_unknown, true);
  const confirm = () => ({ confirmed: true, plan_digest, service_id: cluster.serviceId, revision: queue.get(job_id).revision });
  const reject = (stage, code, routeCode) => {
    const request = confirm();
    const prior = queue.get(job_id);
    const before = router.status().generation;
    assert.throws(() => queue.review(job_id, request), { code });
    const now = queue.get(job_id);
    const attempt = now.items[1].steps.at(-1);
    assert.equal(attempt.code, code);
    assert.equal(attempt.phase, 'review');
    assert.equal(attempt.evidence.stage, stage);
    assert.equal(attempt.evidence.service_id, request.service_id);
    assert.equal(attempt.evidence.hardware_verified, false);
    if (routeCode) {
      assert.notEqual(attempt.generation, before);
      assert.equal(attempt.generation, router.status().generation);
      assert.equal(attempt.evidence.route_fault.generation, attempt.generation);
      assert.equal(attempt.evidence.route_fault.code, routeCode);
    } else {
      assert.equal(attempt.generation, null);
      assert.equal(attempt.evidence.route_fault, undefined);
      assert.equal(router.status().generation, before);
    }
    assert.equal(router.status().fault.job_id, job_id);
    assert.equal(cluster.get('sim-b').maintenance, true);
    assert.equal(BigInt(now.revision), BigInt(prior.revision) + 1n);
    assert.throws(() => queue.review(job_id, request), { code: 'STALE_REVIEW' });
    assert.deepEqual(queue.get(job_id), now);
    now.items[1].steps.pop();
    assert.deepEqual({ ...now, revision: prior.revision }, prior);
  };
  const revision = firmware.revision;
  firmware.revision = 'other';
  reject('preflight', 'FIRMWARE_CHANGED');
  firmware.revision = revision;
  router.adapter.fault = 'offline';
  reject('recover', 'UNKNOWN');
  router.adapter.fault = null;
  const invoke = firmware.stage.bind(firmware);
  firmware.stage = (...args) => {
    const result = invoke(...args);
    if (args[0] === 'identity') result.evidence.actual_uid = 'UNTRUSTED_DIAGNOSTIC';
    return result;
  };
  reject('identity', 'COMMAND_EVIDENCE', 'REVIEW_REQUIRED');
  assert.doesNotMatch(JSON.stringify(journal.history()), /UNTRUSTED_DIAGNOSTIC/);
  firmware.stage = invoke;
  const release = router.adapter.disconnect.bind(router.adapter);
  router.adapter.disconnect = () => { throw new Error('test-only disconnect failure'); };
  reject('release', 'QUARANTINED', 'RELEASE_UNKNOWN');
  router.adapter.disconnect = release;
  const retried = queue.get(job_id).items[1];
  const reviewed = queue.review(job_id, confirm());
  assert.deepEqual(reviewed.items[1].steps.slice(0, -1), retried.steps);
  assert.equal(reviewed.items[1].steps.at(-1).code, 'IDENTITY_RECHECKED');
  assert.equal(reviewed.items[1].error, original.items[1].error);
  assert.deepEqual(reviewed.items[1].route_fault, original.items[1].route_fault);
  assert.equal(firmware.calls.filter(([phase,id]) => phase === 'writing' && id === 'sim-b').length, 1);
  assert.equal(reviewed.items[2].phase, 'not_run');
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
  const denied = queue.get(job.job_id).items[0].steps.at(-1);
  assert.equal(denied.evidence.stage, 'maintenance');
  assert.equal(denied.generation, null);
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

test('review never authorizes overlapping queued plans, including a later target in a different batch', t => {
  for (const scenario of ['wrong_uid', 'write_timeout', 'self_test_failure']) {
    const { cluster, queue, router, firmware, preview, request, finish } = rig(t);
    const first = queue.submit(request(preview({ scenario, target_ids: ['sim-b','sim-c'] })));
    const old = preview({ target_ids: ['sim-c'] });
    const overlap = request(preview({ target_ids: ['sim-a','sim-c','sim-d'] }), 'queued-overlap');
    const blocked = queue.submit(overlap);
    const independent = queue.submit(request(preview({ target_ids: ['sim-e'] }), 'other-board'));
    finish();
    if (scenario !== 'self_test_failure') {
      assert.equal(queue.get(independent.job_id).status, 'queued');
      assert.equal(router.status().fault.job_id, first.job_id);
      const confirmation = { confirmed: true, plan_digest: first.plan_digest };
      const result = queue.review(first.job_id, confirmation);
      const row = result.items[1], step = row.steps.at(-1);
      assert.equal(step.code, 'IDENTITY_RECHECKED');
      assert.equal(step.generation, step.evidence.generation);
      assert.equal(step.generation, router.status().generation);
      assert.notEqual(row.generation, step.generation);
      assert.throws(() => queue.review(first.job_id, confirmation), { code: 'REVIEW_REQUIRED' });
      finish();
    }
    assert.throws(() => queue.submit(request(old, 'stale-before-submit')), { code: 'PLAN_CHANGED' });
    const stale = queue.get(blocked.job_id);
    assert.equal(stale.status, 'failed');
    assert.deepEqual(stale.items.map(i => i.phase), ['not_run','failed','not_run']);
    assert.equal(stale.items[1].error, 'PLAN_CHANGED');
    assert.ok(stale.items.every(i => i.writes === 0 && !i.generation));
    assert.deepEqual(queue.submit(overlap), stale);
    assert.equal(queue.get(independent.job_id).status, 'completed');
    assert.equal(cluster.get('sim-c').maintenance, scenario !== 'wrong_uid');
    assert.deepEqual(firmware.calls.filter(([p]) => p === 'writing').map(([,id]) => id),
      scenario === 'wrong_uid' ? ['sim-b','sim-e'] : ['sim-b','sim-c','sim-e']);
    const retry = request(preview({ retry_of: first.job_id, target_ids: ['sim-c'] }), 'fresh-attempt');
    const next = queue.submit(retry, first.job_id);
    finish();
    assert.equal(queue.submit(retry, first.job_id).job_id, next.job_id);
    assert.equal(queue.get(next.job_id).counts.passed, 1);
    assert.equal(cluster.get('sim-c').maintenance, false);
    assert.deepEqual(queue.get(stale.job_id), stale);
  }
});

test('identical repeated unknown writes invalidate old consent across restart after review and before dequeue', t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const path = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  t.after(() => unlinkSync(path));
  const a = rig(t, path);
  const now = a.cluster.clock();
  a.cluster.clock = a.router.adapter.clock = () => now;
  const incident = key => a.queue.submit(a.request(a.preview({
    target_ids: ['sim-a','sim-b'], scenario: 'write_timeout',
  }), key));
  const review = job => a.queue.review(job.job_id, { confirmed: true, plan_digest: job.plan_digest });
  const first = incident('incident-one');
  a.finish();
  review(first);
  const second = incident('incident-two');
  const old = a.preview({ target_ids: ['sim-b'] });
  const pending = a.queue.submit(a.request(old, 'pending-old'));
  a.finish();
  review(second);
  const fresh = a.preview({ target_ids: ['sim-b'] });
  assert.equal(old.items[0].observed_digest, fresh.items[0].observed_digest);
  assert.notEqual(old.plan_digest, fresh.plan_digest);
  assert.throws(() => a.queue.submit(a.request(old, 'repeat-old')), { code: 'PLAN_CHANGED' });
  assert.equal(a.queue.get(pending.job_id).status, 'queued');
  a.journal.close();
  const b = rig(t, path);
  b.finish();
  assert.equal(b.queue.get(pending.job_id).items[0].error, 'PLAN_CHANGED');
  assert.equal(b.cluster.get('sim-b').maintenance, true);
  assert.deepEqual(b.router.adapter.history, []);
  assert.deepEqual(b.firmware.calls, []);
  const retry = b.queue.submit(b.request(b.preview({ target_ids: ['sim-b'] }), 'pending-new'));
  b.finish();
  assert.equal(b.queue.get(retry.job_id).counts.passed, 1);
  assert.deepEqual(b.firmware.calls.filter(([phase]) => phase === 'writing'), [['writing','sim-b']]);
});

test('a queued exact duplicate can skip a fresh success but cannot replace a different successful image', t => {
  for (const changed of [false, true]) {
    const { preview, request, queue, firmware, finish } = rig(t);
    const first = queue.submit(request(preview({ target_ids: ['sim-b'] })));
    const original = firmware.stage.bind(firmware);
    const alternate = 'f'.repeat(64);
    firmware.stage = (...args) => {
      const result = original(...args);
      if (changed && (args[0] === 'preflight' || args[1].artifact?.image_sha256 === alternate)) {
        result.evidence.image_sha256 = result.artifact.image_sha256 = alternate;
        if (args[0] === 'verify') result.evidence.readback_sha256 = alternate;
      }
      return result;
    };
    const duplicate = queue.submit(request(preview({ target_ids: ['sim-b'] }), 'second-plan'));
    finish();
    assert.equal(queue.get(first.job_id).status, 'completed');
    const item = queue.get(duplicate.job_id).items[0];
    assert.equal(item.phase, changed ? 'failed' : 'skipped');
    if (changed) assert.equal(item.error, 'PLAN_CHANGED');
    assert.deepEqual(firmware.calls.filter(([phase]) => phase === 'writing'), [['writing','sim-b']]);
  }
});

test('a later same-image skip expires safely between targets without authorizing another write', t => {
  const { cluster, queue, firmware, preview, request } = rig(t);
  const first = queue.submit(request(preview({ target_ids: ['sim-b'] })));
  const overlap = queue.submit(request(preview({ target_ids: ['sim-a','sim-b'] }), 'later-duplicate'));
  for (let i = 0; i < 14; ++i) queue.tick();
  assert.equal(queue.get(first.job_id).status, 'completed');
  assert.deepEqual(queue.get(overlap.job_id).items.map(item => item.phase), ['passed','queued']);
  cluster.get('sim-b').fields.self_check.ttl_ms = 0;
  queue.tick();
  const result = queue.get(overlap.job_id);
  assert.equal(result.items[1].error, 'PLAN_CHANGED');
  assert.deepEqual(firmware.calls.filter(([p]) => p === 'writing'), [['writing','sim-b'],['writing','sim-a']]);
});
