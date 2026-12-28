import { test } from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, symlinkSync } from 'node:fs';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { channelFixture, decoderFixture, ledgerFixture, rowFixture, samplingFixture } from './reference-fixture.mjs';

test('W4 row fitting requires its own converter and step digest alongside a matching reference', t => {
  const f = rowFixture(t);
  const unchecked = openSimulation(f.directory).index;
  assert.equal(unchecked.model.channel_balance, undefined);
  assert.equal(unchecked.numeric_checked, false);
  for (const dir of [f.attach(), process.env.SIANT_WEBUI_ROW_W4A8].filter(Boolean)) {
    const run = openSimulation(dir).index;
    assert.equal(run.precision, 'w4a8');
    assert.equal(run.numeric_valid, true);
    assert.equal(run.validation.independent, true);
    assert.equal(run.model.converter, 'siant-row-fit-v1');
    assert.equal(run.model.quantization, 'row-symmetric-rne-fitted-w4-v1');
    assert.match(run.model.row_fit.steps_sha256, /^[a-f0-9]{64}$/);
    assert.equal(run.model.channel_balance, undefined);
  }
  for (const precision of ['w8a8','f32']) {
    assert.throws(() => openSimulation(rowFixture(t, precision).directory), /decoder.row_fit/);
  }
  for (const change of [
    r => delete r.converter, r => delete r.row_fit, r => r.channel_balance = {},
    r => r.row_fit.version = 2, r => r.row_fit.steps_sha256 = 'bad',
    r => r.row_fit.private_key = 'private', r => r.quantization = 'unsupported',
  ]) {
    const sample = rowFixture(t);
    change(sample.manifest.model);
    assert.throws(() => openSimulation(sample.write()), /decoder.row_fit/);
    const other = rowFixture(t);
    change(other.reference);
    assert.throws(() => openSimulation(other.attach()), /reference.row_fit/);
  }
  f.reference.row_fit.steps_sha256 = 'c'.repeat(64);
  assert.throws(() => openSimulation(f.attach()), /reference.row_fit/);
  const previous = channelFixture(t, 'w4a8');
  previous.reference.row_fit = f.reference.row_fit;
  assert.throws(() => openSimulation(previous.attach()), /reference.row_fit/);
});

test('channel scaling is a manifest claim tied to the same independent result, with both precision variants', t => {
  for (const precision of ['w8a8', 'w4a8']) {
    const f = channelFixture(t, precision);
    symlinkSync('manifest.json', f.directory + '/do-not-open.bin');
    const unchecked = openSimulation(f.directory).index;
    assert.equal(unchecked.numeric_checked, false);
    assert.deepEqual(unchecked.model.channel_balance, f.manifest.model.channel_balance);
    assert.equal(unchecked.model.converter, f.manifest.model.converter);
    const real = process.env['SIANT_WEBUI_CHANNEL_' + precision.toUpperCase()];
    for (const dir of [f.attach(), real].filter(Boolean)) {
      const r = openSimulation(dir).index;
      assert.equal(r.validation.independent, true);
      assert.equal(r.numeric_valid, true);
      assert.equal(r.model.converter, 'siant-channel-pow2-v1');
      assert.equal(r.model.channel_balance.version, 1);
      assert.equal(r.precision, precision);
      assert.doesNotMatch(JSON.stringify(r), /\.bin|private-content|do-not-open/);
    }
  }
  const timing = channelFixture(t, 'w8a8', 'timing');
  assert.equal(openSimulation(timing.directory).index.numeric_valid, null);
  const standard = decoderFixture(t);
  assert.equal(openSimulation(standard.attach()).index.model.channel_balance, undefined);
  standard.reference.channel_balance = {};
  assert.throws(() => openSimulation(standard.attach()), /reference.channel_balance/);
});

test('malformed channel provenance, foreign converters and mixed reference digests are rejected', t => {
  for (const edit of [
    m => delete m.converter, m => delete m.channel_balance, m => m.converter = 'siant-bf16-v1',
    m => m.channel_balance.version = 2, m => m.channel_balance.powers_sha256 = 'bad',
    m => m.channel_balance.corpus_sha256 = 'z'.repeat(64), m => delete m.channel_balance.source_f32_sha256,
    m => m.channel_balance.path = 'untrusted',
  ]) {
    const f = channelFixture(t);
    edit(f.manifest.model);
    assert.throws(() => openSimulation(f.write()), /decoder.channel_balance/);
  }
  assert.throws(() => openSimulation(channelFixture(t, 'f32').directory), /decoder.channel_balance/);
  for (const mutate of [
    r => delete r.converter, r => delete r.channel_balance, r => r.converter = 'siant-bf16-v1',
    r => r.channel_balance.powers_sha256 = 'f'.repeat(64),
    r => r.channel_balance.source_f32_sha256 = 'e'.repeat(64),
    r => r.channel_balance.corpus_sha256 = 'd'.repeat(64),
  ]) {
    const f = channelFixture(t);
    mutate(f.reference);
    assert.throws(() => openSimulation(f.attach()), /reference.channel_balance/);
  }
  const f = channelFixture(t);
  f.manifest.model.channel_balance.powers_sha256 = f.reference.channel_balance.powers_sha256 = '9'.repeat(64);
  f.write();
  assert.throws(() => openSimulation(f.attach()), /reference.digest/);
});

test('batch ledger retention, position ranges and normalization traffic are explicit without reading frame files', t => {
  for (const ledger of ['full', 'digest']) {
    const f = ledgerFixture(t, ledger);
    symlinkSync('manifest.json', f.directory + '/batches.jsonl');
    const actual = ledger === 'full' ? process.env.SIANT_WEBUI_LEDGER_FULL : process.env.SIANT_WEBUI_LEDGER;
    for (const path of [f.directory, actual].filter(Boolean)) {
      const { index, extras } = openSimulation(path);
      assert.equal(index.frame_replayable, ledger === 'full');
      assert.equal(index.ledger, ledger);
      assert.equal(index.norm_policy, 'resident');
      assert.equal(index.batches_file, undefined);
      const steps = index.positions.map(p => extras.get('validation/' + p.position));
      assert.equal(steps.reduce((n, p) => n + p.batches_bytes, 0), index.batches_bytes);
      assert.equal(steps.at(-1).last_batch, index.batch_count);
    }
  }
  for (const edit of [
    s => s.frame_replayable = true, s => s.batches_file = '/private', s => s.batches_sha256 = 'bad',
    s => s.batch_count--, s => s.batches_bytes++, s => s.positions[2].first_batch++,
    s => s.positions[0].batches_sha256 = 'bad', s => s.positions[3].last_batch--,
  ]) {
    const f = ledgerFixture(t);
    edit(f.summary);
    assert.throws(() => openSimulation(f.write()), /ledger/);
  }
});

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
  greedy.reference.first_mismatch.reference = { id: 12, margin: 1.5 };
  assert.throws(() => openSimulation(greedy.attach()), /reference.greedy/);
});

test('decoder compares greedy choices from the last fixed position, including forced history', t => {
  const f = samplingFixture(t);
  const { index, extras } = openSimulation(f.bind());
  assert.equal(index.numeric_valid, true);
  assert.deepEqual(index.input_ids, [2,5,7,8]);
  assert.deepEqual(index.generated_ids, [8,9]);
  assert.equal(index.stop_reason, 'max_new_tokens');
  assert.equal(extras.get('validation/2').reference.greedy.id, 8);
  assert.equal(extras.get('validation/3').reference.reference_greedy.id, 9);
  delete f.reference.run_adapter;
  assert.equal(openSimulation(f.attach()).index.numeric_valid, true);
  f.reference.positions[2].greedy.id = 42;
  assert.throws(() => openSimulation(f.attach()), /reference.prediction/);
  for (const [settings, expected] of [
    [{ generated: [] }, 'prefix_complete'], [{ generated: [7] }, 'eos'],
    [{ forced: [], generated: [11], max: 4, eos: 11 }, 'eos'],
    [{ forced: [7,12], generated: [11] }, 'max_new_tokens'],
  ]) {
    const run = openSimulation(samplingFixture(t, settings).bind()).index;
    assert.equal(run.stop_reason, expected);
    assert.equal(run.numeric_valid, true);
  }
});

test('a divergence in the fixed history has no selection and never validates the suffix', t => {
  const f = samplingFixture(t, { forced: [7,12], generated: [8] });
  const r = f.reference;
  const first = { position: 2, layer: 0, index: 4, field: 'x', actual: 2, reference: 1, absolute_error: 1 };
  r.positions.pop();
  r.input_ids.pop();
  r.positions[2].max_abs_by_field.x = 1;
  Object.assign(r.positions[2], { numeric_valid: false, first_mismatch: first, differing_binary32: 1 });
  Object.assign(r, { elements: 147072 * 3, numeric_valid: false, first_mismatch: first, generated_ids: [],
    max_abs_error: 1, differing_binary32: 1 });
  const { index, extras } = openSimulation(f.bind());
  assert.equal(index.numeric_valid, false);
  assert.equal(index.validation.positions_checked, 3);
  assert.equal(extras.get('validation/3').reference, undefined);
  r.generated_ids.push(42);
  assert.throws(() => openSimulation(f.attach()), /reference.inputs/);
});

test('decoder rejects early EOS feedback and inconsistent boundaries even with rebound digests', t => {
  for (const settings of [{ generated: [7,8] }, { generated: [8], max: 2 }]) {
    assert.throws(() => openSimulation(samplingFixture(t, settings).bind()), /decoder.stop/);
  }
  for (const edit of [
    f => f.manifest.experiment.eos_id = 49152,
    f => f.manifest.experiment.eos_id = null,
    f => f.summary.stop_reason = 'eos',
    f => f.summary.positions[2].phase = 'decode',
    f => { f.summary.ttft_ns--; f.summary.token_times_ns = f.summary.token_times_ns.map(n => n - 1); },
    f => f.reference.run_adapter.first_sample_position--,
    f => f.reference.run_adapter.eos_id = 0,
    f => f.reference.run_adapter.stop_reason = 'prefix_complete',
    f => f.reference.run_adapter.oracle_sha256 = 'unknown',
    f => f.reference.positions[3].reference_greedy.id = 42,
  ]) {
    const f = samplingFixture(t);
    edit(f);
    assert.throws(() => openSimulation(f.bind()), /decoder\.(prompt|stop|inputs)|reference\.(run_adapter|prediction)/);
  }
});

const generation = process.env.SIANT_WEBUI_GENERATION;
if (generation) test('real W8A8 generation reports agree on every sampled position and stop reason', () => {
  for (const [name, first, generated, stop] of [
    ['control', 0, [6515], 'max_new_tokens'], ['combined', 5, [3575], 'max_new_tokens'],
    ['custom-eos', 4, [260], 'eos'], ['forced-eos', 5, [3575,282], 'max_new_tokens'],
  ]) {
    const { index, extras } = openSimulation(generation + '/' + name);
    assert.deepEqual(index.generated_ids, generated);
    assert.equal(index.stop_reason, stop);
    assert.equal(index.past, first + generated.length);
    assert.equal(index.numeric_valid, true);
    assert.equal(index.validation.elements, index.past * 147072);
    assert.equal(index.validation.differing_binary32, 0);
    for (const [i, id] of generated.entries()) {
      assert.equal(extras.get('validation/' + (first + i)).reference.reference_greedy.id, id);
    }
  }
});

test('paired projections require two or four nodes with two windows each', t => {
  const f = decoderFixture(t);
  for (const [nodes, windows, supported] of [[4,2,true],[2,2,true],[8,2,false],[1,2,false],[4,1,false]]) {
    Object.assign(f.manifest.experiment, { schedule: 'paired', windows_per_node: windows });
    f.manifest.hardware.node_count = nodes;
    Object.assign(f.summary, { schedule: 'paired', windows_per_node: windows, node_count: nodes, nodes: [] });
    if (supported) assert.equal(openSimulation(f.write()).index.schedule, 'paired');
    else assert.throws(() => openSimulation(f.write()), /paired/);
  }
  const path = process.env.SIANT_WEBUI_PAIRED;
  if (!path) return;
  for (const nodes of [2, 4]) {
    for (const precision of ['f32', 'w8a8', 'w4a8']) {
      const run = openSimulation(`${path}-tiny-${nodes}-${precision}`).index;
      assert.equal(run.schedule, 'paired');
      assert.equal(run.node_count, nodes);
      assert.equal(run.precision, precision);
      assert.equal(run.windows_per_node, 2);
    }
  }
  assert.equal(openSimulation(path + '-smol-4-w8a8').index.schedule, 'paired');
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
