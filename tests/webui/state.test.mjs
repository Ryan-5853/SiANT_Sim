import { test } from 'node:test';
import assert from 'node:assert/strict';
import { crc32 } from 'node:zlib';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { applyEvent, fresh, selectedIds, stateOf } from '../../apps/webui/state.mjs';
import { decodeReport, reportProbe } from '../../apps/manager/isa.mjs';

test('mock inventory expands boards by ID, never mixes physical devices or duplicates', () => {
  const s = new Cluster().snapshot();
  assert.equal(s.boards.length, 4);
  assert.equal(s.targets.length, 5);
  assert.equal(s.mode, 'mock');
  const ids = s.boards.map(b => b.board_id);
  s.targets.push({ target_id: 'physical', mode: 'hardware' });
  assert.deepEqual(selectedIds(s, ids, ['sim-b', 'physical']), ['sim-a', 'sim-b', 'sim-c', 'sim-d', 'sim-e']);
});

test('age comes from the source receipt, including after disconnect, not browser delivery', () => {
  let time = 100000;
  const cluster = new Cluster({ clock: () => time });
  const a = cluster.get('sim-a'), d = cluster.get('sim-d');
  assert.equal(stateOf(a, time - 1), 'STALE');
  assert.equal(stateOf(a, time), 'RUNNING');
  assert.equal(stateOf(a, time + 5999), 'RUNNING');
  assert.equal(stateOf(a, time + 6000), 'STALE');
  assert.equal(stateOf(d, time), 'STALE');
  assert.equal(d.fields.state.source, 'report');
  assert.equal(d.fields.running_build, undefined);
  assert.equal(fresh(d.fields.temperature, time), false);
  assert.equal(stateOf({ fields: {} }, time), 'UNKNOWN');
  assert.throws(() => cluster.refresh('sim-d'), { code: 'UNSAFE_QUERY' });
  time += 10000;
  cluster.hostTick();
  assert.equal(d.fields.state.received_at_ms, 4000);
  assert.equal(a.fields.state.received_at_ms, time);
  assert.equal(a.fields.running_build.source, 'diagnostic');
  assert.equal(a.fields.running_build.received_at_ms, 52000);
});

test('REPORT states include idle and halted, undeclared states stay unknown', () => {
  const cluster = new Cluster();
  for (const value of ['IDLE', 'HALTED', 'UNDECLARED']) {
    cluster.observe('sim-c', 'report', { state: value });
    assert.equal(stateOf(cluster.get('sim-c'), cluster.clock()), value === 'UNDECLARED' ? 'UNKNOWN' : value);
  }
});

test('incremental revisions skip duplicates and detect cursor or service gaps', () => {
  const cluster = new Cluster({ historySize: 2 });
  cluster.cursor = 9007199254740993n;
  const s = cluster.snapshot();
  cluster.hostTick('sim-a');
  const [first] = cluster.replay(s.service_id, s.cursor);
  cluster.hostTick('sim-a');
  const second = cluster.history[1];
  assert.equal(applyEvent(s, second), 'gap');
  assert.equal(applyEvent(s, first), 'updated');
  assert.equal(applyEvent(s, first), 'duplicate');
  assert.equal(applyEvent(s, { ...second, revision: '1' }), 'duplicate');
  assert.equal(s.cursor, '9007199254740995');
  assert.equal(s.targets[0].fields.progress.value, 19);
  assert.equal(applyEvent(s, { ...second, service_id: 'changed' }), 'gap');
  assert.equal(cluster.replay('different', '0'), null);
  assert.equal(cluster.replay(s.service_id, '0'), null);
  assert.equal(cluster.replay(s.service_id, '9007199254740996'), null);
  assert.equal(cluster.replay(s.service_id, 'NaN'), null);
  assert.deepEqual(cluster.replay(s.service_id, s.cursor), []);
});

// Fixed bytes generated independently with Python struct.pack and zlib.crc32.
const probe = '534100010100010000000000000000000300000000000000000000000000000000000000000000000000000000000000b47753b9';
const reply = '534100018100010000000000000000000000ffff0100000000000000010000000100000002000000000004000080010018512059';
function mutate(...pairs) {
  const frame = Buffer.from(reply, 'hex');
  for (const [offset, value] of pairs) frame.writeUInt32LE(value, offset);
  frame.writeUInt32LE(crc32(frame.subarray(0, 48)), 48);
  return frame;
}

test('REPORT probes and ordinary reports have distinct header and current sequence values', () => {
  assert.equal(reportProbe(0).toString('hex'), probe);
  assert.deepEqual(decodeReport(Buffer.from(reply, 'hex'), 0), {
    source: 'report', endpoint: 0, epoch: 0, seq: 0, state: 'READY', current_epoch: 1, next_seq: 2,
    axi_bytes: 262144, dtcm_bytes: 98304, crc32: 0x59205118,
  });
  assert.equal(decodeReport(mutate([8, 1], [12, 1]), 0).seq, 1);
  assert.equal(decodeReport(mutate([28, 0], [32, 0], [36, 0]), 0).state, 'IDLE');
});

test('REPORT rejects wrong endpoint, CRC, shape, FILL ACK and inconsistent state or sequence', () => {
  const fillAck = Buffer.from('534100018100010001000000010000000000ffff01000000' + '00'.repeat(24) + '554b9f27', 'hex');
  const corrupted = Buffer.from(reply, 'hex');
  corrupted[30] ^= 1;
  assert.throws(() => decodeReport(fillAck, 0), /容量/);
  assert.throws(() => decodeReport(corrupted, 0), /CRC/);
  assert.throws(() => decodeReport(mutate(), 1), /端点/);
  assert.throws(() => reportProbe(32), /端点/);
  assert.throws(() => decodeReport(mutate().subarray(1), 0), /长度/);
  for (const invalid of [
    [[0, 0]], [[4, 0x00010001]], [[16, 0]], [[20, 2]], [[24, 1]], [[28, 0]], [[28, 5]],
    [[32, 0]], [[36, 0]], [[40, 0]], [[44, 0]], [[8, 1]], [[12, 1]], [[8, 2], [12, 1]],
    [[8, 1], [12, 3]], [[8, 1], [12, 1], [28, 2]],
  ]) assert.throws(() => decodeReport(mutate(...invalid), 0));
});
