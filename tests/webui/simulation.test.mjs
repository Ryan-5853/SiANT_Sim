import test from 'node:test';
import assert from 'node:assert/strict';
import { symlinkSync, linkSync, truncateSync, unlinkSync, writeFileSync } from 'node:fs';
import { createManager } from '../../apps/manager/server.mjs';
import { loadSimulation } from '../../apps/manager/simulation.mjs';
import { fixture } from './report-fixture.mjs';

test('P1 and P2 keep missing information unknown and distinguish zero traffic', t => {
  for (const [id, workload] of [['p1-fill', 'fill32'], ['p2-gemv', 'gemv-2x3']]) {
    const { manifest, result, write } = fixture(t);
    manifest.experiment = { id, workload, mode: 'full' };
    manifest.hardware.node_count = 1;
    for (const key of ['schedule', 'nodes', 'rows', 'columns', 'node_count', 'numeric_valid']) delete result[key];
    result.id = id;
    result.numeric_checked = false;
    const summary = loadSimulation(write());
    assert.equal(summary.id, id);
    assert.equal(summary.node_count, 1);
    assert.deepEqual(summary.nodes, []);
    assert.equal(summary.command_bytes, 0);
    assert.equal(summary.control_bytes, null);
    assert.equal(summary.macs, null);
    assert.equal(summary.numeric_valid, null);
  }
});

test('P3 projects counters and synthetic provenance, excluding raw payloads and paths', t => {
  const { manifest, result, write } = fixture(t, 'functional');
  manifest.experiment.hardware = '../../ignored.json';
  result.batches = [{ request_hex: 'unsafe', batch: 1, endpoint: 0, start_ns: 0, end_ns: 25, status: 'OK' }];
  result.error = 'unsafe';
  result.output_hex = result.output_f32 = result.nodes[0].extra = 'unsafe';
  result.nodes.reverse();
  result.macs = 16777216;
  result.ddr_Bps = 123456.5;
  result.status = 'TIMEOUT';
  result.numeric_checked = false;
  const r = loadSimulation(write());
  assert.equal(r.measured_hardware, false);
  assert.equal(r.status, 'TIMEOUT');
  assert.equal(r.macs, result.macs);
  assert.equal(r.ddr_Bps, result.ddr_Bps);
  assert.equal(r.numeric_valid, null);
  assert.deepEqual(r.nodes.map(n => n.node), [0, 1, 2, 3]);
  assert.equal(r.nodes[3].wait_ns, 20000000);
  assert.equal(r.nodes[3].cpu_utilization, 0.22);
  assert.equal(r.nodes[3].dma_utilization, 0.51);
  assert.doesNotMatch(JSON.stringify(r), /ignored|unsafe|batches|output_|repetitions/);
});

test('Timing cannot expose a numeric verdict even with stale success fields', t => {
  const r = loadSimulation(fixture(t, 'timing').directory);
  assert.equal(r.numeric_checked, false);
  assert.equal(r.numeric_valid, null);
});

test('rejects mismatched reports, unsafe metrics and wrong node identities', t => {
  const changes = [
    ({ result }) => { result.id = 'another'; },
    ({ manifest }) => { manifest.mode = 'timing'; },
    ({ manifest }) => { manifest.source.measured_hardware = true; },
    ({ manifest }) => { manifest.units.time = 'ms'; },
    ({ result }) => { result.status = '<script>'; },
    ({ result }) => { result.node_count = 5; },
    ({ result }) => { result.nodes[3].node = 4; },
    ({ result }) => { result.nodes[3].node = 0; },
    ({ result }) => { result.nodes[0].cpu_utilization = 1.1; },
    ({ result }) => { result.sim_time_ns = 2 ** 54; },
    ({ result }) => { result.data_read_bytes = -5; },
    ({ result }) => { result.numeric_checked = 'true'; },
  ];
  for (const change of changes) {
    const run = fixture(t);
    change(run);
    assert.throws(() => loadSimulation(run.write()), /仿真结果无效/);
  }
});

test('rejects links, malformed UTF-8, duplicate keys, excessive nesting and oversized files', t => {
  const { directory, write } = fixture(t);
  const name = directory + '/result.json';
  assert.throws(() => loadSimulation(''), /仿真结果无效/);
  assert.throws(() => loadSimulation(name), /目录无效/);
  symlinkSync('.', directory + '/shortcut');
  assert.throws(() => loadSimulation(directory + '/shortcut'), /目录无效/);
  linkSync(name, directory + '/other');
  assert.throws(() => loadSimulation(directory), /result\.json/);
  unlinkSync(name);
  symlinkSync('other', name);
  assert.throws(() => loadSimulation(directory), /result\.json/);
  unlinkSync(name);
  write();
  for (const data of ['{', '[]', '{"id":"a","\\u0069d":"b"}', '{"n":1e309}',
    '{"a":' + '['.repeat(32) + ']'.repeat(32) + '}', Buffer.from([123, 34, 128, 34, 58, 49, 125])]) {
    writeFileSync(name, data);
    assert.throws(() => loadSimulation(directory), /result\.json/);
  }
  truncateSync(name, 16 * 1024 * 1024 + 1);
  assert.throws(() => createManager({ simulation: directory }), /result\.json/);
  write();
  truncateSync(directory + '/manifest.json', 256 * 1024 + 1);
  assert.throws(() => loadSimulation(directory), /manifest\.json/);
});

test('read-only endpoint serves a fixed snapshot without path parameters or hardware side effects', async t => {
  const { directory } = fixture(t);
  const svc = createManager({ tickMs: 0, simulation: directory });
  const url = await svc.start(0);
  t.after(() => svc.stop());
  unlinkSync(directory + '/result.json');
  const path = url + '/api/v1/simulation';
  const result = await (await fetch(path)).json();
  assert.equal(result.source, 'siant-sim');
  assert.equal(result.available, true);
  assert.equal(result.nodes.length, 4);
  assert.equal((await fetch(path + '?path=../manifest.json')).status, 400);
  assert.equal((await fetch(path + '/result.json')).status, 404);
  assert.equal((await fetch(path, { method: 'POST', headers: { Origin: url } })).status, 404);
  assert.equal((await fetch(path, { headers: { Origin: 'http://other.invalid' } })).status, 403);
  const snapshot = await (await fetch(url + '/api/v1/snapshot')).json();
  assert.equal(snapshot.mode, 'mock');
  assert.equal(snapshot.targets.length, 5);
  assert.equal(svc.cluster.jobs.length, 0);
  assert.equal(svc.router.status().owner, null);
  assert.equal(svc.router.adapter.history.length, 0);
});
