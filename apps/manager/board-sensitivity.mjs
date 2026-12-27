import { createHash } from 'node:crypto';
import { isDeepStrictEqual as same } from 'node:util';
import { hasEntry, inChild, nonnegative, parseObject, readBytes } from './report-files.mjs';

// Register only the released summary. Everything else must be bound both to
// its original bytes and to the existing stream Timing and host C reports.
const sensitivitySha256 = '5581564098a66a6cf7c38c91d1df470724ef6ced7eefebbfbe87483255e0c613';
const archive = '0fbcf98';
const schema = 'siant-board-sensitivity-1';
const oldSummary = '5fe923ebec4aa32894b99b179ce4711f36e5ba0a550d692003d292faff9135b6';
const key = 'canonical-w4a8';
const base = { baud: 3000000, data_Bps: 52000000, ddr_Bps: 320000000, setup_ns: 2000, gemv_ppm: 1000000 };
const parameters = {
  baseline: base, command: { ...base, baud: 2400000 }, payload: { ...base, data_Bps: 41600000 },
  ddr: { ...base, ddr_Bps: 256000000 }, gemv: { ...base, gemv_ppm: 1250000 }, setup: { ...base, setup_ns: 2500 },
};
const names = Object.keys(parameters);
const windows = { ttft: [0,4], steady: [5,511], block_0: [5,127], block_1: [128,255],
  block_2: [256,383], block_3: [384,511] };
const services = ['control_busy_ns','uart_busy_ns','cpu_busy_ns','dma_busy_ns','ddr_busy_ns',
  'gemv_busy_ns','dma_serial_ns','ddr_serial_ns','host_read_ns'];
const fixed = ['position','phase','input_id','request_sha256','reply_sha256','frames','request_bytes',
  'reply_bytes','load_bytes','store_bytes','dma_commits','macs','control_busy_ns'];
const stepFields = [...new Set([...fixed, ...services, 'start_ns','end_ns','dma_turns','ddr_turns',
  'gemv_calls','gemv_cycles','gemv_macs'])];
const sha = value => createHash('sha256').update(value).digest('hex');
const digest = hex => typeof hex === 'string' && /^[0-9a-f]{64}$/.test(hex);
const sum = (rows, field) => rows.reduce((n, row) => n + row[field], 0);
const size = (list, n) => Array.isArray(list) && list.length === n;
const exact = (row, fields) => row && same(Object.keys(row).sort(), [...fields].sort());

function check(ok, detail) {
  if (!ok) throw new Error('单因素时序核对失败（' + detail + '）');
}

function read(dir, file, hash, kib) {
  const bytes = readBytes(dir, file, kib * 1024);
  check(digest(hash) && sha(bytes) === hash, file + ' SHA-256');
  return parseObject(new TextDecoder('utf-8', { fatal: true }).decode(bytes), file);
}

// Timing counts 512 positions only. The host also accounts for sixteen
// initialization batches, including two 52-byte MCU requests per node.
function workload(ref, item, host, run) {
  check(ref.header?.data_Bps === base.data_Bps && ref.header.schedule === 'paired' &&
    ref.header.precision === 'w4a8' && ref.header.norm_policy === 'stream' &&
    ref.request_sha256 === run.request_sha256 && ref.reply_sha256 === run.reply_sha256 &&
    digest(ref.layout_sha256) && size(ref.steps, 512) && size(ref.pages, 32) &&
    ref.pages.every((p, i) => p.past === i * 16 && p.count === 16 && digest(p.request_sha256) &&
      digest(p.reply_sha256)), '旧时序工作量');
  let end = 0, mcu_frames = 0, mcu_request_bytes = 0;
  for (const [i, r] of ref.steps.entries()) {
    check(r.position === i && r.phase === (i < 5 ? 'prefill' : 'decode') &&
      r.input_id === item.long.steps[i].input_id && r.frames === host.batches[i] &&
      r.start_ns === end && r.end_ns === end + run.elapsed_ns[i] &&
      digest(r.request_sha256) && digest(r.reply_sha256) && size(r.nodes, 4) &&
      r.host_ddr_read_bytes === 196608 && r.host_read_ns === 614700 &&
      ['request_bytes','reply_bytes','load_bytes','store_bytes','dma_commits','dma_segments','macs']
        .every(k => nonnegative(r[k])) && r.reply_bytes === r.frames * 52 &&
      r.request_bytes >= r.reply_bytes && r.request_bytes <= 532 * r.frames, '基准位置 ' + i);
    for (const n of r.nodes) check(nonnegative(n.request_bytes) && nonnegative(n.reply_bytes) &&
      n.reply_bytes % 52 === 0 && n.request_bytes >= n.reply_bytes, '节点字节数');
    const rx = sum(r.nodes, 'reply_bytes'), tx = sum(r.nodes, 'request_bytes');
    const control = (r.reply_bytes - rx) / 52;
    check(control > 0 && r.request_bytes - tx === 52 * control && r.control_busy_ns === 3040 * control,
      '控制与命令帧');
    end = r.end_ns;
    mcu_frames += rx / 52;
    mcu_request_bytes += tx;
  }
  const totals = Object.fromEntries(['frames','request_bytes','reply_bytes','macs','load_bytes','store_bytes',
    'dma_commits','dma_segments'].map(k => [k, sum(ref.steps, k)]));
  check(Object.values(totals).every(nonnegative) && totals.frames === host.workload_batches &&
    ['load_bytes','store_bytes','dma_commits','dma_segments'].every(k => totals[k] === host[k]) &&
    mcu_frames + 8 === host.mcu_frames && mcu_request_bytes + 8 * 52 === host.received &&
    ref.end?.positions === 512 && ref.end.sim_time_ns === end && ref.end.ttft_ns === run.ttft_ns, '宿主 C 总计');
  return { ...totals, mcu_frames, mcu_request_bytes };
}

// Each separate transmission rounds its duration up by less than one ns.
// The products in this test exceed Number.MAX_SAFE_INTEGER.
function serialized(ns, units, rate, count) {
  const extra = BigInt(ns) * BigInt(rate) - BigInt(units) * 1000000000n;
  return extra >= 0n && extra < BigInt(count) * BigInt(rate);
}

function validateRun(name, run, ref, baseline) {
  const p = parameters[name];
  check(exact(run, ['name','parameters','layout_sha256','request_sha256','reply_sha256','pages','steps','end']) &&
    run.name === name && same(run.parameters, p) && run.layout_sha256 === ref.layout_sha256 &&
    run.request_sha256 === ref.request_sha256 && run.reply_sha256 === ref.reply_sha256 &&
    same(run.pages, ref.pages) && size(run.steps, 512), name + ' 参数或逻辑帧');
  let end = 0;
  for (const [i, r] of run.steps.entries()) {
    const old = ref.steps[i];
    check(exact(r, stepFields) && fixed.every(k => r[k] === old[k]) && services.every(k => nonnegative(r[k])) &&
      r.start_ns === end && nonnegative(r.end_ns) && r.end_ns > end &&
      nonnegative(r.ddr_turns) && nonnegative(r.dma_turns), name + ' 位置 ' + i);
    const elapsed = r.end_ns - end, bytes = r.load_bytes + r.store_bytes, n = r.dma_commits;
    const tx = sum(old.nodes, 'request_bytes'), rx = sum(old.nodes, 'reply_bytes');
    check(r.control_busy_ns <= elapsed && r.ddr_busy_ns <= elapsed &&
      r.gemv_busy_ns <= r.cpu_busy_ns && r.cpu_busy_ns <= 4 * elapsed &&
      r.uart_busy_ns <= 4 * elapsed && r.dma_busy_ns <= 4 * elapsed && r.dma_turns <= n && r.ddr_turns <= n + 1 &&
      r.host_read_ns === (name === 'ddr' ? 768300 : 614700) &&
      r.dma_busy_ns === r.dma_serial_ns + n * p.setup_ns + 500 * r.dma_turns &&
      r.ddr_busy_ns === r.ddr_serial_ns + 200 * (n + 1) + 100 * r.ddr_turns &&
      r.gemv_calls === 2368 && r.gemv_macs === 134479872 &&
      r.gemv_cycles === r.gemv_calls * 52 + r.gemv_macs * (p.gemv_ppm / 500000) &&
      serialized(r.uart_busy_ns, 10 * (tx + rx), p.baud, 2 * rx / 52) &&
      serialized(r.dma_serial_ns, bytes, p.data_Bps, n) &&
      serialized(r.ddr_serial_ns, bytes + 196608, p.ddr_Bps, n + 1) &&
      serialized(r.gemv_busy_ns, r.gemv_cycles, 520000000, r.gemv_calls), name + ' 服务量');
    if (name === 'baseline') {
      check(r.end_ns === old.end_ns && r.ddr_busy_ns === old.ddr_busy_ns &&
        ['cpu_busy_ns','uart_busy_ns','dma_busy_ns'].every(k => r[k] === sum(old.nodes, k)), '基准耗时');
    } else {
      const original = baseline[i];
      // Queue order and direction changes may differ even on identical bytes.
      check(r.cpu_busy_ns - r.gemv_busy_ns === original.cpu_busy_ns - original.gemv_busy_ns &&
        [['command','uart_busy_ns'],['payload','dma_serial_ns'],['ddr','ddr_serial_ns'],['gemv','gemv_busy_ns']]
          .every(([factor,k]) => factor === name ? r[k] > original[k] : r[k] === original[k]), name + ' 单因素');
    }
    end = r.end_ns;
  }
  check(same(run.end, { positions: 512, end_ns: end, ttft_ns: run.steps[4].end_ns }), name + ' 结束位置');
}

// Rebuild every displayed interval, including the shorter first decode
// block. The first five positions belong only to first-token latency.
function metrics(rows) {
  const intervals = {};
  for (const [name, [first, last]] of Object.entries(windows)) {
    const duration_ns = rows[last].end_ns - rows[first].start_ns;
    intervals[name] = { first, last, duration_ns, mean_ns: duration_ns / (last - first + 1) };
  }
  const edges_ns = Object.fromEntries([127,128,255,256,383,384,510,511].map(i =>
    [i, rows[i].end_ns - rows[i].start_ns]));
  return { intervals, ttft_ns: intervals.ttft.duration_ns, tokens_per_second: 1e9 / intervals.steady.mean_ns,
    edges_ns, dma_turns: sum(rows, 'dma_turns'), ddr_turns: sum(rows, 'ddr_turns'),
    service_ns: Object.fromEntries(services.map(k => [k, sum(rows, k)])) };
}

function ranking(cases, window) {
  const { first, last, duration_ns } = cases.baseline.intervals[window];
  return names.slice(1).map(name => {
    const delta_ns = cases[name].intervals[window].duration_ns - duration_ns;
    return { name, delta_ns, mean_delta_ns: delta_ns / (last - first + 1), latency_fraction: delta_ns / duration_ns };
  }).sort((a,b) => b.delta_ns - a.delta_ns || a.name.localeCompare(b.name));
}

export function verifyBoardSensitivity(dir, pin, item, timing) {
  const data = read(dir, 'summary.json', pin, 32);
  check(exact(data, ['schema','experiment_sha256','positions','matched_cases','matched_pages','matched_positions',
    'measured_hardware','numeric','request_sha256','reply_sha256','frames_per_case','cases','latency_rankings',
    'sha256']) && data.schema === schema && data.measured_hardware === false && data.numeric === false &&
    data.positions === 512 && data.matched_cases === names.length && data.matched_positions === names.length * 512 &&
    data.matched_pages === names.length * 32 && exact(data.cases, names) && exact(data.sha256, names) &&
    new Set(Object.values(data.sha256)).size === names.length, '实验范围');
  const host = item?.long?.schedules.find(row => row.schedule === 'paired');
  const point = timing?.runs.find(row => row.schedule === 'paired' && row.data_Bps === base.data_Bps);
  const setup = read(dir, 'experiment.json', data.experiment_sha256, 8);
  check(point && host && item.key === key && timing.key === key && timing.timing_summary_sha256 === oldSummary &&
    timing.image_sha256 === item.image_sha256 && timing.mode === 'timing' && timing.numeric === false &&
    timing.norm_policy === 'stream' && timing.hardware_verified === false && timing.deployable === false &&
    data.request_sha256 === point.request_sha256 && data.reply_sha256 === point.reply_sha256 &&
    data.frames_per_case === host.workload_batches && digest(setup.engine_sha256) && digest(setup.tool_sha256) &&
    same(setup, { schema, mode: 'timing', measured_hardware: false, numeric: false, precision: 'w4a8', nodes: 4,
      norm_policy: 'stream', schedule: 'paired', positions: 512, only_named_parameter_changes: true,
      service_ratio: [5,4], parameters, image_sha256: item.image_sha256, reference_sha256: point.result_sha256,
      firmware_sha256: host.report_sha256, baseline_summary_sha256: oldSummary,
      engine_sha256: setup.engine_sha256, tool_sha256: setup.tool_sha256 }), '流式 Timing 来源与参数');
  // The host file has already been parsed and verified in the C archive.
  // Compare the separate copy by bytes; do not create a second authority.
  check(sha(readBytes(dir, 'firmware.json', 256 * 1024)) === host.report_sha256, 'firmware.json SHA-256');
  const reference = read(dir, 'reference.json', point.result_sha256, 1024);
  const totals = workload(reference, item, host, point);
  let baseline;
  for (const name of names) {
    const source = read(dir, name + '.json', data.sha256[name], 512);
    validateRun(name, source, reference, baseline);
    if (name === 'baseline') baseline = source.steps;
    check(same(data.cases[name], metrics(source.steps)), name + ' 区间汇总');
  }
  check(same(data.latency_rankings, Object.fromEntries(Object.keys(windows).map(k =>
    [k, ranking(data.cases, k)]))), '延迟排序');
  const order = ['baseline', ...data.latency_rankings.steady.map(row => row.name)];
  return {
    archive, schema, key, schedule: 'paired', nodes: 4, mode: 'timing', norm_policy: 'stream',
    precision: 'w4a8', only_named_parameter_changes: true,
    numeric: false, measured_hardware: false, hardware_verified: false, deployable: false, simulated: true,
    positions: 512, service_ratio: setup.service_ratio, data_Bps: base.data_Bps,
    summary_sha256: pin, experiment_sha256: data.experiment_sha256, timing_summary_sha256: oldSummary,
    image_sha256: item.image_sha256, reference_sha256: point.result_sha256, firmware_sha256: host.report_sha256,
    request_sha256: point.request_sha256, reply_sha256: point.reply_sha256, totals,
    cases: order.map(name => {
      const { intervals, ttft_ns } = data.cases[name];
      return { name, parameters: parameters[name], sha256: data.sha256[name], ttft_ns,
        steady_ns: intervals.steady.duration_ns,
        blocks_ns: [0,1,2,3].map(i => intervals['block_' + i].duration_ns) };
    }),
  };
}

export function attachBoardSensitivity(root, items, timing) {
  if (!hasEntry(root, archive)) return;
  const group = timing?.groups.get(key);
  const view = inChild(root, archive, dir => {
    const files = ['summary','experiment','reference','firmware', ...names];
    if (!files.some(file => hasEntry(dir, file + '.json'))) return null;
    return verifyBoardSensitivity(dir, sensitivitySha256, items.get(key), group);
  });
  if (!view) return;
  // Keep the four stream rows and the sensitivity table in one response so
  // a model switch or partial reload can never mix two different baselines.
  group.sensitivity = view;
  timing.index.sensitivity = { archive, key, schema, summary_sha256: view.summary_sha256 };
  timing.index.records[key].sha256 = sha(JSON.stringify(group));
}
