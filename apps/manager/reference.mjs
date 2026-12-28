import { isDeepStrictEqual } from 'node:util';
import { check, fields, hasEntry, nonnegative, object, readJSON } from './report-files.mjs';

const modelId = 'HuggingFaceTB/SmolLM2-135M';
const hash = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s);
const metric = x => Number.isFinite(x) && x >= 0;
const values = ['q', 'q_rope', 'k', 'v', 'heads', 'h', 'x', 'logits'];

const channelConverter = 'siant-channel-pow2-v1';
const nativeConverter = 'siant-bf16-v1';
const rowConverter = 'siant-row-fit-v1';
const fittedQuantization = 'row-symmetric-rne-fitted-w4-v1';

function conversion(m, report) {
  if (Object.hasOwn(m, 'row_fit') || m.converter === rowConverter || m.quantization === fittedQuantization) {
    const fit = m.row_fit;
    const keys = ['corpus_sha256', 'steps_sha256', 'source_f32_sha256'];
    check(!Object.hasOwn(m, 'channel_balance') && m.converter === rowConverter &&
      m.quantization === fittedQuantization && report.precision === 'w4a8' &&
      object(fit) && fit.version === 1 && Object.keys(fit).length === 4 &&
      keys.every(key => hash(fit[key])), 'decoder.row_fit');
    report.model.converter = rowConverter;
    report.model.quantization = fittedQuantization;
    report.model.row_fit = { version: 1, ...fields(fit, keys, hash) };
    return;
  }
  if (!Object.hasOwn(m, 'channel_balance') && m.converter !== channelConverter) {
    // Keep archives predating explicit converter names readable. Expose no
    // unrecognized manifest text and never read referenced model files.
    if (m.converter === nativeConverter) report.model.converter = nativeConverter;
    return;
  }
  const balance = m.channel_balance;
  const keys = ['corpus_sha256', 'powers_sha256', 'source_f32_sha256'];
  check(m.converter === channelConverter && ['w8a8', 'w4a8'].includes(report.precision) &&
    object(balance) && balance.version === 1 && Object.keys(balance).length === 4 &&
    keys.every(key => hash(balance[key])), 'decoder.channel_balance');
  report.model.converter = channelConverter;
  report.model.channel_balance = { version: 1, ...fields(balance, keys, hash) };
}

const eosId = experiment => Object.hasOwn(experiment, 'eos_id') ? experiment.eos_id : 0;
const prefixLength = e => e.prompt_ids.length + e.forced_ids.length;

export function decoder(manifest, result, report) {
  const m = manifest.model;
  const e = manifest.experiment;
  check(m.id === modelId && m.model_id === modelId && typeof m.revision === 'string' &&
    /^[a-f0-9]{40}$/.test(m.revision) && hash(m.image?.sha256) && nonnegative(m.image.bytes) &&
    m.image.bytes > 0 && (report.model.image_bytes == null || report.model.image_bytes === m.image.bytes),
  'decoder.model');
  // A deadline can end the first position before a numerical result is produced.
  const interrupted = report.status !== 'OK' && result.stop_reason === 'error' &&
    report.past === 0 && !report.generated_ids.length && result.executed_numeric === false;
  const work = !['probe', 'reset'].includes(result.stop_reason) && !interrupted;
  check(result.executed_numeric === (report.mode !== 'timing' && work) &&
    result.numeric_checked === false && result.numeric_valid === null &&
    nonnegative(result.batch_count), 'decoder.execution');
  const eos = eosId(e);
  check([e.prompt_ids, e.forced_ids, e.replay_ids].every(list => Array.isArray(list) &&
    list.length <= 512 && list.every(x => nonnegative(x) && x < m.vocab_size)) &&
    e.prompt_ids.length && nonnegative(e.max_new_tokens) &&
    prefixLength(e) + Math.max(0, e.max_new_tokens - 1) <= m.context &&
    nonnegative(eos) && eos < m.vocab_size, 'decoder.prompt');
  const fixed = [...e.prompt_ids, ...e.forced_ids];
  const next = report.mode === 'timing' ? report.replayed_ids : report.generated_ids;
  check(next.length <= e.max_new_tokens &&
    (report.mode !== 'timing' || next.every((x, i) => e.replay_ids[i] === x)), 'decoder.output');
  const expected = [...fixed, ...next.slice(0, -1)];
  if (report.status === 'OK') {
    // Only a selection can end generation. A prompt or forced input may
    // contain the same ID. EOS takes precedence at the output limit.
    const stop = !e.max_new_tokens ? 'prefix_complete' : next.at(-1) === eos ? 'eos' : 'max_new_tokens';
    check(report.stop_reason === stop && !next.slice(0, -1).includes(eos) &&
      (stop === 'eos' || next.length === e.max_new_tokens), 'decoder.stop');
    check(isDeepStrictEqual(expected, report.input_ids) && Array.isArray(result.positions) &&
      result.positions.every((p, i) => p?.phase === (i < e.prompt_ids.length ? 'prefill' :
        i < fixed.length ? 'forced' : 'decode')) &&
      next.every((_, i) => report.token_times_ns[i] === result.positions[fixed.length - 1 + i]?.end_ns),
      'decoder.inputs');
  }
  Object.assign(report.model, {
    model_id: modelId, revision: m.revision, image_bytes: m.image.bytes, image_sha256: m.image.sha256,
  });
  conversion(m, report);
  Object.assign(report, { executed_numeric: result.executed_numeric, batch_count: result.batch_count });
}

function checkedRead(dir, digests, report, manifest, limit) {
  const record = readJSON(dir, 'reference-check.json', limit, digests);
  check(record.schema_version === 1 && record.reference === 'siant-numpy-ordered-binary32-v1' &&
    report.status === 'OK' && report.executed_numeric && record.measured_hardware === false &&
    record.numeric_checked === true && typeof record.numeric_valid === 'boolean' &&
    record.id === report.id && record.workload === report.workload && record.mode === report.mode &&
    record.precision === report.precision && record.image_sha256 === report.model.image_sha256 &&
    record.revision === report.model.revision && hash(record.validation_sha256), 'reference.identity');
  for (const [name, key] of [
    ['manifest.json', 'manifest_sha256'], ['summary.json', 'summary_sha256'],
    ['validation-summary.json', 'validation_summary_sha256'],
  ]) check(record[key] === digests.get(name), 'reference.digest');
  if (report.model.row_fit || Object.hasOwn(record, 'row_fit') || record.converter === rowConverter ||
      record.quantization === fittedQuantization) {
    check(!Object.hasOwn(record, 'channel_balance') && record.converter === rowConverter &&
      report.model.converter === rowConverter && isDeepStrictEqual(record.row_fit, report.model.row_fit) &&
      (!Object.hasOwn(record, 'quantization') || record.quantization === fittedQuantization), 'reference.row_fit');
  } else if (report.model.channel_balance || Object.hasOwn(record, 'channel_balance') ||
      Object.hasOwn(record, 'converter')) {
    check(record.converter === report.model.converter &&
      isDeepStrictEqual(record.channel_balance, report.model.channel_balance), 'reference.channel_balance');
  }
  const e = manifest.experiment;
  const complete = record.numeric_valid || !e.max_new_tokens;
  if (Object.hasOwn(record, 'run_adapter')) {
    const adapter = record.run_adapter;
    check(adapter?.name === 'siant-smollm2-run-v1' && hash(adapter.adapter_sha256) && hash(adapter.oracle_sha256) &&
      adapter.eos_id === eosId(e) && adapter.stop_reason === report.stop_reason &&
      adapter.first_sample_position === (e.max_new_tokens ? prefixLength(e) - 1 : null), 'reference.run_adapter');
  }
  check(Array.isArray(record.input_ids) && record.input_ids.length === record.positions?.length &&
    isDeepStrictEqual(record.input_ids, complete ? report.input_ids : report.input_ids.slice(0, record.input_ids.length)) &&
    Array.isArray(record.generated_ids) && record.generated_ids.length ===
      (e.max_new_tokens ? Math.max(0, record.input_ids.length - prefixLength(e) + 1) : 0) &&
    (complete ? isDeepStrictEqual(record.generated_ids, report.generated_ids) :
      record.generated_ids.length <= report.generated_ids.length) &&
    isDeepStrictEqual(record.prompt_ids, e.prompt_ids) && isDeepStrictEqual(record.forced_ids, e.forced_ids) &&
    record.max_new_tokens === e.max_new_tokens, 'reference.inputs');
  return record;
}

function greedy(g, vocab) {
  if (g == null) return null;
  check(object(g) && nonnegative(g.id) && g.id < vocab && metric(g.margin), 'reference.greedy');
  return { id: g.id, margin: g.margin };
}

function mismatch(m, report) {
  if (m == null) return null;
  check(object(m) && nonnegative(m.position) && m.position < report.positions.length &&
    (m.layer == null || (nonnegative(m.layer) && m.layer < report.model.layers)) &&
    typeof m.field === 'string' && /^[a-z][a-z0-9_]{0,31}$/.test(m.field), 'reference.mismatch');
  if (m.field === 'greedy') {
    const expected = greedy(m.reference, report.model.vocab_size);
    const actual = greedy(m.actual, report.model.vocab_size);
    check(actual && expected && actual.id !== expected.id, 'reference.greedy');
    return { position: m.position, field: 'greedy', expected: expected.id, actual: actual.id };
  }
  check(values.includes(m.field) && Number.isFinite(m.reference) && Number.isFinite(m.actual) &&
    metric(m.absolute_error), 'reference.mismatch');
  return { field: m.field, ...fields(m, ['position', 'layer', 'head', 'index', 'producer_batch']),
    expected: m.reference, actual: m.actual, ...fields(m, ['absolute_error', 'allowed'], metric) };
}

// An optional independent check is bound to the exact three compact files.
// The browser sees whitelisted counts/metrics only, never text, vectors,
// training files, arbitrary keys, paths, or tokens decoded by third-party code.
export function verifyReference(dir, manifest, digests, report, extras, limit) {
  if (!hasEntry(dir, 'reference-check.json')) return;
  const record = checkedRead(dir, digests, report, manifest, limit);
  check(Array.isArray(record.positions) && record.positions.length <= report.positions.length &&
    record.positions.length > 0 && metric(record.atol) && metric(record.rtol) &&
    metric(record.max_abs_error), 'reference.positions');
  let elements = 0;
  let different = 0;
  let maximum = 0;
  let correct = true;
  const firstSample = prefixLength(record) - 1;
  for (const [i, p] of record.positions.entries()) {
    check(object(p) && p.position === i && p.input_id === report.input_ids[i] &&
      nonnegative(p.elements) && p.elements > 0 && nonnegative(p.differing_binary32) &&
      p.differing_binary32 <= p.elements && typeof p.numeric_valid === 'boolean' &&
      object(p.max_abs_by_field) && values.every(k => metric(p.max_abs_by_field[k])),
    'reference.position');
    const metrics = fields(p.max_abs_by_field, values, metric);
    const max = Math.max(...Object.values(metrics));
    elements += p.elements;
    different += p.differing_binary32;
    maximum = Math.max(maximum, max);
    let positionValid = p.numeric_valid;
    if (record.max_new_tokens && i >= firstSample) {
      const output = i - firstSample;
      check(p.greedy?.id === report.generated_ids[output] &&
        p.reference_greedy?.id === record.generated_ids[output], 'reference.prediction');
      positionValid &&= p.greedy.id === p.reference_greedy.id;
    }
    correct &&= positionValid;
    const detail = extras.get(`validation/${i}`);
    detail.reference = {
      elements: p.elements, differing_binary32: p.differing_binary32, max_abs_by_field: metrics,
      numeric_valid: positionValid, greedy: greedy(p.greedy, report.model.vocab_size),
      reference_greedy: greedy(p.reference_greedy, report.model.vocab_size),
    };
    report.positions[i].max_abs_error = detail.max_abs_error = max;
  }
  const initial = record.positions.findIndex((_, i) => !extras.get(`validation/${i}`).reference.numeric_valid);
  check(correct || (record.first_mismatch?.position === initial &&
    (!record.max_new_tokens || initial === record.positions.length - 1)), 'reference.first_mismatch');
  if (record.first_mismatch?.field === 'greedy') {
    const output = initial - firstSample;
    check(record.max_new_tokens && output >= 0 &&
      record.first_mismatch.actual?.id === report.generated_ids[output] &&
      record.first_mismatch.reference?.id === record.generated_ids[output], 'reference.greedy');
  }
  check(nonnegative(elements) && elements === record.elements && different === record.differing_binary32 &&
    maximum === record.max_abs_error && correct === record.numeric_valid &&
    (!correct || record.first_mismatch == null), 'reference.total');
  report.numeric_checked = true;
  report.numeric_valid = correct;
  report.validation = {
    numeric_checked: true, numeric_valid: correct, reference: record.reference, independent: true,
    positions_checked: record.positions.length, elements, differing_binary32: different, max_abs_error: maximum,
    atol: record.atol, rtol: record.rtol, first_mismatch: mismatch(record.first_mismatch, report),
  };
}
