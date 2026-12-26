import { test } from 'node:test';
import assert from 'node:assert/strict';
import { crc32 } from 'node:zlib';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { mockReport } from '../../apps/manager/isa.mjs';
import { Arbiter } from '../../apps/manager/debug/arbiter.mjs';
import { applyEvent, stateOf } from '../../apps/webui/state.mjs';

const message = { client_message_id: 'id-1', format: 'text', length: 2, hex: '6869' };
const report = { client_message_id: 'probe-1', format: 'report', length: 52 };
function rig() {
  let now = 100000;
  const cluster = new Cluster({ clock: () => now });
  const router = new Arbiter(cluster);
  return { router, cluster, adapter: router.adapter, advance: ms => { now += ms; } };
}

test('one mock writer per group, including on same MCU, no secrets in public snapshots', () => {
  const { router, cluster } = rig();
  const a = router.acquire('sim-a', 'console');
  assert.equal(router.status().confirmed_target, 'sim-a');
  assert.throws(() => router.acquire('sim-a', 'console'), { code: 'BUSY' });
  assert.throws(() => router.acquire('sim-b', 'console'), { code: 'BUSY' });
  assert.throws(() => router.renew(a, 'wrong'), { status: 403 });
  assert.throws(() => router.release(a, 'wrong'), { status: 403 });
  assert.throws(() => router.exchange({ ...a, target_id: 'sim-b' }, a.token, message), { code: 'STALE_SESSION' });
  assert.throws(() => router.exchange({ ...a, generation: '0' }, a.token, message), { code: 'STALE_SESSION' });
  assert.throws(() => router.subscribe(a, null, 0), { status: 403 });
  assert.equal(router.exchange(a, a.token, message).duplicate, false);
  assert.equal(router.exchange(a, a.token, message).duplicate, true);
  assert.throws(() => router.exchange(a, a.token, { ...message, hex: '686f' }), { code: 'ID_REUSED' });
  assert.deepEqual(router.subscribe(a, a.token, 0).frames.map(f => f.direction), ['tx', 'rx']);
  assert.equal(JSON.stringify(cluster.snapshot()).includes(a.token), false);
  assert.equal(JSON.stringify(cluster.history).includes('6869'), false);
  router.release(a, a.token);
});

test('a late release, RX completion, renewal or write cannot enter the new session', () => {
  const { router } = rig();
  const a = router.acquire('sim-a', 'console');
  router.exchange(a, a.token, message);
  router.release(a, a.token);
  const b = router.acquire('sim-b', 'console');
  assert.notEqual(b.generation, a.generation);
  assert.equal(router.receive(a, Buffer.from('late'), 'old'), false);
  assert.throws(() => router.release(a, a.token), { code: 'STALE_SESSION' });
  assert.throws(() => router.exchange(a, a.token, message), { code: 'STALE_SESSION' });
  assert.throws(() => router.renew(a, a.token), { code: 'STALE_SESSION' });
  assert.deepEqual(router.subscribe(b, b.token, 0).frames, []);
  assert.equal(router.status().confirmed_target, 'sim-b');
  router.release(b, b.token);
});

test('console preserves arbitrary bytes, refuses inconsistent encoding and reports exact lost ranges', () => {
  const { router } = rig();
  const b = router.acquire('sim-b', 'console');
  const send = fields => router.exchange(b, b.token, { ...message, ...fields });
  for (const fields of [{ hex: 'ff00' }, { hex: 'z' }, { length: '2' }, { length: 3 },
    { client_message_id: null }, { format: 'report' }, { hex: 'ff'.repeat(513), format: 'hex', length: 513 }]) {
    assert.throws(() => send(fields), { code: 'INVALID_MESSAGE' });
  }
  for (let i = 0; i < 33; i++) send({ format: 'hex', hex: '00ff', client_message_id: String(i) });
  const replay = router.subscribe(b, b.token, 0);
  assert.equal(replay.frames.length, 64);
  assert.deepEqual(replay.gap, [1, 2]);
  assert.equal(replay.frames[0].hex, '00ff');
  assert.equal(router.subscribe(b, b.token, 65).frames.length, 1);
  assert.throws(() => router.subscribe(b, b.token, 67));
});

test('wrong selection, no readback, timeout and disconnection failure quarantine the entire group', () => {
  for (const failure of ['wrong_target', 'wrong_uid', 'no_readback', 'timeout', 'disconnect']) {
    const { router, adapter } = rig();
    adapter.fault = failure;
    assert.throws(() => {
      const a = router.acquire('sim-a', 'console');
      router.release(a, a.token);
    }, { code: 'QUARANTINED' });
    assert.equal(router.status().confirmed_target, null);
    assert.throws(() => router.acquire('sim-b', 'console'), { code: 'QUARANTINED' });
    assert.throws(() => router.recover());
    adapter.fault = null;
    router.recover();
    assert.equal(router.acquire('sim-b', 'console').confirmed_target, 'sim-b');
  }
});

test('mapping and independent adapter readback are rechecked before each write', () => {
  for (const change of ['mapping', 'external', 'endpoint']) {
    const { router, adapter, cluster } = rig();
    const a = router.acquire('sim-a', 'console');
    if (change === 'mapping') cluster.get('sim-a').mapping_revision = 'changed';
    else if (change === 'endpoint') cluster.get('sim-a').endpoint = 7;
    else adapter.selected.target_id = 'sim-b';
    assert.throws(() => router.exchange(a, a.token, message), { code: 'QUARANTINED' });
    assert.equal(router.status().fault.target_id, 'sim-a');
  }
});

test('one deduplicated safe poll waits for the terminal, Host keeps progressing, D remains stale', () => {
  const { router, cluster, adapter, advance } = rig();
  const snapshot = cluster.snapshot();
  const b = router.acquire('sim-b', 'console');
  const request = router.refresh('sim-c');
  assert.equal(request.queued, true);
  assert.equal(request.request_id, router.refresh('sim-c').request_id);
  advance(6500);
  cluster.hostTick();
  router.tick();
  assert.equal(adapter.history.length, 1);
  assert.equal(cluster.get('sim-a').fields.progress.value, 19);
  assert.equal(stateOf(cluster.get('sim-d'), cluster.clock()), 'STALE');
  router.release(b, b.token);
  router.tick();
  router.tick();
  assert.equal(adapter.history.length, 2);
  assert.equal(router.status().owner, null);
  assert.equal(router.status().poll.pending, null);
  assert.equal(cluster.get('sim-c').fields.axi.value, 262144);
  assert.equal(cluster.get('sim-c').fields.axi.source, 'report');
  for (const event of cluster.history) assert.equal(applyEvent(snapshot, event), 'updated');
  assert.deepEqual(snapshot.routers, cluster.snapshot().routers);
});

test('terminal probe failure has a stable receipt and cannot refresh, relabel or replay observations', () => {
  const { router, cluster, advance } = rig();
  const lease = router.acquire('sim-c', 'siant');
  const tx = id => router.exchange(lease, lease.token, { ...report, client_message_id: id });
  const frames = () => router.subscribe(lease, lease.token, 0).frames;
  const initial = structuredClone(cluster.get('sim-c').fields);
  advance(2000);
  router.reports.faults.set('sim-c', 'timeout');
  const missed = tx('timeout');
  assert.equal(missed.probe_error, 'NO_RESPONSE');
  assert.equal(missed.tx_frame_seq, 1);
  assert.equal(missed.rx_frame_seq, null);
  assert.equal(router.receive(lease, mockReport(2, 'FAULT', 1, 3), 'timeout'), false);
  router.reports.faults.set('sim-c', 'bad_crc');
  const invalid = tx('crc');
  assert.equal(invalid.probe_error, 'INVALID_REPORT');
  assert.equal(invalid.report_issue, 'CRC');
  assert.equal(invalid.tx_frame_seq, 2);
  assert.equal(invalid.rx_frame_seq, 3);
  assert.equal(frames()[2].report, undefined);
  assert.equal(frames()[2].report_issue, 'CRC');
  assert.equal(frames()[2].length, 52);
  router.reports.faults.clear();
  assert.deepEqual(tx('timeout'), { ...missed, duplicate: true });
  assert.deepEqual(tx('crc'), { ...invalid, duplicate: true });
  assert.equal(frames().length, 3);
  assert.deepEqual(cluster.get('sim-c').fields, initial);
  assert.equal(router.status().poll.targets[0].attempts, 0);
  const success = tx('next');
  assert.equal(success.probe_error, null);
  assert.equal(success.tx_frame_seq, 4);
  assert.equal(success.rx_frame_seq, 5);
  assert.equal(frames()[4].report.current_epoch, 1);
  const current = structuredClone(cluster.get('sim-c').fields);
  assert.notEqual(current.state.received_at_ms, initial.state.received_at_ms);
  advance(2000);
  assert.equal(router.receive(lease, mockReport(2, 'FAULT', 1, 3), 'next'), false);
  assert.deepEqual(cluster.get('sim-c').fields, current);
  assert.equal(frames().length, 5);
  router.release(lease, lease.token);
});

test('cross-endpoint and non-probe replies never enter the terminal transcript or device state', () => {
  const { router, cluster } = rig();
  const lease = router.acquire('sim-c', 'siant');
  const before = structuredClone(cluster.get('sim-c').fields);
  const ordinary = mockReport(2, 'READY', 1, 2);
  ordinary.writeUInt32LE(1, 8);
  ordinary.writeUInt32LE(1, 12);
  ordinary.writeUInt32LE(crc32(ordinary.subarray(0,48)), 48);
  for (const [issue, input] of [['HEADER', mockReport(1, 'READY', 1, 2)], ['SEQUENCE', ordinary],
    ['LENGTH', Buffer.alloc(513)]]) {
    router.reports.answer = () => input;
    const result = router.exchange(lease, lease.token, { ...report, client_message_id: issue });
    assert.equal(result.probe_error, 'INVALID_REPORT');
    assert.equal(result.report_issue, issue);
    assert.equal(result.rx_frame_seq, null);
  }
  assert.deepEqual(router.subscribe(lease, lease.token, 0).frames.map(f => f.direction), ['tx','tx','tx']);
  assert.deepEqual(cluster.get('sim-c').fields, before);
  router.release(lease, lease.token);
});

test('interactive lease renews, expires cleanly and never grants arbitrary bytes on a command UART', () => {
  const { router, advance } = rig();
  assert.throws(() => router.acquire('sim-c', 'console'), { code: 'UNSUPPORTED' });
  assert.throws(() => router.acquire('sim-d', 'unknown'), { code: 'UNSUPPORTED' });
  assert.throws(() => router.acquire('sim-e', 'siant'), { code: 'UNSUPPORTED' });
  const a = router.acquire('sim-c', 'siant');
  assert.throws(() => router.exchange(a, a.token, message), { code: 'INVALID_MESSAGE' });
  assert.throws(() => router.exchange(a, a.token, { ...report, hex: '00' }), { code: 'INVALID_MESSAGE' });
  router.exchange(a, a.token, report);
  const frames = router.subscribe(a, a.token, 0).frames;
  assert.equal(frames[1].report.endpoint, 2);
  assert.equal(frames[1].report.dtcm_bytes, 98304);
  advance(15000);
  router.renew(a, a.token);
  advance(15000);
  assert.throws(() => router.acquire('sim-a', 'console'), { code: 'BUSY' });
  advance(5000);
  assert.throws(() => router.renew(a, a.token), { code: 'STALE_SESSION' });
  router.cluster.hostTick('sim-a');
  assert.equal(router.acquire('sim-a', 'console').confirmed_target, 'sim-a');
});

test('stale console communication blocks new writes without obstructing release or safe probes', () => {
  const { router, cluster, advance } = rig();
  const a = router.acquire('sim-a', 'console');
  advance(6000);
  assert.throws(() => router.exchange(a, a.token, message), { code: 'STALE_OBSERVATION' });
  router.release(a, a.token);
  assert.throws(() => router.acquire('sim-a', 'console'), { code: 'STALE_OBSERVATION' });
  advance(20000);
  const c = router.acquire('sim-c', 'siant');
  assert.equal(router.exchange(c, c.token, report).status, 'sent');
  router.release(c, c.token);
  cluster.get('sim-c').maintenance = true;
  assert.throws(() => router.refresh('sim-c'), { code: 'UNSAFE_QUERY' });
});
