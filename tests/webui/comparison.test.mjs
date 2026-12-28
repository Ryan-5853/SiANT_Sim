import test from 'node:test';
import assert from 'node:assert/strict';
import { symlinkSync } from 'node:fs';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { sweep } from './comparison-fixture.mjs';

test('comparison fixes order and baselines, verifies the eight synthetic run directories', t => {
  const run = sweep(t);
  run.data.results.reverse();
  run.data.results[0].extra = 'private';
  const { index, runs } = openSimulation(run.write() + '/comparison.json');
  assert.equal(index.kind, 'comparison');
  assert.deepEqual(index.results.map(r => r.id), [
    'serial-1', 'serial-2', 'serial-4', 'serial-8', 'pipeline-1', 'pipeline-2', 'pipeline-4', 'pipeline-8',
  ]);
  assert.equal(index.results.every(r => r.detail_available), true);
  assert.equal(index.results[7].window_budget_bytes, 1048576);
  assert.equal(runs.get('pipeline-8').nodes.length, 8);
  assert.equal(runs.get('serial-2').numeric_valid, true);
  assert.doesNotMatch(JSON.stringify(index), /private|fixture|revision|build|hardware\.json/);
});

test('comparison accepts a detached summary without inventing validation or detailed nodes', t => {
  const { directory } = sweep(t, false);
  const { index, runs } = openSimulation(directory);
  assert.equal(runs.size, 0);
  assert.equal(index.results.every(row => !row.detail_available), true);
  assert.doesNotMatch(JSON.stringify(index), /numeric_valid/);
});

test('comparison rejects duplicate runs, wrong units, mixed provenance and forged counters', t => {
  for (const mutate of [
    data => { data.measured_hardware = true; },
    data => { data.results[1] = data.results[0]; },
    data => { data.results[2].speedup = 0.5; },
    data => { data.results[3].schedule = '../run'; },
    data => { data.results[4].window_budget_bytes /= 2; },
    data => { data.results[5].ddr_utilization = 2; },
    data => { data.results[6].request_frames++; },
    data => { data.results[7].max_axi_bytes++; },
    data => { data.build.revision = 'other'; },
    data => { data.ddr.bandwidth_Bps--; },
  ]) {
    const run = sweep(t);
    mutate(run.data);
    assert.throws(() => openSimulation(run.write()), /仿真结果无效/);
  }
  const { directory } = sweep(t, false);
  symlinkSync('.', directory + '/serial-1');
  assert.throws(() => openSimulation(directory), /子目录无效/);
});

test('only registered run IDs can be read, nothing from the comparison drives a mock session', async t => {
  const service = createManager({ tickMs: 0, simulation: sweep(t).directory });
  const base = await service.start(0);
  t.after(() => service.stop());
  const url = base + '/api/v1/simulation';
  const result = await (await fetch(url)).json();
  assert.equal(result.service_id, service.cluster.serviceId);
  assert.equal(result.results.length, 8);
  for (const item of result.results) {
    const r = await (await fetch(url + '/runs/' + item.id)).json();
    assert.equal(r.service_id, result.service_id);
    assert.equal(r.id, item.id);
    assert.equal(r.sim_time_ns, item.sim_time_ns);
  }
  for (const suffix of ['serial-5', 'pipeline-8/result.json', 'serial-1%2F..', 'sim-a']) {
    assert.equal((await fetch(url + '/runs/' + suffix)).status, 404);
  }
  assert.equal((await fetch(url + '/runs/pipeline-1?file=report')).status, 400);
  assert.equal((await fetch(url + '/runs/pipeline-2', { method: 'POST', headers: { Origin: base } })).status, 404);
  assert.equal(service.cluster.jobs.length, 0);
  assert.equal(service.router.adapter.history.length, 0);
});
