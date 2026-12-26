import { test } from 'node:test';
import assert from 'node:assert/strict';
import { statSync, symlinkSync, truncateSync } from 'node:fs';
import { createManager } from '../../apps/manager/server.mjs';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { longFixture } from './reference-fixture.mjs';

test('long context is split into immutable pages, with one bounded layer query per selected position', async t => {
  const f = longFixture(t);
  assert.ok(statSync(f.directory + '/validation-summary.json').size > 2 * 1024 * 1024);
  symlinkSync('manifest.json', f.directory + '/validation.json');
  symlinkSync('manifest.json', f.directory + '/batches.jsonl');
  symlinkSync('manifest.json', f.directory + '/plan.json');
  for (const path of [f.directory, process.env.SIANT_WEBUI_CONTEXT].filter(Boolean)) {
    const { index, extras } = openSimulation(path);
    assert.equal(index.position_index.count, 512);
    assert.equal(index.position_index.page_size, 16);
    assert.equal(index.position_index.page_mean_ns.length, 32);
    assert.equal(index.positions.length, 16);
    assert.ok(Buffer.byteLength(JSON.stringify(index)) < 16 * 1024);
    assert.equal(index.validation.independent, true);
    assert.equal(index.validation.positions_checked, 512);
    assert.equal(index.validation.elements, 75300864);
    for (let i = 0; i < 512; i++) {
      const page = extras.get('positions/' + Math.floor(i / 16));
      const row = page.positions[i % 16];
      assert.equal(row.position, i);
      assert.equal(row.input_id, index.input_ids[i]);
      assert.equal(row.layers, undefined);
      assert.equal(page.read_id, index.read_id);
      assert.ok(Buffer.byteLength(JSON.stringify(page)) < 4096);
      const detail = extras.get('validation/' + i);
      assert.equal(detail.read_id, index.read_id);
      assert.equal(detail.layers.length, 30);
      assert.equal(detail.reference.numeric_valid, true);
      assert.equal(detail.position, i);
    }
  }
  const service = createManager({ tickMs: 0, simulation: f.directory });
  const base = await service.start(0) + '/api/v1/simulation/';
  t.after(() => service.stop());
  const tail = await (await fetch(base + 'positions/31')).json();
  assert.equal(tail.positions.at(-1).past_after, 512);
  for (const path of ['positions/32', 'positions/-1', 'positions/00', 'positions/1?path=raw', 'validation/512']) {
    assert.equal((await fetch(base + path)).ok, false);
  }
  truncateSync(f.directory + '/validation-summary.json', 4 * 1024 * 1024 + 1);
  assert.throws(() => openSimulation(f.directory), /validation-summary/);
});

test('tail page and distant first mismatch use the correct physical offset', t => {
  const f = longFixture(t, 41);
  const old = openSimulation(f.directory).index;
  const mismatch = { position: 35, layer: 7, field: 'h', index: 5, actual: 3, reference: 1,
    absolute_error: 2, allowed: 0.001 };
  Object.assign(f.reference, { numeric_valid: false, max_abs_error: 2, first_mismatch: mismatch });
  Object.assign(f.reference.positions[35], { numeric_valid: false, first_mismatch: mismatch,
    max_abs_by_field: { ...f.reference.positions[35].max_abs_by_field, h: 2 } });
  const { index, extras } = openSimulation(f.attach());
  assert.equal(index.position_index.initial, 2);
  assert.equal(index.positions.length, 9);
  assert.equal(index.positions[3].position, 35);
  assert.equal(index.positions[3].max_abs_error, 2);
  assert.notEqual(old.read_id, index.read_id);
  assert.equal(extras.get('positions/0').positions.length, 16);
});
