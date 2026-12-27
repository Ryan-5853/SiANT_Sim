import { createHash } from 'node:crypto';
import { isDeepStrictEqual as same } from 'node:util';
import { hasEntry, inChild, inDirectory, readBytes } from './report-files.mjs';
import { loadBootReview } from './boot-review.mjs';
import { loadHalReview } from './hal-review.mjs';
import { loadStreamTiming } from './stream-timing.mjs';
import { attachBoardSensitivity } from './board-sensitivity.mjs';
import { loadNativeLong } from './native-f32.mjs';

// Reviewed 0aaad35 release, also distributed as evidence/runs. These three
// manifests pin every report used here. A different release needs a new review.
const source = {
  short: 'ef02a03db0277724f8e5ab55e2572285cc0ab228ba13815036a51ebccfa7b3a0',
  long: 'cd1e65be5197acda6064539d8b8b9e6f22de3ac10e727573b08f64a1960f5d7f',
  attention: '5893210bed0bc94fb3e25a680c1afca3bf99fcc5a2ba4f1d382345d2a86eaba4',
};
const offline = { hardware_verified: false, deployable: false, timed: false };
const scopeFlags = { archive: '0aaad35', ...offline };
const schedules = ['pipeline', 'paired'];
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const sum = list => list.reduce((a, b) => a + b, 0);

function verify(condition, field) {
  if (!condition) throw new Error('生成归档核对失败（' + field + '）');
}

// Parse only after matching the original bytes against a trusted digest.
// Values from URLs never become filenames or file descriptors.
function verified(bytes, hash, name) {
  verify(sha(bytes) === hash, name + ' SHA-256');
  return JSON.parse(bytes.toString('utf8'));
}
function report(dir, name, hash, kib = 64) {
  return verified(readBytes(dir, name, kib * 1024), hash, name);
}
function folder(root, revision, subdir, read) {
  return inChild(root, revision, rev => inChild(rev, subdir, read));
}
function scope(data, schema) {
  verify(data.schema === schema && Object.entries(offline).every(([k, v]) => data[k] === v), schema);
}

function counters(host, row, hash, batches) {
  const endpoints = host.workload_by_endpoint;
  const nodes = host.mcu_bytes.by_node.map((received, node) => ({
    node, received, compute_batches: endpoints[node], control_batches: endpoints[128 + node],
  }));
  const { mcu_frames, workload_batches, dma_segments, dma_commits, load_bytes, store_bytes,
    checkpoints, checkpoint_bytes, replay_sha256, replies_sha256 } = row;
  verify(host.ok && host.nodes === 4 && nodes.length === 4 &&
    sum(batches) === workload_batches && sum(Object.values(endpoints)) === workload_batches &&
    sum(nodes.map(n => n.compute_batches)) + 8 === mcu_frames && host.mcu_bytes.replies === mcu_frames &&
    sum(host.mcu_bytes.by_node) === host.mcu_bytes.received && host.replay_sha256 === replay_sha256 &&
    host.replies_sha256 === replies_sha256, '工作量与应答');
  return { schedule: host.schedule, report_sha256: hash, batches, workload_batches, mcu_frames,
    dma_segments, dma_commits, load_bytes, store_bytes, checkpoints, checkpoint_bytes,
    received: host.mcu_bytes.received, nodes, replay_sha256, replies_sha256 };
}

function shortRun(c, row, index, native, hal) {
  const base = c.name + '-' + row.schedule;
  const digest = index.inputs[base + '.json'];
  const original = report(native, base + '.json', digest);
  scope(original, 'siant-firmware-feedback-v1');
  const { host } = original;
  verify(host.checkpoints_sha256 === c.checkpoints_sha256 && host.schedule === row.schedule &&
    same(host.steps, c.steps.map((step, i) => ({ ...step, batches: row.batches[i] }))), '短程位置');
  const result = counters(host, row, digest, row.batches);
  function route(id, arm, expected, hash) {
    const { image, extra } = arm;
    verify(image.elf_sha256 === expected.elf_sha256 && image.firmware === 'test_only' &&
      extra.cpu === 'cortex-m7' && extra.cpu_model === 10 && extra.mmio === 'synthetic' &&
      extra.arm_frames === row.mcu_frames && extra.transport_sha256 === row.transport_sha256, id);
    return { id, elf_sha256: image.elf_sha256, report_sha256: hash, frames: extra.arm_frames };
  }
  const paths = ['direct', 'rx0', 'rx2'].map((id, i) => route(id, original.arm[i], index.images[id], digest));
  for (const rx of [0, 2]) {
    const name = base + '-rx' + rx + '.json', hash = index.hal_inputs[name];
    const actual = report(hal, name, hash);
    scope(actual, 'siant-hal19-feedback-v1');
    verify(same(actual.host, host) && actual.hal.extra.uart_rx_stream === rx, name);
    paths.push(route('hal-rx' + rx, actual.hal, index.hal_images[rx], hash));
  }
  result.nodes = row.hal_nodes.map(n => ({ ...result.nodes[n.node], ...n }));
  return { ...result, paths, transport_sha256: row.transport_sha256 };
}

function collectShort(root, cases) {
  return folder(root, 'ca7983f', 'hal-feedback', hal => folder(root, 'b5ea543', 'feedback', native => {
    const data = report(hal, 'routes.json', source.short, 128);
    scope(data, 'siant-feedback-routes-v1');
    for (const c of data.cases) {
      const { name: key, model_id, precision, image_sha256, positions, steps, generated_ids,
        stop_reason, vocab, checkpoints_sha256 } = c;
      const short = { positions, steps, generated_ids, stop_reason, vocab, checkpoints_sha256,
        schedules: c.schedules.map(row => shortRun(c, row, data, native, hal)) };
      cases.set(key, { ...scopeFlags, key, model_id, precision, image_sha256, short, long: null, attention: null });
    }
    return data;
  }));
}

function longRun(dir, index, item, full, schedule) {
  const name = item.key + '-' + schedule + '.json', hash = index.inputs[name];
  const data = report(dir, name, hash, 192);
  scope(data, 'siant-firmware-feedback-512-v1');
  const { host } = data;
  verify(data.transport === 'host' && data.norm_policy === 'stream' &&
    host.schedule === schedule && host.positions === 512 && host.image_sha256 === item.image_sha256 &&
    host.checkpoints_sha256 === full.checkpoints_sha256 && same(host.generated_ids, full.generated_ids) &&
    same(host.input_ids, full.input_ids), name);
  const batches = host.steps.map(({ batches, checkpoints, ...step }, i) => {
    verify(checkpoints === 333 && same(step, full.steps[i]) && step.input_id === full.input_ids[i] &&
      (i < 4 || step.top1 === full.generated_ids[i - 4]) &&
      (i < 5 || step.input_id === full.steps[i - 1].top1), name + ' 位置 ' + i);
    return batches;
  });
  const prefix = item.short.schedules.find(r => r.schedule === schedule);
  verify(same(host.steps.slice(0, 7), item.short.steps.map((s, i) => ({ ...s, batches: prefix.batches[i] }))),
    name + ' 七位置前缀');
  return counters(host, index.cases[name], hash, batches);
}

function collectLong(root, cases) {
  return folder(root, 'dc076eb', 'long', dir => {
    const index = report(dir, 'summary.json', source.long);
    scope(index, 'siant-c512-review-v1');
    const reference = report(dir, 'full512.json', index.reference_sha256, 1408);
    verify(index.complete && reference.schema === 'siant-greedy-full512-v1' &&
      reference.hardware_verified === false && reference.timed === false, 'Full 参考');
    for (const [key, { full, timing }] of Object.entries(reference.cases)) {
      const item = cases.get(key);
      verify(item?.image_sha256 === full.image_sha256 && full.executed_numeric && full.positions === 512 &&
        full.reference_differing_binary32 === 0 && full.verified_prefix.checkpoints_sha256 === item.short.checkpoints_sha256 &&
        full.generated_ids.length === 508 && !full.generated_ids.includes(0) && full.fed_back_tokens === 507 &&
        full.last_selection_fed_back === false && timing.executed_numeric === false &&
        timing.checkpoints_sha256 === null && same(timing.replayed_ids, full.generated_ids), key);
      const { positions, steps, generated_ids, checkpoints_sha256, negative_zero_count } = full;
      const runs = schedules.map(s => longRun(dir, index, item, full, s));
      const resident = index.cases[key + '-pipeline.json'].resident_crosscheck;
      verify(runs[0].workload_batches - resident.batch_count === 62342 &&
        runs[0].load_bytes - resident.data_read_bytes === resident.norm_reused_bytes, key + ' 归一化');
      item.long = { positions, steps, generated_ids, checkpoints_sha256, negative_zero_count,
        stop_reason: 'max_new_tokens', vocab: item.short.vocab, schedules: runs,
        resident: { batches: resident.batch_count, reused_bytes: resident.norm_reused_bytes } };
    }
    return { reference_sha256: index.reference_sha256, totals: index.totals,
      canonicalF32: reference.cases['canonical-f32'].full };
  });
}

// The release ZIP stores one shared payload per image and four templates.
// Reconstruct exact bytes (including the original formatting) before parsing.
function attentionReport(dir, id, row, shared) {
  const base = 'hal-' + id, file = base + '.json', template = base + '.template.json';
  verify(hasEntry(dir, file) === !shared && hasEntry(dir, template) === !!shared, file);
  let bytes;
  if (shared) {
    const mark = Buffer.from('@shared-heads@');
    const data = readBytes(dir, template, 64 * 1024);
    const offset = data.indexOf(mark);
    verify(offset >= 0 && offset === data.lastIndexOf(mark), template);
    bytes = Buffer.concat([data.subarray(0, offset), shared, data.subarray(offset + mark.length)]);
  } else {
    bytes = readBytes(dir, file, row.bytes);
  }
  verify(bytes.length === row.bytes, file);
  return verified(bytes, row.report_sha256, file);
}

function checkHeads(plan, oracle) {
  const heads = Buffer.from(plan.heads_f32le_hex, 'hex');
  verify(heads.length === 622080 && sha(heads) === oracle.heads_sha256 &&
    plan.comparison.equal && plan.comparison.mismatch_bytes === 0, '注意力输出');
  for (const [i, row] of oracle.positions.entries()) {
    const slice = heads.subarray(i * 69120, (i + 1) * 69120);
    verify(sha(slice) === row.sha256 && same(row.layers, plan.layer_sha256[i]) &&
      row.layers.every((digest, layer) => sha(slice.subarray(2304 * layer, 2304 * (layer + 1))) === digest),
      '注意力层输出 ' + row.position);
  }
}

function attentionRun(dir, index, oracle, schedule, shared, images) {
  let samples;
  const paths = [0, 2].map(rx => {
    const id = schedule + '-rx' + rx, row = index.routes[id];
    const data = attentionReport(dir, id, row, shared), { plan } = data;
    scope(data, 'siant-m7-hal19-attention-v1');
    verify(data.ok && data.name === oracle.name && data.operation === 'attention_subplan_only' &&
      data.full_decoder === false && data.rx === rx && data.schedule === schedule &&
      row.elf_sha256 === images[rx].elf_sha256 && data.mmio === 'synthetic' &&
      plan.observations.cpu_model === 10 && data.metadata_sha256 === oracle.metadata_sha256 &&
      data.guard.comparison.equal && same(data.guard.visibility, data.guard.expected_visibility), id);
    checkHeads(plan, oracle);
    const counts = plan.geometry.map(({ position, blocks }, i) => {
      const { cumulative } = plan.snapshots[i], previous = plan.snapshots[i - 1]?.cumulative;
      const delta = field => cumulative[field] - (previous?.[field] ?? 0);
      verify(position === oracle.positions[i].position && sum(blocks) === position + 1, id);
      return { position, blocks, work_frames: delta('arm_workload_batches'),
        dma_segments: delta('arm_segments'), read_bytes: delta('arm_read_bytes') };
    });
    if (samples) verify(same(samples, counts), id + ' RX 一致性');
    samples = counts;
    return { id: 'hal-rx' + rx, elf_sha256: row.elf_sha256, report_sha256: row.report_sha256,
      frames: row.arm_frames, transport_sha256: row.transport_sha256 };
  });
  const row = index.routes[schedule + '-rx0'];
  return { schedule, paths, samples, work_frames: row.arm_workload_batches, mcu_frames: row.arm_frames,
    dma_commits: row.arm_commits, dma_segments: row.arm_segments, load_bytes: row.arm_read_bytes,
    store_bytes: row.arm_write_bytes, received: row.uart_received };
}

function collectAttention(root, cases, fullHash, images) {
  return folder(root, '3c78dcc', 'attention', dir => {
    const index = report(dir, 'summary.json', source.attention);
    scope(index, 'siant-attention-review-v1');
    verify(index.complete && index.full_decoder === false && fullHash === index.full_sha256, '注意力范围');
    const formats = new Set();
    for (const [key, row] of Object.entries(index.cases)) inChild(dir, key, child => {
      const { long, image_sha256 } = cases.get(key);
      const meta = report(child, 'metadata.json', row.metadata_sha256, 4);
      const oracle = report(child, 'oracle.json', row.oracle_sha256, 32);
      scope(oracle, 'siant-attention-reference-v1');
      verify(meta.source.full512_sha256 === fullHash && meta.source.image_sha256 === image_sha256 &&
        same(meta.source.selected_sha256, index.positions.map(i => long.steps[i].sha256)) &&
        same(index.positions, oracle.positions.map(s => s.position)) && oracle.heads_sha256 === row.heads_sha256 &&
        oracle.ordered_differing_bits === 0 && oracle.metadata_sha256 === row.metadata_sha256, key + ' 注意力输入');
      const shared = hasEntry(child, 'actual-heads.f32')
        ? Buffer.from(readBytes(child, 'actual-heads.f32', 622080).toString('hex')) : null;
      formats.add(shared ? 'shared' : 'original');
      cases.get(key).attention = {
        samples: oracle.positions.map(({ position, keys, sha256, layers, dense_f64 }) =>
          ({ position, keys, sha256, layers, dense_f64_max_abs: dense_f64.max_abs })),
        heads_sha256: row.heads_sha256, ordered_elements: row.ordered_elements,
        schedules: schedules.map(s => attentionRun(child, row, oracle, s, shared, images)),
      };
    });
    verify(formats.size === 1, '注意力报告格式混用');
    return { format: [...formats][0], totals: index.totals };
  });
}

// This optional fixed-prefix comparison used different inputs. Bind it
// separately so its numeric failure is never applied to a greedy case.
function nativeTrace(root, item) {
  if (!hasEntry(root, '89faa13')) return null;
  return inChild(root, '89faa13', dir => {
    if (!hasEntry(dir, 'trace.json')) return null;
    const hash = '054a7f369c5f40079031f5165ddb031897a740dabd6e381fed8cca4c897d8fb2';
    const trace = report(dir, 'trace.json', hash);
    verify(trace.image_sha256 === item.image_sha256 && trace.id === 'smollm2-f32-forced' &&
      trace.measured_hardware === false && trace.numeric_valid === false, '固定前缀 F32');
    const { elements, outside } = trace.comparison;
    return { revision: '89faa13', sha256: hash, transformers: trace.transformers,
      input_ids: trace.input_ids, elements, outside, numeric_valid: trace.numeric_valid };
  });
}

export function openFeedback(path) {
  const cases = new Map();
  if (path === undefined) return { cases, index: { available: false } };
  verify(typeof path === 'string' && path.length, '归档目录');
  return inDirectory(path, root => {
    const short = collectShort(root, cases);
    const long = collectLong(root, cases);
    const attention = collectAttention(root, cases, long.reference_sha256, short.hal_images);
    const entries = [...cases.values()].map(({ key, precision, short, long }) => ({
      key, precision, short_positions: short.positions, has_long: !!long,
    }));
    const index = { available: true, ...scopeFlags, cases: entries,
      native_f32: nativeTrace(root, cases.get('canonical-f32')),
      sha256: { ...source, full: long.reference_sha256 }, attention_format: attention.format,
      totals: { tiny: short.tiny, smollm2: short.smollm2, long: long.totals, attention: attention.totals } };
    const result = { cases, index };
    const boot = loadBootReview(root, cases);
    if (boot) {
      index.boot_review = boot.index;
      result.boot = boot.view;
    }
    const hal = loadHalReview(root, cases, long.reference_sha256);
    const timing = loadStreamTiming(root, cases, long.reference_sha256);
    attachBoardSensitivity(root, cases, timing);
    const native = loadNativeLong(root, cases.get('canonical-f32'), long.canonicalF32, long.reference_sha256);
    if (native) {
      index.native_long = native.index;
      result.native = new Map([[native.group.key, native.group]]);
    }
    if (hal) {
      index.hal_review = hal.index;
      result.segments = hal.groups;
    }
    if (timing) {
      index.stream_timing = timing.index;
      result.timing = timing.groups;
    }
    return result;
  });
}
