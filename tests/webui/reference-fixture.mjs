import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { modelFixture } from './model-fixture.mjs';

export function decoderFixture(t, mode = 'full') {
  const base = modelFixture(t, mode);
  const { manifest, summary, validation, directory } = base;
  const model = manifest.model;
  const experiment = manifest.experiment;
  const id = 'HuggingFaceTB/SmolLM2-135M';
  const hash = name => createHash('sha256').update(readFileSync(directory + '/' + name)).digest('hex');
  Object.assign(model, { id, model_id: id, revision: '1'.repeat(40), layers: 30, heads: 9, kv_heads: 3,
    context: 512, hidden_size: 576, head_dim: 64, vocab_size: 49152, image_bytes: 135439104,
    image: { file: 'do-not-open.bin', sha256: '2'.repeat(64), bytes: 135439104 } });
  Object.assign(experiment, { workload: 'decoder', prompt_ids: [2,5,7], forced_ids: [], replay_ids: [7,7],
    max_new_tokens: 2, trace: true });
  Object.assign(summary, { executed_numeric: mode !== 'timing', numeric_checked: false, numeric_valid: null,
    batch_count: 120000, batches_file: '/private/file', weight_read_bytes: 300,
    distinct_weight_bytes: 100, weight_read_factor: 3, cpu_busy_max_over_mean: 1.2 });
  Object.assign(validation, { executed_numeric: mode !== 'timing', numeric_checked: false, numeric_valid: null,
    reference: 'External ordered binary32 comparison required', max_abs_error: null });
  for (const step of validation.steps) {
    step.layers = mode === 'timing' ? [] : Array.from({ length: model.layers }, (_, layer) => ({
      layer, producer_batch: step.position * 30000 + layer * 800 + 782, max_abs_error: null, valid: null,
    }));
    step.max_abs_error = null;
  }
  const reference = {
    schema_version: 1, reference: 'siant-numpy-ordered-binary32-v1', measured_hardware: false,
    precision: summary.precision, revision: model.revision, image_sha256: model.image.sha256,
    id: experiment.id, workload: experiment.workload, mode, prompt_ids: experiment.prompt_ids.slice(),
    forced_ids: [], max_new_tokens: 2, generated_ids: [7,7], input_ids: summary.input_ids.slice(),
    numeric_checked: true, numeric_valid: true, first_mismatch: null, atol: 1e-5, rtol: 1e-4,
    elements: 147072 * 4, differing_binary32: 0, max_abs_error: 0, validation_sha256: '3'.repeat(64),
    generated_text: 'private-content', tokenizer: { file: '/private/file' },
    positions: summary.input_ids.map((input_id, position) => ({
      position, input_id, elements: 147072, differing_binary32: 0, numeric_valid: true, first_mismatch: null,
      max_abs_by_field: { q: 0, q_rope: 0, k: 0, v: 0, heads: 0, h: 0, x: 0, logits: 0 },
      greedy: { id: 7, margin: 1.5 }, reference_greedy: { id: 7, margin: 1.5 },
    })),
  };
  const attach = () => {
    writeFileSync(directory + '/reference-check.json', JSON.stringify(reference));
    return directory;
  };
  base.write();
  Object.assign(reference, { manifest_sha256: hash('manifest.json'), summary_sha256: hash('summary.json'),
    validation_summary_sha256: hash('validation-summary.json') });
  return { ...base, reference, attach };
}

export const channelFixture = (t, precision = 'w8a8', mode = 'full') =>
  convertedFixture(t, precision, mode, false);
export const rowFixture = (t, precision = 'w4a8') =>
  convertedFixture(t, precision, 'full', true);

function convertedFixture(t, precision, mode, row) {
  const f = decoderFixture(t, mode);
  const { manifest, summary, validation, reference } = f;
  for (const record of [manifest.model, manifest.experiment, summary, validation, reference]) {
    record.precision = precision;
  }
  const conversion = row ? {
    converter: 'siant-row-fit-v1',
    row_fit: { version: 1, corpus_sha256: 'a'.repeat(64), source_f32_sha256: 'b'.repeat(64),
      steps_sha256: 'e'.repeat(64) },
  } : {
    converter: 'siant-channel-pow2-v1',
    channel_balance: { version: 1, corpus_sha256: 'a'.repeat(64), source_f32_sha256: 'b'.repeat(64),
      powers_sha256: (precision === 'w4a8' ? 'c' : 'd').repeat(64) },
  };
  if (row) manifest.model.quantization = 'row-symmetric-rne-fitted-w4-v1';
  Object.assign(manifest.model, conversion);
  Object.assign(reference, structuredClone(conversion));
  bindReference(f);
  return f;
}

function bindReference(f) {
  f.write();
  for (const name of ['manifest', 'summary', 'validation-summary']) {
    const file = readFileSync(f.directory + '/' + name + '.json');
    f.reference[name.replace('-', '_') + '_sha256'] = createHash('sha256').update(file).digest('hex');
  }
}

// Keep the prompt and feedback distinct from the forced EOS in the middle.
export function samplingFixture(t, { forced = [7], generated = [8,9], max = generated.length, eos = 7 } = {}) {
  const f = decoderFixture(t);
  const { manifest, summary, validation, reference } = f;
  const prompt = [2,5];
  const fixed = [...prompt, ...forced];
  const first = fixed.length - 1;
  const input = [...fixed, ...generated.slice(0, -1)];
  const times = generated.map((_, i) => (fixed.length + i) * 50000000);
  const stop = !max ? 'prefix_complete' : generated.at(-1) === eos ? 'eos' : 'max_new_tokens';
  Object.assign(manifest.experiment, { prompt_ids: prompt, forced_ids: forced, replay_ids: [],
    max_new_tokens: max, eos_id: eos });
  Object.assign(summary, { input_ids: input, generated_ids: generated, token_times_ns: times,
    ttft_ns: times[0] ?? null, tokens_per_second: times.length > 1 ? 20 : null,
    sim_time_ns: input.length * 50000000, past: input.length, stop_reason: stop });
  Object.assign(reference, { prompt_ids: [...prompt], forced_ids: [...forced], generated_ids: [...generated],
    input_ids: [...input], max_new_tokens: max, elements: 147072 * input.length,
    run_adapter: { name: 'siant-smollm2-run-v1', adapter_sha256: 'b'.repeat(64), oracle_sha256: 'c'.repeat(64),
      eos_id: eos, first_sample_position: max ? first : null, stop_reason: stop } });
  for (const list of [summary.positions, validation.steps, reference.positions]) list.length = input.length;
  for (const [i, input_id] of input.entries()) {
    const phase = i < prompt.length ? 'prefill' : i < fixed.length ? 'forced' : 'decode';
    for (const list of [summary.positions, validation.steps]) Object.assign(list[i], { input_id, phase });
    const id = generated[i - first] ?? 42;
    Object.assign(reference.positions[i], { input_id, greedy: { id, margin: 1.5 }, reference_greedy: { id, margin: 1.5 } });
  }
  return { ...f, bind: () => { bindReference(f); return f.attach(); } };
}

export function longFixture(t, count = 512) {
  const f = ledgerFixture(t);
  const { manifest, summary, validation, reference, directory } = f;
  const ids = Array.from({ length: count }, (_, i) => 500 + i);
  const times = i => i * 1800000000 + i * i * 300000;
  const positions = ids.map((input_id, position) => ({
    input_id, position, phase: 'prefill', start_ns: times(position), end_ns: times(position + 1),
    host_start_ns: times(position + 1) - 1100, past_after: position + 1,
    first_batch: position * 30000 + 1, last_batch: (position + 1) * 30000, batch_count: 30000,
    batches_bytes: 1000000, batches_sha256: 'a'.repeat(64),
  }));
  Object.assign(manifest.experiment, { prompt_ids: ids, max_new_tokens: 0, replay_ids: [] });
  Object.assign(summary, { positions, input_ids: ids, generated_ids: [], token_times_ns: [],
    ttft_ns: null, tokens_per_second: null, sim_time_ns: times(count), stop_reason: 'prefix_complete',
    past: count, batch_count: 30000 * count, batches_bytes: 1000000 * count });
  validation.steps = positions.map(p => ({
    ...p, layers: validation.steps[0].layers.map(l => ({ ...l, producer_batch: l.producer_batch + p.position * 30000 })),
  }));
  Object.assign(reference, { input_ids: ids, generated_ids: [], max_new_tokens: 0, prompt_ids: ids,
    elements: 147072 * count, positions: ids.map((input_id, position) => ({ ...reference.positions[0],
      input_id, position, greedy: null, reference_greedy: null })) });
  f.write();
  writeFileSync(directory + '/validation-summary.json', JSON.stringify(validation, null, 2));
  for (const name of ['manifest', 'summary', 'validation-summary']) {
    const bytes = readFileSync(directory + '/' + name + '.json');
    reference[name.replace('-', '_') + '_sha256'] = createHash('sha256').update(bytes).digest('hex');
  }
  f.attach();
  return f;
}

export function ledgerFixture(t, ledger = 'digest') {
  const f = decoderFixture(t);
  Object.assign(f.manifest.experiment, { ledger, norm_policy: 'resident' });
  Object.assign(f.summary, {
    ledger, frame_replayable: ledger === 'full', batches_file: ledger === 'full' ? 'batches.jsonl' : null,
    batches_bytes: 4000000, batches_sha256: 'a'.repeat(64), norm_policy: 'resident',
    norm_read_bytes: 140544, norm_reserved_bytes_per_node: 36864, norm_reused_bytes: 421632,
  });
  for (const [i, p] of f.summary.positions.entries()) Object.assign(p, {
    batch_count: 30000, first_batch: i * 30000 + 1, last_batch: (i + 1) * 30000,
    batches_bytes: 1000000, batches_sha256: String(i).repeat(64),
  });
  f.write();
  return f;
}
