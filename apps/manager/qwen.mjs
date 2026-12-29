import { greedyReference } from './qwen-greedy.mjs';
import { isDeepStrictEqual as equal } from 'node:util';
import { check, fields, hasEntry, inChild, nonnegative, object, readJSON } from './report-files.mjs';

const keys = ['w8a8-tile', 'w8a8-group', 'w4a8-tile', 'w4a8-group'];
const model = 'Qwen/Qwen3.5-0.8B';
const vocab = 248320;
const validId = n => nonnegative(n) && n < vocab;
const ids = a => Array.isArray(a) && a.length <= 512 && a.every(validId);
const sha = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s);
const positive = n => nonnegative(n) && n > 0;
const metric = n => Number.isFinite(n) && n >= 0;
const counts = (o, list) => list.every(k => nonnegative(o?.[k]));
const total = (rows, key) => rows.reduce((n, row) => n + row[key], 0);
const extKeys = ['causal_conv4_silu', 'delta_coefficients', 'delta_tile', 'delta_unit', 'sigmoid_gate', 'unit_offset'];
const counters = ['attempts', 'commits', 'aborted', 'aborted_tensor_bytes', 'embedding_read_bytes',
  'projection_groups', 'max_projection_group_rows', 'external_tensor_bytes', 'weight_read_bytes',
  'recurrent_and_history_capacity_bytes', 'kv_capacity_bytes', 'state_tile_bytes', 'convolution_tile_channels',
  'ddr_read_bytes', 'ddr_write_bytes', 'weight_bytes', 'ddr_allocated_bytes', 'axi_reserved_bytes',
  'dtcm_reserved_bytes', 'positions', 'projection_macs', 'projection_tiles', 'tile_cols', 'context'];
const deviceCounters = ['requests', 'replies', 'request_bytes', 'response_bytes', 'load_bytes', 'store_bytes',
  'dma_locks_checked', 'flush_visibility_checked', 'extension_read_bytes', 'extension_write_bytes'];
const limits = ['ddr_bytes','axi_bytes','dtcm_bytes','window_bytes'];

// Verify compact byte intervals and traffic. Never forward raw tensor names.
function checkedLayout(dir, r, hashes) {
  const layout = readJSON(dir, 'layout.json', 256 * 1024, hashes);
  check(layout.schema_version === '0.1' && layout.alignment === 32 &&
    hashes.get('layout.json') === r.layout_sha256, 'qwen.layout_digest');
  for (const [name, base, used] of [
    ['ddr', 0, r.ddr_allocated_bytes], ['axi', 0x1000000, r.axi_reserved_bytes],
    ['dtcm', 0x2000000, r.dtcm_reserved_bytes],
  ]) {
    const rows = layout[name];
    check(Array.isArray(rows) && rows.length > 0 && rows.length <= 1024 &&
      used <= r.device[name + '_bytes'], 'qwen.layout');
    const seen = new Set();
    let end = base;
    for (const row of rows) {
      check(object(row) && typeof row.name === 'string' && row.name.length <= 192 && !seen.has(row.name) &&
        nonnegative(row.address) && row.address % 32 === 0 && row.address >= end &&
        positive(row.bytes) && row.address + row.bytes <= base + used &&
        typeof row.writable === 'boolean', 'qwen.interval');
      end = row.address + row.bytes;
      seen.add(row.name);
      if (name === 'ddr') check(counts(row, ['read_bytes', 'write_bytes']) &&
        (row.writable || row.write_bytes === 0), 'qwen.readonly');
    }
    check(end === base + used, 'qwen.extent');
  }
  check(total(layout.ddr, 'read_bytes') === r.ddr_read_bytes &&
    total(layout.ddr, 'write_bytes') === r.ddr_write_bytes, 'qwen.ddr');
  return layout;
}

function device(m, r) {
  const d = r.device;
  check(object(d) && d.wire_version === '0.1' && d.v01_loadable === false &&
    d.node_count === m.node_count && m.node_count === 1 && d.window_count === m.window_count &&
    m.window_count === 2 && limits.every(key => positive(d[key]) && m.limits?.[key] === d[key]) &&
    typeof m.wire_log === 'boolean' && d.frame_replayable === false &&
    d.operations_file === (m.wire_log ? 'operations.jsonl' : null) &&
    (m.wire_log ? sha(d.operations_sha256) : d.operations_sha256 == null) &&
    counts(d, deviceCounters) && d.load_bytes === r.ddr_read_bytes && d.store_bytes === r.ddr_write_bytes &&
    d.requests === d.replies && d.request_bytes === d.response_bytes && d.request_bytes === 52 * d.requests,
  'qwen.device');
  const seen = new Set();
  check(Array.isArray(d.instructions) && d.instructions.length <= 256, 'qwen.instructions');
  const instructions = d.instructions.map(row => {
    const key = row?.op + '-' + row?.fmt;
    check(counts(row, ['op','fmt','count']) && row.op <= 255 && row.fmt <= 255 && !seen.has(key),
      'qwen.instruction');
    seen.add(key);
    return fields(row, ['op','fmt','count']);
  });
  const ops = new Map(instructions.map(i => [i.op + '-' + i.fmt, i.count]));
  check(total(instructions, 'count') === d.requests &&
    ops.get('16-0') + ops.get('17-0') === d.dma_locks_checked &&
    ops.get('130-0') === d.flush_visibility_checked && ops.get('33-2') === r.projection_tiles &&
    ops.get('43-3') === r.projection_tiles && ops.has('46-4') === (r.precision === 'w4a8'), 'qwen.frames');
  // Local extensions do not issue wire frames. The unit-offset kernel has
  // 1,024 and 4,096 byte forms; a retry can interrupt a partial position.
  const ext = d.extensions;
  check(object(ext) && counts(ext, extKeys) && Object.keys(ext).length === extKeys.length, 'qwen.extensions');
  const shared = 1024 * (ext.delta_unit + ext.unit_offset) + 516 * r.tile_cols * ext.delta_tile;
  const read = shared + 8192 * ext.causal_conv4_silu + 256 * ext.delta_coefficients +
    1032 * ext.delta_tile + 2048 * ext.sigmoid_gate;
  const write = shared + 4096 * ext.causal_conv4_silu + 128 * ext.delta_coefficients + 1024 * ext.sigmoid_gate;
  const wide = (d.extension_read_bytes - read) / 3072;
  check(nonnegative(wide) && wide <= ext.unit_offset && d.extension_write_bytes === write + 3072 * wide,
    'qwen.extension_bytes');
  return {
    wire_version: '0.1', node_count: 1, window_count: 2, frame_replayable: false,
    operations_sha256: d.operations_sha256 ?? null,
    ...fields(d, [...limits, ...deviceCounters]), instructions, extensions: fields(ext, extKeys),
  };
}

function greedy(m, r) {
  check(m.numeric_checked === false && r.numeric_checked === false &&
    m.numeric_valid === null && r.numeric_valid === null &&
    m.sampling === 'argmax-lowest-index' && r.sampling === m.sampling &&
    ids(m.prompt_ids) && m.prompt_ids.length > 0 && equal(m.prompt_ids, r.prompt_ids) &&
    ids(r.generated_ids) && m.max_new_tokens === r.max_new_tokens && nonnegative(m.max_new_tokens) &&
    m.prompt_ids.length + Math.max(0, m.max_new_tokens - 1) <= m.limits.context &&
    (r.eos_id === null || validId(r.eos_id)) && r.eos_id === m.eos_id &&
    r.generated_ids.length <= r.max_new_tokens &&
    (r.generated_ids.at(-1) === r.eos_id || r.generated_ids.length === r.max_new_tokens) &&
    !r.generated_ids.slice(0, -1).includes(r.eos_id) &&
    r.stop_reason === (!r.max_new_tokens ? 'prefill_only' :
      r.generated_ids.at(-1) === r.eos_id ? 'eos' : 'max_new_tokens') &&
    equal([...r.prompt_ids, ...r.generated_ids.slice(0, -1)], r.input_ids) &&
    (!r.max_new_tokens || equal(r.top1.slice(r.prompt_ids.length - 1), r.generated_ids)), 'qwen.greedy');
  check(r.host_logits_read_bytes === r.positions * vocab * 4 && m.save_logits === true &&
    r.logits_file === 'logits.bin' && sha(r.logits_sha256), 'qwen.logits');
  return {
    max_new_tokens: r.max_new_tokens, eos_id: r.eos_id, prompt_ids: r.prompt_ids, generated_ids: r.generated_ids, stop_reason: r.stop_reason,
    host_logits_read_bytes: r.host_logits_read_bytes, logits_sha256: r.logits_sha256,
    numeric_checked: false, numeric_valid: null,
  };
}

function prefix(m, r) {
  check(equal(m.input_ids, r.input_ids) && m.positions === r.positions &&
    r.numeric_checked === true && r.numeric_valid === true && r.mismatches === 0 && r.first_mismatch === null &&
    metric(r.atol) && metric(r.rtol) && metric(r.max_abs_error) && equal(r.top1, r.expected_top1) &&
    Array.isArray(r.layers) && r.layers.length === m.images.length, 'qwen.prefix');
  const layers = r.layers.map((layer, i) => {
    const type = i === 24 ? 'lm_head' : i % 4 === 3 ? 'full_attention' : 'linear_attention';
    check(object(layer) && layer.layer_index === i && layer.layer_type === type &&
      layer.status === 'OK' && layer.numeric_valid === true && layer.mismatches === 0 &&
      layer.first_mismatch === null && positive(layer.elements) && metric(layer.max_abs_error) &&
      layer.image_sha256 === m.images[i].sha256 && sha(layer.actual_sha256) &&
      counts(layer, ['projection_macs','projection_tiles']), 'qwen.layer');
    return { layer: i, type, elements: layer.elements, max_abs_error: layer.max_abs_error,
      projection_macs: layer.projection_macs, projection_tiles: layer.projection_tiles };
  });
  check(total(layers, 'elements') === r.elements && total(layers, 'projection_macs') === r.projection_macs &&
    total(layers, 'projection_tiles') === r.projection_tiles &&
    Math.max(...layers.map(x => x.max_abs_error)) === r.max_abs_error, 'qwen.layers');
  return { numeric_checked: true, numeric_valid: true, layers, elements: r.elements,
    max_abs_error: r.max_abs_error, atol: r.atol, rtol: r.rtol };
}

function readOne(dir, m, hashes, single = false) {
  const r = readJSON(dir, 'result.json', 128 * 1024, hashes);
  const prefixRun = r.experiment === 'qwen-text-prefix-' + r.precision;
  const key = r.precision + '-' + r.projection;
  check(keys.includes(key) && ['w8a8','w4a8'].includes(r.precision) && ['tile','group'].includes(r.projection) &&
    (prefixRun || r.experiment === 'qwen-text-greedy-' + r.precision) &&
    typeof r.revision === 'string' && /^[0-9a-f]{40}$/.test(r.revision) &&
    [m, r].every(o => o.schema_version === '0.1' && o.model_id === model && o.revision === r.revision &&
      o.execution === 'bounded' && o.experiment === r.experiment && o.isa_version === null &&
      o.sim_time_ns === null && o.measured_hardware === false && o.v01_loadable === false &&
      o.precision === r.precision && o.projection === r.projection && o.dtype === 'f32' &&
      o.byte_order === 'little' && o.tile_cols === r.tile_cols && o.interrupt === r.interrupt) &&
    r.status === 'OK' && r.layout_file === 'layout.json' &&
    r.traffic_scope === 'all_device_prefetch_flush_including_retries' &&
    r.peak_scope === 'kernel_operands_and_separate_reserved_pools', 'qwen.boundary');
  check(counts(r, counters) && positive(r.positions) && r.positions <= r.context &&
    r.context === m.limits?.context && r.context <= 512 && ids(r.input_ids) && ids(r.top1) &&
    r.input_ids.length === r.positions && r.top1.length === r.positions &&
    r.attempts === r.commits + r.aborted && r.commits === r.positions &&
    r.ddr_read_bytes + r.ddr_write_bytes === r.external_tensor_bytes &&
    r.aborted_tensor_bytes <= r.external_tensor_bytes && r.weight_read_bytes <= r.ddr_read_bytes &&
    r.weight_bytes <= r.ddr_allocated_bytes && positive(r.tile_cols) && r.tile_cols <= 128 &&
    positive(r.projection_groups) && r.projection_groups <= r.projection_tiles &&
    (r.projection !== 'tile' || r.projection_tiles === r.projection_groups), 'qwen.transactions');
  check(r.aborted === 0 ? r.interrupt === null && r.rollback_verified === null && r.aborted_tensor_bytes === 0 :
    r.aborted === 1 && r.rollback_verified === true && typeof r.interrupt === 'string' &&
    /^\d{1,3}:(?:\d{1,2}|head):(?:commit|tile-\d{1,9})$/.test(r.interrupt), 'qwen.rollback');
  check(Array.isArray(m.images) && m.images.length === 25 && m.images.every((image,i) =>
    object(image) && image.file === (i === 24 ? 'head.bin' : 'layer.bin') &&
    positive(image.bytes) && sha(image.sha256)), 'qwen.images');
  const stats = device(m, r);
  const layout = checkedLayout(dir, r, hashes);
  const run = {
    key, precision: r.precision, projection: r.projection, revision: r.revision, experiment: r.experiment,
    type: prefixRun ? 'prefix' : 'greedy', input_ids: r.input_ids, top1: r.top1,
    device: stats, ...fields(r, counters), interrupt: r.interrupt, rollback_verified: r.rollback_verified,
    ...(prefixRun ? prefix(m, r) : greedy(m, r)), layout_sha256: r.layout_sha256,
    manifest_sha256: hashes.get('manifest.json'), result_sha256: hashes.get('result.json'),
  };
  if (single && !prefixRun && hasEntry(dir, 'reference.json')) {
    run.greedy_reference = greedyReference(dir, m, run, layout);
  }
  return run;
}

function reference(dir, run) {
  // Only the suite root opts in to these four literal sibling logs. This
  // binds two archived claims; it does not re-read the logits or run Python.
  const name = run.key + '.ref.log';
  if (!hasEntry(dir, name)) return;
  const hashes = new Map();
  const r = readJSON(dir, name, 32 * 1024, hashes);
  const valid = r.status === 'OK';
  check(r.schema_version === '0.1' && r.reference === 'ordered-binary32-cpu' &&
    r.measured_hardware === false && r.v01_loadable === false && sha(r.f32_inventory_sha256) &&
    r.logits_sha256 === run.logits_sha256 && r.precision === run.precision &&
    r.positions === run.positions && r.elements === run.positions * vocab &&
    ids(r.top1) && r.top1.length === r.positions && equal(r.generated_ids, run.generated_ids) &&
    (valid || r.status === 'MISMATCH') && nonnegative(r.mismatches) && r.mismatches <= r.elements &&
    metric(r.max_abs_error) && (r.mismatches === 0 ? r.first_mismatch === null : object(r.first_mismatch)) &&
    valid === (r.mismatches === 0 && equal(r.top1, run.top1)), 'qwen.reference');
  run.reference = {
    valid, elements: r.elements, mismatches: r.mismatches, max_abs_error: r.max_abs_error,
    inventory_sha256: r.f32_inventory_sha256, report_sha256: hashes.get(name),
    top1_matches: equal(r.top1, run.top1),
  };
}

function chart(entries) {
  return {
    kind: 'qwen', available: true, model_id: model, revision: entries[0].revision, entries,
    source: 'siant-qwen', measured_hardware: false, sim_time_ns: null, isa_version: null, v01_loadable: false,
  };
}

export const qwenModel = manifest => manifest.model_id === model;
export const qwenSingle = (dir, manifest, hashes) => chart([readOne(dir, manifest, hashes, true)]);

export function qwenSuite(dir) {
  const images = new Map();
  const entries = keys.map(key => inChild(dir, key, child => {
    const hashes = new Map();
    const manifest = readJSON(child, 'manifest.json', 64 * 1024, hashes);
    const run = readOne(child, manifest, hashes);
    check(key === run.key && run.type === 'greedy', 'qwen.key');
    const records = manifest.images.map(image => [image.bytes, image.sha256]);
    check(!images.has(run.precision) || equal(images.get(run.precision), records), 'qwen.precision');
    images.set(run.precision, records);
    reference(dir, run);
    return run;
  }));
  const first = entries[0];
  const refs = entries.flatMap(run => run.reference ? [run.reference.inventory_sha256] : []);
  check(entries.every(row => row.revision === first.revision && equal(row.prompt_ids, first.prompt_ids) &&
    row.max_new_tokens === first.max_new_tokens && row.eos_id === first.eos_id &&
    row.tile_cols === first.tile_cols && row.interrupt === null && row.context === first.context &&
    limits.every(k => row.device[k] === first.device[k])) && new Set(refs).size <= 1, 'qwen.suite');
  return chart(entries);
}
