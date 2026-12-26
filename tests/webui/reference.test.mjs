import { test } from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, symlinkSync } from 'node:fs';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { decoderFixture } from './reference-fixture.mjs';

test('decoder summaries display batch provenance independently of numerical validation', t => {
  const f = decoderFixture(t);
  symlinkSync('manifest.json', f.directory + '/trace.json');
  const { index, extras } = openSimulation(f.directory);
  assert.equal(index.numeric_checked, false);
  assert.equal(index.numeric_valid, null);
  assert.equal(index.executed_numeric, true);
  assert.equal(index.batch_count, 120000);
  assert.equal(index.weight_read_factor, 3);
  assert.equal(index.cpu_busy_max_over_mean, 1.2);
  assert.equal(index.timeline, undefined);
  assert.equal(extras.get('validation/3').layers.length, 30);
  assert.deepEqual(extras.get('validation/0').layers[0], { layer: 0, producer_batch: 782 });
  assert.doesNotMatch(JSON.stringify(index), /private|\.bin|\.json/);
  if (process.env.SIANT_WEBUI_DECODER) {
    const actual = openSimulation(process.env.SIANT_WEBUI_DECODER);
    assert.equal(actual.index.executed_numeric, true);
    assert.equal(actual.extras.get('validation/0').layers.length, 30);
    assert.ok(actual.index.batch_count > 10000);
  }
  if (process.env.SIANT_WEBUI_PROBE) {
    const probe = openSimulation(process.env.SIANT_WEBUI_PROBE).index;
    assert.equal(probe.executed_numeric, false);
    assert.equal(probe.status, 'TIMEOUT');
    assert.equal(probe.past, 0);
    assert.deepEqual(probe.positions, []);
  }
});

test('external decoder checker binds three byte-exact summaries, excludes decoded text, paths and vectors', t => {
  const f = decoderFixture(t);
  const { index, extras } = openSimulation(f.attach());
  assert.equal(index.numeric_valid, true);
  assert.equal(index.validation.independent, true);
  assert.equal(index.validation.positions_checked, 4);
  assert.equal(index.validation.elements, 588288);
  assert.equal(extras.get('validation/3').reference.max_abs_by_field.logits, 0);
  assert.equal(extras.get('validation/0').layers[0].valid, undefined);
  assert.doesNotMatch(JSON.stringify([index, [...extras.values()]]), /private|\.bin|\.json|generated_text/);
  for (const name of ['manifest', 'validation-summary', 'summary']) {
    f.write();
    appendFileSync(f.directory + '/' + name + '.json', '\n');
    assert.throws(() => openSimulation(f.directory), /reference.digest/);
  }
});

test('external mismatches include first numerical difference, never mark an unchecked suffix', t => {
  const f = decoderFixture(t);
  const record = f.reference;
  const mismatch = { position: 2, layer: 0, index: 4, field: 'x', actual: 2, reference: 1,
    absolute_error: 1, allowed: 0.0001, producer_batch: 60782, matrix: '/private/file' };
  record.positions.pop();
  record.positions[2].max_abs_by_field.x = 1;
  Object.assign(record.positions[2], { numeric_valid: false, first_mismatch: mismatch, differing_binary32: 1 });
  Object.assign(record, { elements: 147072 * 3, numeric_valid: false, first_mismatch: mismatch,
    max_abs_error: 1, differing_binary32: 1, input_ids: [2,5,7], generated_ids: [7] });
  const { index, extras } = openSimulation(f.attach());
  assert.equal(index.validation.positions_checked, 3);
  assert.equal(index.numeric_valid, false);
  assert.equal(index.validation.first_mismatch.expected, 1);
  assert.equal(index.validation.first_mismatch.producer_batch, 60782);
  assert.equal(index.validation.first_mismatch.matrix, undefined);
  assert.equal(extras.get('validation/3').reference, undefined);
  const greedy = decoderFixture(t);
  const point = greedy.reference.positions[3];
  point.reference_greedy.id = 11;
  greedy.reference.generated_ids[1] = 11;
  greedy.reference.numeric_valid = false;
  greedy.reference.first_mismatch = { position: 3, field: 'greedy', actual: point.greedy, reference: point.reference_greedy };
  assert.equal(openSimulation(greedy.attach()).index.validation.first_mismatch.expected, 11);
});

test('decoder schedules bind policy and window count before exposing per-node costs', t => {
  for (const [schedule, n] of [['serial',1], ['row-sharded',1], ['batched',2], ['pipeline',1], ['pipeline',2]]) {
    const f = decoderFixture(t);
    const setup = { schedule, windows_per_node: n };
    Object.assign(f.manifest.experiment, setup);
    Object.assign(f.summary, setup, { submitted_batches: 120000, mcu_request_frames: 48000,
      control_request_frames: 72000, mcu_instructions: 190000 });
    const { index } = openSimulation(f.write());
    assert.equal(index.windows_per_node, n);
    assert.equal(index.mcu_request_frames, 48000);
    assert.equal(index.schedule, schedule);
    f.summary.windows_per_node = n === 2 ? 1 : 2;
    assert.throws(() => openSimulation(f.write()), /windows_per_node/);
    f.summary.windows_per_node = n;
    f.manifest.experiment.schedule = 'unknown';
    assert.throws(() => openSimulation(f.write()), /schedule/);
  }
});

test('inconsistent checks, Timing numerical claims and arbitrary reference links are rejected', t => {
  const timing = decoderFixture(t, 'timing');
  const r = openSimulation(timing.directory).index;
  assert.equal(r.executed_numeric, false);
  assert.equal(r.numeric_checked, false);
  assert.deepEqual(r.replayed_ids, [7,7]);
  assert.throws(() => openSimulation(timing.attach()), /reference/);
  const linked = decoderFixture(t);
  symlinkSync('manifest.json', linked.directory + '/reference-check.json');
  assert.throws(() => openSimulation(linked.directory), /reference-check/);
  for (const edit of [
    r => r.mode = 'timing', r => r.revision = '9'.repeat(40), r => r.image_sha256 = 'c'.repeat(64),
    r => r.measured_hardware = true, r => r.prompt_ids.push(0), r => r.generated_ids.pop(),
    r => r.positions[0].input_id = 0, r => r.positions[0].max_abs_by_field.q = 1,
    r => r.numeric_valid = false, r => r.elements++, r => r.positions[0].differing_binary32++,
    r => r.positions[2].greedy.id = 8, r => r.positions.pop(),
  ]) {
    const f = decoderFixture(t);
    edit(f.reference);
    assert.throws(() => openSimulation(f.attach()), /reference/);
  }
});
