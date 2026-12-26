import { createHash } from 'node:crypto';
import { check, fields, nonnegative, object, readJSON } from './report-files.mjs';
import { timelines } from './timeline.mjs';
import { decoder, verifyReference } from './reference.mjs';

const tiny = new Set(['tiny-zero', 'tiny-dense']);
export const isModel = manifest => tiny.has(manifest.experiment?.workload) ||
  ['decoder', 'smollm2-135m'].includes(manifest.experiment?.workload);
const positive = value => nonnegative(value) && value > 0;
const metric = value => Number.isFinite(value) && value >= 0;
const maxPositions = 512;

function ids(values, vocab) {
  check(Array.isArray(values) && values.length <= maxPositions &&
    values.every(n => nonnegative(n) && n < vocab), 'token_ids');
  return values;
}

function inference(r, summary, model) {
  const { mode, sim_time_ns: total } = summary;
  const result = {
    kind: 'model', precision: r.precision, stop_reason: r.stop_reason,
    input_ids: ids(r.input_ids, model.vocab_size),
    generated_ids: ids(r.generated_ids, model.vocab_size),
    replayed_ids: ids(r.replayed_ids, model.vocab_size),
    ...fields(r, ['past', 'ttft_ns', 'kv_block', 'kv_read_bytes', 'kv_write_bytes',
      'kv_capacity_bytes', 'host_ddr_read_bytes', 'host_read_ns', 'host_sample_ns', 'ddr_allocated_bytes']),
    ...fields(r, ['weight_read_bytes', 'distinct_weight_bytes', 'compute_busy_ns', 'submitted_batches',
      'mcu_instructions', 'control_instructions', 'mcu_request_frames', 'control_request_frames',
      'mcu_response_frames', 'control_response_frames']),
    ...fields(r, ['tokens_per_second', 'weight_read_factor', 'cpu_busy_max_over_mean',
      'token_interval_median_ns', 'token_interval_p95_ns'], metric),
  };
  check(['max_new_tokens', 'prefix_complete', 'eos', 'probe', 'reset', 'error'].includes(r.stop_reason) &&
    nonnegative(total) && nonnegative(result.past) && result.past <= model.context, 'inference');
  if (result.weight_read_factor != null) {
    check(positive(result.distinct_weight_bytes) && nonnegative(result.weight_read_bytes) &&
      Math.abs(result.weight_read_bytes / result.distinct_weight_bytes - result.weight_read_factor) <= 1e-7,
    'weight_read_factor');
  }
  const timing = mode === 'timing';
  const outputs = timing ? result.replayed_ids : result.generated_ids;
  check(!(timing ? result.generated_ids : result.replayed_ids).length, 'output_mode');
  const times = r.token_times_ns;
  check(Array.isArray(times) && times.length === outputs.length &&
    times.every((n, i) => nonnegative(n) && n <= total && (!i || n > times[i-1])) &&
    result.ttft_ns === (times[0] ?? null), 'token_times_ns');
  const speed = result.tokens_per_second;
  if (times.length < 2) check(speed === null, 'tokens_per_second');
  else {
    const rate = (times.length - 1) * 1e9 / (times.at(-1) - times[0]);
    check(speed != null && Math.abs(rate - speed) <= rate * 1e-8, 'tokens_per_second');
  }
  return { ...result, token_times_ns: times };
}

function firstMismatch(m, model, positions) {
  if (m == null) return null;
  check(object(m) && nonnegative(m.position) && m.position < positions.length &&
    (m.layer == null || (nonnegative(m.layer) && m.layer < model.layers)) &&
    (m.head == null || (nonnegative(m.head) && m.head < model.heads)) &&
    typeof m.field === 'string' && /^[a-z][a-z0-9_]{0,31}$/.test(m.field), 'first_mismatch');
  return { field: m.field, ...fields(m, ['position', 'layer', 'index', 'head', 'producer_batch']),
    ...fields(m, ['expected', 'actual'], Number.isFinite), ...fields(m, ['absolute_error'], metric) };
}

// Serve only the per-position scalars and a bounded number of layer records.
// Even if someone copied the vector-rich validation.json here, no vectors,
// filenames or model metadata strings are returned to the browser.
function validation(v, r, report, model, extras) {
  const { id, repetition, numeric_checked: checked, numeric_valid: valid, mode } = report;
  check(v.schema_version === '0.1' && v.id === id && v.repetition === repetition &&
    v.precision === r.precision && typeof checked === 'boolean' && v.numeric_checked === checked &&
    r.numeric_checked === checked && v.numeric_valid === valid && r.numeric_valid === valid &&
    (!checked || (mode !== 'timing' && typeof valid === 'boolean')), 'validation');
  check(Array.isArray(r.positions) && r.positions.length === r.input_ids.length &&
    Array.isArray(v.steps) && v.steps.length === r.positions.length &&
    v.steps.length * model.layers <= 16384, 'positions');
  const positions = r.positions.map((item, i) => {
    const step = v.steps[i];
    check(object(item) && object(step) && item.position === i && item.input_id === r.input_ids[i] &&
      ['prefill', 'decode', 'forced'].includes(item.phase) && nonnegative(item.start_ns) &&
      nonnegative(item.end_ns) && item.end_ns >= item.start_ns && item.end_ns <= report.sim_time_ns &&
      (!i || item.start_ns >= r.positions[i - 1].end_ns) &&
      (item.host_start_ns == null || (nonnegative(item.host_start_ns) &&
        item.host_start_ns >= item.start_ns && item.host_start_ns <= item.end_ns)) &&
      (item.past_after === i + 1 || (i === r.positions.length - 1 &&
        r.status !== 'OK' && item.past_after === i)), 'position');
    const position = { phase: item.phase,
      ...fields(item, ['position', 'input_id', 'start_ns', 'end_ns', 'host_start_ns', 'past_after']) };
    check(Object.keys(position).every(k => (step[k] ?? null) === position[k]), 'validation.step');
    const layers = [];
    if (report.executed_numeric) {
      check(Array.isArray(step.layers) && step.layers.length <= model.layers &&
        (r.status !== 'OK' || step.layers.length === model.layers), 'validation.batches');
      for (const row of step.layers) {
        check(object(row) && row.layer === layers.length && positive(row.producer_batch) &&
          row.valid == null && row.max_abs_error == null, 'validation.batch');
        layers.push({ layer: row.layer, producer_batch: row.producer_batch });
      }
    } else if (checked) {
      check(Array.isArray(step.layers) && step.layers.length <= model.layers &&
        (!valid || step.layers.length === model.layers), 'validation.layers');
      for (const layer of step.layers) {
        check(object(layer) && layer.layer === layers.length && typeof layer.valid === 'boolean' &&
          (!valid || layer.valid) && metric(layer.max_abs_error) && positive(layer.producer_batch),
        'validation.layer');
        layers.push({ layer: layer.layer, valid: layer.valid, max_abs_error: layer.max_abs_error,
          producer_batch: layer.producer_batch });
      }
      Object.assign(position, fields(step, ['max_abs_error'], metric));
    }
    extras.set(`validation/${i}`, { id, repetition, ...position, layers });
    return position;
  });
  check((positions.at(-1)?.past_after ?? 0) === r.past, 'past');
  const review = { numeric_checked: checked, numeric_valid: valid };
  if (checked) {
    check(typeof v.reference === 'string' && v.reference.length <= 120 &&
      /^[a-zA-Z0-9 .,+_-]+$/.test(v.reference.replaceAll('Q8/Q4', 'Q8 Q4')) &&
      (!valid || v.first_mismatch == null), 'validation.reference');
    Object.assign(review, fields(v, ['atol', 'rtol', 'max_abs_error'], metric), {
      reference: v.reference, first_mismatch: firstMismatch(v.first_mismatch, model, positions),
    });
  }
  return { positions, validation: review };
}

function batchAccounting(experiment, result, report, extras) {
  if (result.norm_policy != null) {
    check(['stream', 'resident', 'distributed'].includes(result.norm_policy) &&
      result.norm_policy === experiment.norm_policy, 'norm_policy');
    Object.assign(report, { norm_policy: result.norm_policy },
      fields(result, ['norm_read_bytes', 'norm_reserved_bytes_per_node', 'norm_reused_bytes']));
  }
  if (experiment.ledger == null && result.ledger == null) return;
  const full = result.ledger === 'full';
  const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
  check((full || result.ledger === 'digest') && result.ledger === experiment.ledger &&
    result.frame_replayable === full && result.batches_file === (full ? 'batches.jsonl' : null) &&
    nonnegative(result.batches_bytes) && digest(result.batches_sha256), 'ledger');
  let count = 0;
  let size = 0;
  for (const p of result.positions) {
    check(positive(p.batch_count) && positive(p.batches_bytes) && digest(p.batches_sha256) &&
      p.first_batch === count + 1 && p.last_batch === count + p.batch_count, 'ledger.position');
    count += p.batch_count;
    size += p.batches_bytes;
    const detail = extras.get(`validation/${p.position}`);
    Object.assign(detail, fields(p, ['first_batch', 'last_batch', 'batch_count', 'batches_bytes']),
      { batches_sha256: p.batches_sha256 });
  }
  // Startup exchanges are outside the workload ledger. A cancelled position
  // retains its planned rows even when some were not submitted.
  check(count === report.batch_count && size === result.batches_bytes, 'ledger.total');
  Object.assign(report, { ledger: result.ledger, frame_replayable: full,
    batches_bytes: size, batches_sha256: result.batches_sha256 });
}

// Keep the REST response and DOM bounded for long prefixes. Pages contain
// only scalar timing summaries. Layer producers still require validation/N.
function paginate(report, extras) {
  const { id, repetition, positions } = report;
  const page_size = 16;
  const count = positions.length;
  if (count <= page_size) return;
  const elapsed = row => row.end_ns - row.start_ns;
  const peak = positions.reduce((a, b) => elapsed(a) >= elapsed(b) ? a : b);
  const initial = Math.floor((report.validation.first_mismatch?.position ?? 0) / page_size);
  const page_mean_ns = [];
  for (let start = 0; start < count; start += page_size) {
    const page = page_mean_ns.length;
    const rows = positions.slice(start, start + page_size);
    const total = rows.reduce((sum, row) => sum + elapsed(row), 0);
    page_mean_ns.push(Math.round(total / rows.length));
    extras.set(`positions/${page}`, { id, repetition, page, positions: rows });
    if (page === initial) report.positions = rows;
  }
  report.position_index = { count, page_size, initial, page_mean_ns,
    peak_position: peak.position, peak_ns: elapsed(peak) };
}

export function readModel(dir, manifest, extras, summary, digests, limit = 4 * 1024 * 1024) {
  const r = readJSON(dir, 'summary.json', Math.min(limit, 512 * 1024), digests);
  const v = readJSON(dir, 'validation-summary.json', limit, digests);
  const report = summary(manifest, r);
  const m = manifest.model;
  const internal = tiny.has(report.workload);
  check(object(m) && (!internal || m.id === report.workload) && ['f32', 'w8a8', 'w4a8'].includes(r.precision) &&
    m.precision === r.precision && manifest.experiment.precision === r.precision &&
    positive(m.context) && positive(m.vocab_size) && positive(m.layers) && m.layers <= 64 &&
    positive(m.heads) && positive(m.kv_heads) && m.kv_heads <= m.heads && positive(r.repetition),
  'model');
  const model = fields(m, ['context', 'layers', 'hidden_size', 'heads', 'kv_heads', 'head_dim',
    'vocab_size', 'image_bytes'], positive);
  Object.assign(report, { model }, inference(r, report, model));
  if (!internal) {
    decoder(manifest, r, report);
    check(v.executed_numeric === report.executed_numeric, 'decoder.validation');
  }
  Object.assign(report, validation(v, r, report, model, extras));
  if (!internal) {
    verifyReference(dir, manifest, digests, report, extras, limit);
    batchAccounting(manifest.experiment, r, report, extras);
  }
  paginate(report, extras);
  // A new service may host a different run under the same experiment ID.
  // Reject attempts to combine pages from two distinct sets of compact files.
  report.read_id = createHash('sha256').update(JSON.stringify([...digests])).digest('hex');
  for (const page of extras.values()) page.read_id = report.read_id;
  // Tiny can provide a bounded trace. Never open a model plan, result or raw
  // validation file. No fallback to endpoint batches from unknown summaries.
  if (internal && manifest.experiment.trace && manifest.experiment.repetitions === 1) {
    const [trace] = timelines(dir, manifest, [{}], [report]);
    if (trace) extras.set('timeline', trace);
  }
  return { manifest, report };
}
