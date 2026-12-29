import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import { fixture } from './report-fixture.mjs';

const hash = data => createHash('sha256').update(data).digest('hex');
const write = (file, obj) => {
  const raw = JSON.stringify(obj);
  writeFileSync(file, raw);
  return hash(raw);
};

function sample(directory, precision, projection, prefix) {
  const limits = { context: 8, ddr_bytes: 1073741824, axi_bytes: 262144, dtcm_bytes: 98304, window_bytes: 65536 };
  const common = {
    schema_version: '0.1', model_id: 'Qwen/Qwen3.5-0.8B', revision: 'a'.repeat(40), precision, projection,
    experiment: 'qwen-text-' + (prefix ? 'prefix-' : 'greedy-') + precision,
    dtype: 'f32', byte_order: 'little', execution: 'bounded', tile_cols: 32, interrupt: prefix ? '7:22:tile-256' : null,
    isa_version: null, sim_time_ns: null, measured_hardware: false, v01_loadable: false,
    ...(prefix ? { input_ids: [10,11], positions: 2 } : { sampling: 'argmax-lowest-index', prompt_ids: [10],
      max_new_tokens: 2, eos_id: 255, numeric_checked: false, numeric_valid: null }),
  };
  const images = Array.from({ length: 25 }, (_,i) => ({
    file: i === 24 ? 'head.bin' : 'layer.bin', bytes: 512, sha256: hash(precision + '-' + i),
  }));
  const manifest = { ...common, limits, node_count: 1, window_count: 2, images, save_logits: true, wire_log: false };
  const span = (name, address, bytes, extras = {}) => ({ name, address, bytes, writable: true, ...extras });
  const layout = {
    schema_version: '0.1', alignment: 32,
    ddr: [span('private-weight', 0, 1024, { writable: false, read_bytes: 2048, write_bytes: 0 }),
      span('private-state', 1024, 1024, { read_bytes: 512, write_bytes: 512 })],
    axi: [span('data', 0x1000000, 131072)],
    dtcm: [span('small', 0x2000000, 4), span('large', 0x2000020, 4096)],
  };
  const tiles = prefix ? 25 : 500;
  const instructions = [[16,0,10], [17,0,5], [130,0,5], [33,2,tiles], [43,3,tiles],
    [128,0,projection === 'tile' ? 50 : 20], ...(precision === 'w4a8' ? [[46,4,10]] : [])]
    .map(([op,fmt,count]) => ({ op,fmt,count }));
  const requests = instructions.reduce((s, i) => s + i.count, 0);
  const device = {
    node_count: 1, window_count: 2, ...limits, wire_version: '0.1', frame_replayable: false,
    operations_file: null, v01_loadable: false, instructions, requests, replies: requests,
    request_bytes: 52 * requests, response_bytes: 52 * requests, load_bytes: 2560, store_bytes: 512,
    dma_locks_checked: 15, flush_visibility_checked: 5,
    extension_read_bytes: 5120, extension_write_bytes: 5120,
    extensions: { unit_offset: 2, causal_conv4_silu: 0, delta_coefficients: 0, delta_unit: 0,
      delta_tile: 0, sigmoid_gate: 0 },
  };
  const result = {
    ...structuredClone(common), status: 'OK', device, layout_file: 'layout.json', positions: 2,
    attempts: prefix ? 3 : 2, commits: 2, aborted: prefix ? 1 : 0, rollback_verified: prefix ? true : null,
    aborted_tensor_bytes: prefix ? 512 : 0, embedding_read_bytes: 4, projection_groups: projection === 'tile' ? tiles : 1,
    max_projection_group_rows: 6144, external_tensor_bytes: 3072, weight_read_bytes: 2048, weight_bytes: 1024,
    recurrent_and_history_capacity_bytes: 64, kv_capacity_bytes: 64, state_tile_bytes: 16,
    convolution_tile_channels: 256, ddr_read_bytes: 2560, ddr_write_bytes: 512, ddr_allocated_bytes: 2048,
    axi_reserved_bytes: 131072, dtcm_reserved_bytes: 4128, context: 8, input_ids: [10,11], top1: [11,12],
    projection_macs: 2500, projection_tiles: tiles, traffic_scope: 'all_device_prefetch_flush_including_retries',
    peak_scope: 'kernel_operands_and_separate_reserved_pools',
    ...(prefix ? {
      numeric_checked: true, numeric_valid: true, elements: 2500, first_mismatch: null, mismatches: 0,
      max_abs_error: 0, atol: 0.0001, rtol: 0.001, expected_top1: [11,12],
      layers: images.map((image, i) => ({
        layer_index: i, layer_type: i === 24 ? 'lm_head' : (i % 4 === 3 ? 'full_attention' : 'linear_attention'),
        elements: 100, projection_macs: 100, projection_tiles: 1, max_abs_error: 0,
        numeric_valid: true, status: 'OK', mismatches: 0, first_mismatch: null,
        image_sha256: image.sha256, actual_sha256: hash('actual-' + i),
      })),
    } : {
      host_logits_read_bytes: 1986560, generated_ids: [11,12], stop_reason: 'max_new_tokens',
      logits_file: 'logits.bin', logits_sha256: hash(precision + '-logits'),
    }),
  };
  const reference = {
    schema_version: '0.1', status: 'OK', precision, reference: 'ordered-binary32-cpu',
    measured_hardware: false, v01_loadable: false, logits_sha256: result.logits_sha256, max_abs_error: 0,
    generated_ids: [11,12], top1: [11,12], f32_inventory_sha256: hash('inventory'),
    elements: 496640, positions: 2, first_mismatch: null, mismatches: 0,
  };
  function save() {
    write(directory + '/manifest.json', manifest);
    result.layout_sha256 = write(directory + '/layout.json', layout);
    write(directory + '/result.json', result);
    if (!prefix) write(directory + '.ref.log', reference);
    return directory;
  }
  return { directory: save(), manifest, result, reference, layout, save };
}

export function qwenFixture(t, prefix = false) {
  const root = fixture(t).directory;
  if (prefix) return sample(root, 'w8a8', 'group', true);
  const rows = {};
  for (const precision of ['w8a8','w4a8']) for (const projection of ['tile','group']) {
    const key = precision + '-' + projection;
    mkdirSync(root + '/' + key);
    rows[key] = sample(root + '/' + key, precision, projection, false);
  }
  return { directory: root, rows, selected: rows['w8a8-tile'] };
}

export function longQwen(t, positions = 512, prefill = false) {
  const row = qwenFixture(t).rows['w8a8-group'];
  const prompt_ids = Array.from({ length: prefill ? positions : 5 }, (_, i) => 10 + i);
  const generated_ids = Array.from({ length: prefill ? 0 : positions - 4 }, (_, i) => 248319 - i);
  const options = { prompt_ids, max_new_tokens: generated_ids.length, eos_id: null };
  Object.assign(row.manifest, options);
  row.manifest.limits.context = row.result.device.context = 512;
  Object.assign(row.result, options, {
    context: 512, positions, commits: positions, attempts: positions, generated_ids,
    input_ids: [...prompt_ids, ...generated_ids.slice(0, -1)],
    top1: prefill ? prompt_ids : [11, 12, 13, 14, ...generated_ids],
    host_logits_read_bytes: positions * 248320 * 4, stop_reason: prefill ? 'prefill_only' : 'max_new_tokens',
  });
  row.save();
  return row;
}
