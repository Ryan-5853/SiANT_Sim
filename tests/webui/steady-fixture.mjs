// Isolated, synthetic records. No executable, device, acceptance asset or
// real inference output is used for fault injection.
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { folder, identity } from '../../apps/manager/steady-records.mjs';

const hash = v => createHash('sha256').update(v).digest('hex');
const noAccess = { hardware_verified: false, deployable: false, external_access: false, physical_protocol: null };
const kv = n => ({ 'keys.bin': hash(n ? 'k'+n : ''), 'values.bin': hash(n ? 'v'+n : '') });
const at = (n, f) => Array.from({ length: n }, (_,i) => f(i));
const digest = hash('test only');
const utc = ms => new Date(ms).toISOString().replace(/\.\d{3}Z/, 'Z') + '\n';

export function archive(t) {
  const base = fileURLToPath(new URL('./test-results/', import.meta.url));
  mkdirSync(base, { recursive: true });
  const root = mkdtempSync(join(base, 'steady-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  for (const name of ['logs','cases']) mkdirSync(join(root, name));
  return root;
}

// A single frame per logical endpoint and position keeps counts legible.
function flow(n, hal, rx) {
  const counters = n => ({ dma_segments: n, dma_commits: n, load_bytes: n, store_bytes: n * 367104 });
  const by_endpoint = {}, sequences = {};
  for (let i = 0; i < 4; i++) {
    by_endpoint[i] = { frames: 16, reply_bytes: 832, request_bytes: 832, ...counters(16) };
    by_endpoint[128+i] = { frames: 16, reply_bytes: 832, request_bytes: 832 };
    sequences[i] = sequences[128+i] = n;
  }
  const traffic = { decode: { frames: 128, mcu_frames: 64, control_frames: 64,
    request_bytes: 6656, reply_bytes: 6656, request_sha256: digest, replies_sha256: digest,
    ...counters(64), by_endpoint } };
  if (n === 16) {
    const startup = { frames: 16, mcu_frames: 8, control_frames: 8, request_bytes: 832,
      reply_bytes: 832, by_endpoint: {} };
    for (const i of Object.keys(by_endpoint)) {
      startup.by_endpoint[i] = { frames: 2, request_bytes: 104, reply_bytes: 104 };
    }
    traffic.startup = startup;
  }
  const observations = { ...counters(4*n), prefetch_bytes: n*4, flush_bytes: n * 1468416 };
  const cumulative = { steps: n, batches: n*8, sequences, requests_sha256: hash('request'+n),
    replies_sha256: hash('reply'+n), checkpoints_sha256: hash('checkpoint'+n), observations };
  if (hal) {
    cumulative.mmio = at(4, () => ({ guest_trace_sha256: digest, page_state_sha256: digest,
      counts: { r4: n }, accesses: n }));
    Object.assign(observations, { cpu: 'cortex-m7', cpu_model: 10, mmio: 'synthetic',
      arm_workload_batches: n*4, arm_frames: n*4+8, arm_commits: n*4, arm_segments: n*4,
      arm_read_bytes: n*4, arm_write_bytes: n*1468416,
      deployable: false, control: 'host_c', uart_rx_stream: rx,
      hal19: { ...noAccess, startup: false, node_id_source: 'test_wrap', elf_sha256: digest,
        nodes: at(4, node_id => ({ node_id, uart_rx_stream: rx, commits: n, segments: n,
          read_bytes: n, write_bytes: n*367104, uart_replies: n+2 })) } });
  }
  return { traffic, cumulative };
}

export function session(root, tag, opts = {}) {
  const { positions = 16, close = false, peer } = opts;
  const id = identity(tag), hal = id.mode === 'hal', profile = hal;
  const path = join(root, 'cases', tag), log = join(root, 'logs', tag);
  mkdirSync(path, { recursive: true });
  const save = (name, data) => {
    const bytes = JSON.stringify(data) + '\n';
    writeFileSync(name, bytes);
    return hash(bytes);
  };
  const context = { ...id, ...noAccess, image_sha256: hash(id.precision), runtime_sha256: digest,
    reference_compared: false, startup: false, restores: 0, sampling: 'host_greedy_cluster_ddr_f32le' };
  const header = hal ? { ...noAccess, firmware: 'test_only', uart_rx_stream: id.rx, startup: false,
    node_id_source: 'test_wrap', elf_sha256: digest, hal19: { acceptance_sha256: digest, peer_sha256: digest } } :
    { ...noAccess, firmware: 'host_c', peer_sha256: digest };
  const origin = { header, runtime_sha256: digest, planner_sha256: digest,
    config: { ...id, positions: 512, interval: 16, past: 0, profile,
      image_sha256: context.image_sha256, sha256: kv(0) } };
  // Model the runtime digests without staging or reading any binaries.
  const signed = (value, fields) => hash(JSON.stringify(value, fields.sort(), 2) + '\n');
  origin.runtime_files = { 'fixtures/config.json': signed(origin.config, [...Object.keys(origin.config),
    'keys.bin', 'values.bin']), 'fixtures/keys.bin': kv(0)['keys.bin'], 'fixtures/values.bin': kv(0)['values.bin'],
    'fixtures/weights.bin': context.image_sha256, 'fixtures/peer.so': digest, 'fixtures/siant-fw-steady-plan': digest,
    ...(hal ? { 'fixtures/port.elf': digest } : {}) };
  context.runtime_sha256 = origin.runtime_sha256 = signed(origin.runtime_files, Object.keys(origin.runtime_files));
  const origin_sha256 = save(join(path, 'origin.json'), origin);
  const lines = [], steps = [], snapshots = [];
  const input_ids = rows => rows.map(s => s.input_id);
  const generated_ids = rows => rows.filter(s => s.position >= 4).map(s => s.top1);
  let cumulative;
  for (let i = 0; i < positions; i++) {
    const n = i + 1, top1 = 700+n, sha256 = hash('step'+i);
    const input_id = [504,3575,282,4649,314][i] ?? steps[i-1].top1;
    steps.push({ position: i, input_id, sha256, top1, top2: 4000, checkpoints: 333, bytes: 588288,
      top1_f32le: '0000803f', top2_f32le: '00000000',
      phase: i < 5 ? 'prefill' : 'decode', batches: 8, logits_sha256: hash('logits'+i) });
    lines.push(JSON.stringify({ event: 'position', position: i, top1, batches: 8, sha256 }));
    if (n % 16) continue;
    const past = n-16, rows = steps.slice(past);
    const part = { ...context, schema: 'siant-fw-steady-snapshot-v1', stream: 'snapshot', session_complete: false,
      layout_sha256: digest, ddr_bytes: 32768, rope_sha256: digest,
      next_metadata_sha256: n === 512 ? null : digest, checkpoints_sha256: hash('checkpoint'+n),
      count: 16, past, initial_kv_sha256: kv(past), final_kv_sha256: kv(n), steps: rows,
      input_id: rows[0].input_id, input_ids: input_ids(rows), generated_ids: generated_ids(rows),
      ...flow(n, hal, id.rx) };
    const dir = join(path, folder(n));
    mkdirSync(dir, { recursive: true });
    snapshots.push({ folder: folder(n), past, count: 16, report_sha256: save(join(dir,'report.json'), part) });
    cumulative = part.cumulative;
    if (profile) lines.push(JSON.stringify({ event: 'host_frame_wall_ns', start: past, end: n,
      samples: { test: 128 }, elapsed: { test: 3000 } }));
    lines.push(JSON.stringify({ event: 'snapshot', positions: n, batches: n*8,
      checkpoints_sha256: cumulative.checkpoints_sha256 }));
  }
  const n = snapshots.length * 16;
  const common = { planner_sha256: origin.planner_sha256, interval: 16, positions: n, full_context: n === 512,
    session_complete: close, snapshots, cumulative, final_kv_sha256: kv(n),
    checkpoints_sha256: cumulative?.checkpoints_sha256 };
  let report_sha256 = null;
  writeFileSync(log + '.begin', utc(Date.now()-3000));
  if (close) {
    report_sha256 = save(join(path,'report.json'), { ...context, ...common,
      schema: 'siant-fw-steady-v1', header, runtime_files: origin.runtime_files,
      steps, input_ids: input_ids(steps), generated_ids: generated_ids(steps) });
    lines.push(JSON.stringify({ positions: 512, session_complete: true,
      checkpoints_sha256: common.checkpoints_sha256 }, null, 2), '\tCommand being timed: never-export-this',
      '\tExit status: 0');
    writeFileSync(log + '.end', utc(Date.now()-500));
    writeFileSync(log + '.exit', '0\n');
  }
  writeFileSync(log + '.log', lines.length ? lines.join('\n') + '\n' : '');
  const review = join(root, tag + '-' + (close ? 'complete' : n) + '.json');
  if (n && (peer || close)) save(review, { ...common, schema: 'siant-steady-review-v1',
    backend: hal ? 'rx'+id.rx : 'c', mmio: id.mmio, name: id.name, schedule: id.schedule,
    hardware_verified: false, deployable: false, timed: false, origin_sha256, report_sha256,
    full_index_sha256: digest, image_sha256: context.image_sha256, generated: n-4,
    verified_binary32: n*147072, restores: 0, peer_origin_sha256: peer?.origin_sha256,
    peer_report_sha256: close ? peer?.report_sha256 : null });
  return { path, log, review, origin_sha256, report_sha256 };
}
