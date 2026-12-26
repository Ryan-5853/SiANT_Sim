import { test } from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, renameSync, symlinkSync } from 'node:fs';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { designFixture } from './design-fixture.mjs';

test('decoder design recomputes occupancy and speedup across different independently checked outputs', t => {
  const dir = designFixture(t).directory;
  const { index, runs, extras } = openSimulation(dir + '/design.json');
  assert.equal(index.kind, 'design');
  assert.equal(index.results.length, 3);
  assert.equal(index.results[1].speedup, 1.25);
  assert.equal(index.results[1].cpu_utilization, 0.125);
  assert.equal(index.results[1].dma_utilization, 0.25);
  assert.equal(index.results[2].same_output, false);
  assert.equal(index.results[2].numeric_valid, true);
  assert.equal(runs.get('w4-n4-pipe').design_key, 'w4-n4-pipe');
  assert.equal(extras.size, 24);
  assert.equal(extras.get('runs/w8-n4-pipe/validation/5').layers.length, 30);
  assert.doesNotMatch(JSON.stringify(index), /private|\.bin|\.json|\/|paths|batches_file/);
});

test('design never follows result keys, directory links, stale digests or mixed experiments', t => {
  for (const edit of [
    d => d.baseline = 'absent', d => d.measured_hardware = true, d => d.prompt_ids[0]++,
    d => d.results.push(d.results[0]), d => d.results = Array(65).fill(d.results[0]),
    d => d.results[1].key = '../w8-n4-row', d => d.results[0].group = 'other',
    d => d.results[1].summary_sha256 = '0'.repeat(64),
    d => d.results[1].manifest_sha256 = 'a'.repeat(64),
    d => d.results[1].reference_check_sha256 = '9'.repeat(64),
    d => d.results[1].ledger_sha256 = '0',
  ]) {
    const f = designFixture(t);
    edit(f.index);
    assert.throws(() => openSimulation(f.write()), /design/);
  }
  const linked = designFixture(t);
  const path = linked.directory + '/w8-n4-pipe';
  renameSync(path, path + '-orig');
  symlinkSync(path + '-orig', path);
  assert.throws(() => openSimulation(linked.directory), /链接/);
});

test('registered design rows are immutable after startup and expose only their own detail routes', async t => {
  const dir = designFixture(t).directory;
  const manager = createManager({ simulation: dir, tickMs: 0 });
  const api = await manager.start(0) + '/api/v1/simulation';
  try {
    appendFileSync(dir + '/w8-n4-row/run/reference-check.json', '\n');
    assert.throws(() => openSimulation(dir), /design.digest/);
    const row = await (await fetch(api + '/runs/w8-n4-row')).json();
    assert.equal(row.id, 'w8-n4-row');
    const point = await (await fetch(api + '/runs/w8-n4-pipe/validation/6')).json();
    assert.equal(point.id, 'w8-n4-pipe');
    assert.equal(point.position, 6);
    for (const suffix of ['/runs/w8-n4-pipe/validation/8', '/runs/w8-n4-row/plan.json',
      '/runs/w8-n4-row/ledger', '/runs/unknown', '/runs/w8-n4-row?key=w8-n4-pipe']) {
      assert.ok((await fetch(api + suffix)).status >= 400);
    }
  } finally { await manager.stop(); }
});
