import { test } from 'node:test';
import assert from 'node:assert/strict';
import { symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { modelFixture } from './model-fixture.mjs';

test('compact model input never opens raw plans, vectors or results and whitelists per-layer scalars', t => {
  const f = modelFixture(t, 'functional');
  writeFileSync(f.directory + '/result.json', 'invalid');
  symlinkSync('summary.json', f.directory + '/validation.json');
  symlinkSync('manifest.json', f.directory + '/plan.json');
  const { index, extras } = openSimulation(f.directory);
  assert.equal(index.kind, 'model');
  assert.equal(index.precision, 'w8a8');
  assert.equal(index.past, 4);
  assert.equal(index.validation.numeric_valid, true);
  assert.equal(index.tokens_per_second, 20);
  assert.deepEqual(index.generated_ids, [7, 7]);
  assert.deepEqual(extras.get('validation/3').layers[1],
    { layer: 1, max_abs_error: 3e-7, producer_batch: 41, valid: true });
  assert.doesNotMatch(JSON.stringify([index, [...extras.values()]]), /private-vector|logits|\.json|\.\//);
  assert.equal(index.positions[0].layers, undefined);
  assert.equal(extras.has('validation/4'), false);
  unlinkSync(f.directory + '/validation-summary.json');
  symlinkSync('summary.json', f.directory + '/validation-summary.json');
  assert.throws(() => openSimulation(f.directory), /validation-summary/);
});

test('Timing exposes replay times and KV traffic but suppresses numerical claims and generated IDs', t => {
  const f = modelFixture(t, 'timing');
  f.validation.steps[0].layers = [{ valid: true, max_abs_error: 1 }];
  f.validation.first_mismatch = { expected: 2 };
  const { index, extras } = openSimulation(f.write());
  assert.deepEqual(index.generated_ids, []);
  assert.deepEqual(index.replayed_ids, [7, 7]);
  assert.deepEqual(index.validation, { numeric_checked: false, numeric_valid: null });
  assert.equal(index.kv_read_bytes, 2560);
  assert.doesNotMatch(JSON.stringify([index, [...extras.values()]]), /_error|first_mismatch|reference|atol|rtol/);
  assert.deepEqual(extras.get('validation/0').layers, []);
  f.summary.generated_ids = [7];
  assert.throws(() => openSimulation(f.write()), /output_mode/);
});

test('model failures keep uncommitted past and first numerical divergence without private data', t => {
  const f = modelFixture(t);
  const mismatch = { position: 3, layer: 1, field: 'h', index: 4, head: null,
    expected: -1, actual: 1, absolute_error: 2, producer_batch: 41 };
  f.summary.numeric_valid = f.validation.numeric_valid = false;
  f.validation.steps[3].layers[1].valid = false;
  f.validation.first_mismatch = { ...mismatch, source: '/private' };
  const { index } = openSimulation(f.write());
  assert.deepEqual(index.validation.first_mismatch, mismatch);
  const g = modelFixture(t);
  Object.assign(g.summary, { status: 'TIMEOUT', stop_reason: 'error', past: 3, failed_batch: 41,
    numeric_checked: false, numeric_valid: null, generated_ids: [7], token_times_ns: [150000000],
    tokens_per_second: null });
  Object.assign(g.validation, { numeric_checked: false, numeric_valid: null });
  g.summary.positions.at(-1).past_after = g.validation.steps.at(-1).past_after = 3;
  assert.equal(openSimulation(g.write()).index.past, 3);
});

test('model summaries bind identity, position, context, completion times and layer order', t => {
  for (const [key, edit] of [
    ['model', f => f.manifest.model.precision = 'f32'],
    ['model', f => f.manifest.model.layers = 65],
    ['validation', f => f.validation.id = 'other'],
    ['validation', f => f.validation.reference = '/private'],
    ['validation', f => f.validation.numeric_valid = false],
    ['validation.layer', f => f.validation.steps[1].layers[1].layer = 0],
    ['validation.layer', f => f.validation.steps[0].layers[1].valid = false],
    ['validation.step', f => f.validation.steps[0].end_ns++],
    ['positions', f => f.validation.steps.pop()],
    ['position', f => f.summary.positions[1].start_ns = 0],
    ['token_times_ns', f => f.summary.token_times_ns[1]++],
    ['token_times_ns', f => f.summary.ttft_ns = 1],
    ['tokens_per_second', f => f.summary.tokens_per_second = 999],
    ['past', f => f.summary.past = 2],
    ['token_ids', f => f.summary.input_ids[0] = 64],
    ['token_ids', f => f.summary.input_ids = Array(513).fill(0)],
  ]) {
    const f = modelFixture(t);
    edit(f);
    assert.throws(() => openSimulation(f.write()), new RegExp(key));
  }
});

test('all supplied Tiny workload modes validate against compact simulator reports', t => {
  const matrix = process.env.SIANT_WEBUI_MATRIX;
  if (!matrix) {
    for (const mode of ['full', 'functional', 'timing']) {
      assert.equal(openSimulation(modelFixture(t, mode).directory).index.mode, mode);
    }
    return;
  }
  for (const model of ['tiny-zero', 'tiny-dense']) for (const precision of ['f32', 'w8a8', 'w4a8']) {
    for (const mode of ['full', 'timing']) {
      const { index, extras } = openSimulation(`${matrix}/${model}-${precision}-${mode}`);
      assert.equal(index.precision, precision);
      assert.equal(index.numeric_valid, mode === 'timing' ? null : true);
      assert.equal(extras.get('validation/0').layers.length, mode === 'timing' ? 0 : 2);
      assert.equal(index.tokens_per_second == null, model === 'tiny-dense');
    }
  }
  if (process.env.SIANT_WEBUI_TIMEOUT) {
    const { index } = openSimulation(process.env.SIANT_WEBUI_TIMEOUT);
    assert.equal(index.past, 0);
    assert.equal(index.status, 'TIMEOUT');
  }
});
