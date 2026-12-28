import { isDeepStrictEqual as same } from 'node:util';
import { check, nonnegative, object, parseObject } from './report-files.mjs';

// This is the steady_hal19 stream only. The letter identifies a run slot,
// not a target in LAB-01. Never infer a device or a port from a log line.
export const slots = {
  steady4x: ['w4a8', 'paired', 'hal', 2], steady8x: ['w8a8', 'paired', 'hal', 0],
  steady4c: ['w4a8', 'paired', 'c'], steady4l: ['w4a8', 'pipeline', 'c'],
  steady8p: ['w8a8', 'paired', 'c'], steady8l: ['w8a8', 'pipeline', 'c'],
  steadyfp: ['f32', 'paired', 'c'], steadyfl: ['f32', 'pipeline', 'c'],
};
export const pairedC = { steady4x: 'steady4c', steady8x: 'steady8p' };
const prompt = [504, 3575, 282, 4649, 314];
const empty = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';
const offline = { deployable: false, hardware_verified: false, physical_protocol: null, external_access: false };
const limit = 512;
const interval = 16;
const positive = v => nonnegative(v) && v > 0;
const id = n => nonnegative(n) && n < 49152;
const digest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const sum = list => list.reduce((a,b) => a + b, 0);
const matches = (value, expected) => Object.entries(expected).every(([k,v]) => same(value?.[k], v));
const kv = value => object(value) && Object.keys(value).length === 2 &&
  digest(value['keys.bin']) && digest(value['values.bin']);
const score = hex => typeof hex === 'string' && /^[0-9a-f]{8}$/.test(hex)
  ? Buffer.from(hex, 'hex').readFloatLE() : NaN;
export const folder = count => 'through-' + String(count - 1).padStart(3, '0');

export function identity(tag) {
  const [precision, schedule, mode, rx = null] = slots[tag];
  const hal = mode === 'hal';
  return { mode, precision, schedule, name: 'canonical-' + precision, model: 'smollm2',
    rx, mmio: hal ? 'pages' : 'hooks', norm_policy: 'stream' };
}

export function checkOrigin(tag, origin) {
  const { config, header } = origin;
  const expected = identity(tag), hal = expected.mode === 'hal';
  check(matches(config, { ...expected, positions: limit, interval, past: 0,
    sha256: { 'keys.bin': empty, 'values.bin': empty } }) && typeof config.profile === 'boolean' &&
    (hal || !config.profile) && digest(config.image_sha256) &&
    digest(origin.planner_sha256) && digest(origin.runtime_sha256) && matches(header, offline), 'origin');
  if (hal) {
    check(matches(header, { firmware: 'test_only', uart_rx_stream: expected.rx, startup: false, node_id_source: 'test_wrap' }) &&
      digest(header.elf_sha256) && digest(header.hal19?.acceptance_sha256), 'HAL source');
  } else check(header.firmware === 'host_c' && digest(header.peer_sha256), 'C source');
}

// Only whole newline-terminated records count. The optional wall-clock
// profile and /usr/bin/time trailer are not inference timing or telemetry.
export function parseProgress(text, profile) {
  const lines = text.split('\n');
  const suffix = lines.pop(), partial = !!suffix;
  const rows = [], snapshots = [];
  let batches = 0, profiled = false, done = false, exit = null;
  check(lines.length <= 660 && suffix.length <= 4096, 'line count');
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i], n = rows.length;
    check(line.length <= 4096, 'line length');
    if (done) {
      check(line.startsWith('\t'), 'trailer');
      if (line.startsWith('\tExit status:')) {
        check(exit === null && /^\tExit status: [0-9]{1,3}$/.test(line), 'exit');
        exit = Number(line.split(' ').at(-1));
      }
      continue;
    }
    if (line === '{' && snapshots.length === 32) {
      if (i + 4 >= lines.length) return { rows, snapshots, batches, partial: true, done, exit };
      const final = parseObject(lines.slice(i, i+5).join('\n'), 'end');
      check(same(final, { positions: limit, session_complete: true,
        checkpoints_sha256: snapshots.at(-1).checkpoints_sha256 }), 'end');
      done = true;
      i += 4;
      continue;
    }
    const event = parseObject(line, 'progress');
    if (event.event === 'position') {
      check(n < limit && snapshots.length === Math.floor(n / interval) && event.position === n &&
        id(event.top1) && digest(event.sha256) && positive(event.batches) && event.batches <= 100000 &&
        Object.keys(event).length === 5, 'position');
      rows.push(event);
      batches += event.batches;
    } else if (event.event === 'host_frame_wall_ns') {
      check(profile && !profiled && event.start === n - interval && event.end === n &&
        n === (snapshots.length+1)*interval && object(event.samples) && object(event.elapsed) &&
        same(Object.keys(event.elapsed).sort(), Object.keys(event.samples).sort()) &&
        Object.values(event.samples).every(nonnegative) && Object.values(event.elapsed).every(nonnegative) &&
        sum(Object.values(event.samples)) === batches - (snapshots.at(-1)?.batches ?? 0), 'profile');
      profiled = true;
    } else {
      check(event.event === 'snapshot' && profiled === profile && n === (snapshots.length+1)*interval &&
        event.positions === n && event.batches === batches && digest(event.checkpoints_sha256) &&
        Object.keys(event).length === 4, 'snapshot');
      snapshots.push(event);
      profiled = false;
    }
  }
  return { rows, snapshots, batches, partial, done, exit };
}

function context(origin) {
  const { mode, precision, schedule, name, model, rx, mmio, norm_policy, image_sha256 } = origin.config;
  return { ...offline, mode, precision, schedule, name, model, rx, mmio, norm_policy, image_sha256,
    runtime_sha256: origin.runtime_sha256, reference_compared: false, startup: false, restores: 0,
    sampling: 'host_greedy_cluster_ddr_f32le' };
}

const counters = ['dma_commits','dma_segments','load_bytes','store_bytes'];
export function begin() {
  return { nodes: [0,1,2,3].map(node => ({ node, frames: 0, control: 0,
    dma_commits: 0, dma_segments: 0, load_bytes: 0, store_bytes: 0 })),
    steps: [], parts: [], links: [], kv: { 'keys.bin': empty, 'values.bin': empty } };
}

function movement(state, part, origin) {
  const { cumulative, traffic } = part;
  const { observations: obs, sequences } = cumulative;
  const { decode } = traffic, endpoints = decode.by_endpoint;
  check((part.past === 0 ? matches(traffic.startup, { frames: 16, mcu_frames: 8, control_frames: 8,
      request_bytes: 832, reply_bytes: 832 }) : !traffic.startup) &&
    Object.keys(traffic).length === (part.past ? 1 : 2) && Object.keys(endpoints).length === 8 &&
    Object.keys(sequences).length === 8 && digest(cumulative.requests_sha256) &&
    digest(cumulative.replies_sha256) && digest(decode.request_sha256) && digest(decode.replies_sha256) &&
    decode.reply_bytes === decode.frames * 52 && positive(decode.request_bytes) &&
    sum(Object.values(endpoints).map(e => e.request_bytes)) === decode.request_bytes, 'traffic');
  const hal = origin.config.mode === 'hal';
  const observed = obs.hal19;
  if (hal) {
    check(matches(obs, { cpu: 'cortex-m7', cpu_model: 10, mmio: 'synthetic', deployable: false,
      uart_rx_stream: origin.config.rx, control: 'host_c' }) && matches(observed, { ...offline, startup: false,
      node_id_source: 'test_wrap', elf_sha256: origin.header.elf_sha256 }) &&
      observed.nodes.length === 4 && cumulative.mmio.length === 4, 'software instances');
  } else check(!observed && !cumulative.mmio, 'C');
  if (hal) {
    const frames = sum(state.nodes.map(n => n.frames)) + decode.mcu_frames;
    check(matches(obs, { arm_frames: frames+8, arm_workload_batches: frames,
      arm_commits: obs.dma_commits, arm_segments: obs.dma_segments,
      arm_read_bytes: obs.load_bytes, arm_write_bytes: obs.store_bytes }), 'M7 movement');
  }
  let mcu = 0, control = 0;
  for (const node of state.nodes) {
    const i = node.node, m = endpoints[i], c = endpoints[128+i];
    if (part.past === 0) {
      for (const ep of [i,i+128]) check(matches(traffic.startup.by_endpoint[ep],
        { frames: 2, reply_bytes: 104, request_bytes: 104 }), 'startup');
    }
    check(positive(m.frames) && positive(c.frames) && positive(m.request_bytes) &&
      c.request_bytes === 52*c.frames && m.reply_bytes === 52*m.frames && c.reply_bytes === 52*c.frames, 'endpoints');
    mcu += m.frames;
    control += c.frames;
    node.frames += m.frames;
    node.control += c.frames;
    check(sequences[i] === node.frames && sequences[i+128] === node.control, 'sequence');
    for (const k of counters) {
      check(nonnegative(m[k]) && nonnegative(node[k] + m[k]), 'counter');
      node[k] += m[k];
    }
    if (hal) {
      const trace = cumulative.mmio[i];
      check(digest(trace.guest_trace_sha256) && digest(trace.page_state_sha256) &&
        positive(trace.accesses) && Object.values(trace.counts).every(nonnegative) &&
        sum(Object.values(trace.counts)) === trace.accesses, 'MMIO');
      check(matches(observed.nodes[i], { node_id: i, uart_rx_stream: origin.config.rx, commits: node.dma_commits,
        segments: node.dma_segments, read_bytes: node.load_bytes, write_bytes: node.store_bytes,
        uart_replies: node.frames+2 }), 'HAL counters');
    }
  }
  check(mcu === decode.mcu_frames && control === decode.control_frames && mcu + control === decode.frames &&
    decode.frames === sum(part.steps.map(s => s.batches)) && cumulative.batches === sum(Object.values(sequences)) &&
    obs.load_bytes === obs.prefetch_bytes && obs.store_bytes === obs.flush_bytes && obs.store_bytes === cumulative.steps * 1468416 &&
    counters.every(k => sum(state.nodes.map(n => n[k])) === obs[k] &&
      sum(state.nodes.map(n => endpoints[n.node][k])) === decode[k]), 'movement');
}

export function appendPart(state, origin, log, report, hash) {
  const past = state.steps.length, end = past + interval;
  const mark = log.snapshots[past / interval];
  check(matches(report, { ...context(origin), schema: 'siant-fw-steady-snapshot-v1', stream: 'snapshot',
    session_complete: false, past, count: interval, initial_kv_sha256: state.kv }) &&
    kv(report.final_kv_sha256) && report.steps.length === interval &&
    matches(report.cumulative, { steps: end, batches: mark.batches, checkpoints_sha256: mark.checkpoints_sha256 }),
    'snapshot identity');
  const { ddr_bytes, layout_sha256, rope_sha256 } = report;
  check(positive(ddr_bytes) && digest(layout_sha256) && digest(rope_sha256) &&
    digest(report.checkpoints_sha256) &&
    (end === limit ? report.next_metadata_sha256 === null : digest(report.next_metadata_sha256)) &&
    (past ? matches(state.parts[0], { ddr_bytes, layout_sha256, rope_sha256 })
      : report.checkpoints_sha256 === mark.checkpoints_sha256), 'snapshot layout');
  for (const step of report.steps) {
    const i = state.steps.length;
    const input = i < prompt.length ? prompt[i] : state.steps[i-1].top1;
    const row = log.rows[i];
    check(matches(step, { position: i, sha256: row.sha256, top1: row.top1, batches: row.batches,
      input_id: input, bytes: 588288, checkpoints: 333, phase: i < prompt.length ? 'prefill' : 'decode' }) &&
      digest(step.logits_sha256) && id(step.top2) && step.top2 !== step.top1, 'step');
    const top = score(step.top1_f32le), runnerUp = score(step.top2_f32le);
    check(Number.isFinite(top) && Number.isFinite(runnerUp) && top >= runnerUp, 'scores');
    state.steps.push(step);
  }
  check(report.input_id === report.steps[0].input_id &&
    same(report.input_ids, report.steps.map(s => s.input_id)) &&
    same(report.generated_ids, report.steps.filter(s => s.position >= 4).map(s => s.top1)), 'tokens');
  movement(state, report, origin);
  state.kv = report.final_kv_sha256;
  state.parts.push(report);
  state.links.push({ folder: folder(end), past, count: interval, report_sha256: hash });
}

export function checkFinal(state, origin, final) {
  const part = state.parts.at(-1);
  check(state.steps.length === limit && matches(final, { ...context(origin), schema: 'siant-fw-steady-v1',
    header: origin.header, planner_sha256: origin.planner_sha256, interval, positions: limit,
    full_context: true, session_complete: true, snapshots: state.links, steps: state.steps,
    input_ids: state.steps.map(s => s.input_id), generated_ids: state.steps.slice(4).map(s => s.top1),
    cumulative: part.cumulative, final_kv_sha256: part.final_kv_sha256,
    checkpoints_sha256: part.cumulative.checkpoints_sha256 }), 'closed session');
}

export function checkReview(state, origin, reportHash, receipt, n, peer) {
  const { mode, name, mmio, schedule, image_sha256 } = origin.data.config;
  const part = state.parts[n / interval-1];
  const complete = receipt.session_complete;
  check(part && typeof complete === 'boolean' && (!complete || (n === limit && digest(reportHash))) &&
    matches(receipt, { schema: 'siant-steady-review-v1', backend: mode === 'hal' ? 'rx' + origin.data.config.rx : 'c',
      hardware_verified: false, deployable: false, timed: false, name, schedule, mmio, interval,
      image_sha256, positions: n, generated: n-4, verified_binary32: n*147072, restores: 0,
      origin_sha256: origin.hash, planner_sha256: origin.data.planner_sha256,
      full_context: n === limit, report_sha256: complete ? reportHash : null,
      snapshots: state.links.slice(0,n / interval), cumulative: part.cumulative,
      checkpoints_sha256: part.cumulative.checkpoints_sha256, final_kv_sha256: part.final_kv_sha256 }) &&
    digest(receipt.full_index_sha256), 'review');
  if (mode === 'hal') {
    check(peer && receipt.peer_origin_sha256 === peer.origin.hash &&
      receipt.full_index_sha256 === peer.review?.full_index_sha256 &&
      receipt.peer_report_sha256 === (complete ? peer.closureHash : null), 'C peer');
  }
}

export function comparePeer(state, log, origin, peer) {
  check(origin.config.image_sha256 === peer.origin.data.config.image_sha256 &&
    origin.planner_sha256 === peer.origin.data.planner_sha256 && peer.log.rows.length === limit, 'peer model');
  for (const [i,event] of log.rows.entries()) check(same(event, peer.log.rows[i]), 'peer position');
  for (const [i,part] of state.parts.entries()) {
    const other = peer.state.parts[i];
    check(['steps','traffic','layout_sha256','ddr_bytes','rope_sha256','checkpoints_sha256',
      'next_metadata_sha256','final_kv_sha256'].every(k => same(part[k], other[k])) &&
      matches(part.cumulative, { ...other.cumulative, observations: part.cumulative.observations }) &&
      matches(part.cumulative.observations, other.cumulative.observations), 'peer snapshot');
  }
}
