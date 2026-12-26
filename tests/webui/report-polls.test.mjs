import test from 'node:test';
import assert from 'node:assert/strict';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { Arbiter } from '../../apps/manager/debug/arbiter.mjs';
import { applyEvent, stateOf } from '../../apps/webui/state.mjs';

function setup(options, extra = false) {
  let now = 100000;
  const cluster = new Cluster({ clock: () => now });
  if (extra) {
    // Explicitly declare a second mock-only REPORT port for scheduling tests.
    // The default inventory leaves this connector entirely unassigned.
    Object.assign(cluster.get('sim-d'), {
      safe_probe: true, uart_role: 'siant', refresh: 'report', refresh_reason: null, terminal_reason: null,
    });
  }
  const router = new Arbiter(cluster, undefined, undefined, options);
  const status = (id = 'sim-c') => router.status().poll.targets.find(row => row.target_id === id);
  return { cluster, router, status, advance: ms => { now += ms; } };
}

test('REPORT threshold counts failed queries, never manufactures state, alerts once and recovers', () => {
  const { cluster, router, status, advance } = setup();
  const snapshot = cluster.snapshot();
  const target = cluster.get('sim-c');
  const before = structuredClone(target.fields);
  const alerts = () => cluster.recent('sim-c').events.filter(e => e.payload.code === 'REPORT_UNREACHABLE');
  assert.equal(router.status().poll.targets.length, 1);
  assert.equal(router.tick(), undefined);
  router.reports.faults.set('sim-c', 'timeout');
  advance(6000);
  assert.equal(router.tick().error, 'NO_RESPONSE');
  assert.equal(status().consecutive_failures, 1);
  assert.deepEqual(before, target.fields);
  advance(6300);
  router.reports.faults.set('sim-c', 'bad_crc');
  const second = router.refresh('sim-c');
  assert.equal(second.error, 'INVALID_REPORT');
  assert.match(second.reason, /校验失败/);
  assert.deepEqual(before, target.fields);
  assert.equal(status().measured_ms, 6300);
  assert.equal(alerts().length, 0);
  advance(6000);
  router.tick();
  assert.equal(target.fields.communication.value, 'offline');
  assert.equal(stateOf(target, cluster.clock()), 'STALE');
  assert.equal(status().last_valid_ms, before.state.received_at_ms);
  assert.deepEqual(target.fields.state, before.state);
  assert.deepEqual(target.fields.axi, before.axi);
  assert.equal(alerts().length, 1);
  router.refresh('sim-c');
  assert.equal(alerts().length, 1);
  router.reports.faults.clear();
  advance(50);
  assert.equal(router.refresh('sim-c').error, null);
  assert.equal(status().last_valid_ms, cluster.clock());
  assert.equal(status().consecutive_failures, 0);
  assert.equal(status().last_error, null);
  assert.equal(target.fields.communication.value, 'online');
  assert.equal(stateOf(target, cluster.clock()), 'READY');
  for (const event of cluster.history) assert.equal(applyEvent(snapshot, event), 'updated');
  assert.deepEqual(snapshot.routers, cluster.snapshot().routers);
  assert.deepEqual(snapshot.targets, cluster.snapshot().targets);
});

test('REPORT selector failure, paused time, waiting reservations and unknown release never count as misses', () => {
  for (const fault of ['offline', 'timeout', 'wrong_uid', 'disconnect']) {
    const { cluster, router, status, advance } = setup({ failureLimit: 1 });
    router.reports.faults.set('sim-c', 'timeout');
    const lease = router.acquire('sim-b', 'console');
    assert.equal(router.refresh('sim-c').queued, true);
    advance(12000);
    router.tick();
    assert.equal(status().attempts, 0);
    router.release(lease, lease.token);
    router.reserve('fixture-job', 'sim-a');
    advance(15000);
    router.tick();
    assert.equal(status().consecutive_failures, 0);
    router.reserve(null);
    cluster.get('sim-c').maintenance = true;
    router.tick();
    assert.equal(status().paused, true);
    assert.equal(status().attempts, 0);
    cluster.get('sim-c').maintenance = false;
    router.adapter.fault = fault;
    assert.throws(() => router.tick(), { code: 'QUARANTINED' });
    assert.equal(status().attempts, 0);
    assert.equal(status().consecutive_failures, 0);
    assert.equal(cluster.get('sim-c').fields.communication.value, 'online');
    assert.equal(cluster.get('sim-c').fields.communication.received_at_ms, 100000);
  }
});

test('REPORT round keeps one confirmed target per tick and coalesces per-target requests ahead of background', () => {
  const { router, cluster, status, advance } = setup({ failureLimit: 2 }, true);
  router.reports.faults.set('sim-d', 'timeout');
  const held = router.acquire('sim-b', 'console');
  const first = router.refresh('sim-d');
  advance(6000);
  assert.equal(router.refresh('sim-d').request_id, first.request_id);
  assert.equal(router.refresh('sim-c').queued, true);
  router.release(held, held.token);
  assert.equal(router.tick().target_id, 'sim-d');
  assert.equal(status('sim-d').consecutive_failures, 1);
  assert.equal(status('sim-c').attempts, 0);
  assert.equal(router.status().poll.pending, 'sim-c');
  assert.equal(router.status().owner, null);
  assert.equal(router.tick().target_id, 'sim-c');
  assert.equal(router.tick(), undefined);
  assert.equal(router.adapter.history.length, 3);
  advance(6000);
  cluster.get('sim-c').maintenance = true;
  assert.equal(router.tick().target_id, 'sim-d');
  assert.equal(cluster.get('sim-d').fields.communication.value, 'offline');
  assert.equal(cluster.get('sim-c').fields.communication.value, 'online');
  cluster.get('sim-c').maintenance = false;
  assert.equal(router.tick().target_id, 'sim-c');
  assert.equal(status('sim-c').attempts, 2);
  assert.equal(router.status().poll.pending, null);
  router.reports.faults.clear();
  const terminal = router.acquire('sim-d', 'siant');
  router.exchange(terminal, terminal.token, { client_message_id: 'probe', format: 'report', length: 52 });
  assert.equal(status('sim-d').consecutive_failures, 0);
  assert.equal(cluster.get('sim-d').fields.communication.value, 'online');
  router.release(terminal, terminal.token);
  assert.throws(() => setup({ failureLimit: 0 }), /阈值/);
});
