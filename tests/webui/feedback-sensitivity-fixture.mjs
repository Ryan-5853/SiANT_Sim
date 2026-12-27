import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { inDirectory } from '../../apps/manager/report-files.mjs';
import { verifyBoardSensitivity } from '../../apps/manager/board-sensitivity.mjs';
import { fixture, sha } from './feedback-fixture.mjs';

// In-memory synthetic coordinates for branch and browser checks only. Nine
// batches per position, four of them commands to the fabric control ports.
// No release pin, actual firmware or measured result is used here.
export function sensitivityFixture(t, syntheticTiming) {
  const root = mkdtempSync(fileURLToPath(new URL('./test-results/sensitivity-', import.meta.url)));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const source = fixture(), timing = syntheticTiming(source);
  const key = 'canonical-w4a8', item = source.cases.get(key);
  item.long = structuredClone(item.long);
  item.short = structuredClone(item.short);
  item.short.generated_ids = item.short.steps.slice(4).map(s => s.top1);
  item.short.vocab = 1024;
  for (const run of item.short.schedules) for (const path of run.paths) path.frames = 43;
  const host = item.long.schedules[1];
  const fw = { synthetic: true };
  const hash = x => sha(JSON.stringify(x));
  Object.assign(host, { load_bytes: 512 * 7000, store_bytes: 512 * 1000, dma_commits: 512, dma_segments: 1024,
    received: 260 * 512 + 416, report_sha256: hash(fw) });
  const base = { baud: 3000000, data_Bps: 52000000, ddr_Bps: 320000000, gemv_ppm: 1000000, setup_ns: 2000 };
  const parameters = { baseline: base, command: { ...base, baud: 2400000 }, payload: { ...base, data_Bps: 41600000 },
    ddr: { ...base, ddr_Bps: 256000000 }, gemv: { ...base, gemv_ppm: 1250000 }, setup: { ...base, setup_ns: 2500 } };
  const point = timing.doc.runs.find(row => row.key === key && row.schedule === 'paired' && row.data_Bps === 52000000);
  const common = {
    request_sha256: point.request_sha256, reply_sha256: point.reply_sha256, layout_sha256: sha('test layout'),
    pages: Array.from({ length: 32 }, (_, i) => ({ count: 16, past: i * 16,
      request_sha256: sha('q' + i), reply_sha256: sha('r' + i) })),
  };
  const old = timing.doc.timing_summary_sha256 = '5fe923ebec4aa32894b99b179ce4711f36e5ba0a550d692003d292faff9135b6';
  const flags = { schema: 'siant-board-sensitivity-1', positions: 512, measured_hardware: false, numeric: false };
  const files = { firmware: fw };
  const summary = { ...flags, matched_cases: 6, matched_positions: 3072, matched_pages: 192, frames_per_case: 4608,
    request_sha256: point.request_sha256, reply_sha256: point.reply_sha256, cases: {}, sha256: {}, latency_rankings: {} };
  const delays = { command: 120000000, payload: 80000000, ddr: 20000000, gemv: 10000000, setup: 500000 };
  const intervals = { ttft: [0,4], steady: [5,511], block_0: [5,127], block_1: [128,255],
    block_2: [256,383], block_3: [384,511] };
  for (const [name, p] of Object.entries(parameters)) {
    const gemv_cycles = 52 * 2368 + 134479872 * (name === 'gemv' ? 2.5 : 2);
    const gemv_busy_ns = Math.ceil(gemv_cycles * 1e9 / 520000000);
    const dma_serial_ns = Math.ceil(8000e9 / p.data_Bps);
    const ddr_serial_ns = Math.ceil(204608e9 / p.ddr_Bps);
    const work = { dma_serial_ns, ddr_serial_ns, gemv_busy_ns, cpu_busy_ns: gemv_busy_ns + 4000,
      dma_busy_ns: dma_serial_ns + p.setup_ns, ddr_busy_ns: ddr_serial_ns + 400,
      control_busy_ns: 4 * 3040, uart_busy_ns: Math.ceil(5200e9 / p.baud),
      host_read_ns: name === 'ddr' ? 768300 : 614700 };
    const duration = 1e9 + (delays[name] ?? 0);
    const steps = item.long.steps.map(({ position, input_id }) => ({
      position, input_id, phase: position < 5 ? 'prefill' : 'decode', ...work, frames: 9, request_bytes: 468,
      reply_bytes: 468, dma_commits: 1, macs: 134479872, load_bytes: 7000, store_bytes: 1000,
      gemv_cycles, gemv_calls: 2368, gemv_macs: 134479872, dma_turns: 0, ddr_turns: 0,
      start_ns: position * duration, end_ns: (position + 1) * duration,
      request_sha256: sha('request' + position), reply_sha256: sha('reply' + position),
    }));
    files[name] = { ...common, name, parameters: p, steps,
      end: { positions: 512, end_ns: duration * 512, ttft_ns: duration * 5 } };
    summary.cases[name] = {
      intervals: Object.fromEntries(Object.entries(intervals).map(([id, [first, last]]) =>
        [id, { first, last, mean_ns: duration, duration_ns: duration * (last - first + 1) }])),
      ttft_ns: duration * 5, tokens_per_second: 1e9 / duration, dma_turns: 0, ddr_turns: 0,
      service_ns: Object.fromEntries(Object.entries(work).map(([k,v]) => [k, v * 512])),
      edges_ns: Object.fromEntries([127,128,255,256,383,384,510,511].map(i => [i, duration])),
    };
    summary.sha256[name] = hash(files[name]);
  }
  for (const [k,[first,last]] of Object.entries(intervals)) {
    summary.latency_rankings[k] = Object.entries(delays).map(([name, n]) => ({
      name, delta_ns: n * (last - first + 1), latency_fraction: n / 1e9, mean_delta_ns: n,
    }));
  }
  files.reference = {
    ...common, header: { precision: 'w4a8', schedule: 'paired', norm_policy: 'stream', data_Bps: 52000000 },
    steps: files.baseline.steps.map(r => ({ ...r, dma_segments: 2, host_ddr_read_bytes: 196608, nodes: [2,1,1,1].map((frames,i) => ({
      request_bytes: frames * 52, reply_bytes: frames * 52, cpu_busy_ns: i ? 0 : r.cpu_busy_ns,
      uart_busy_ns: i ? 0 : r.uart_busy_ns, dma_busy_ns: i ? 0 : r.dma_busy_ns,
    })) })),
    end: { positions: 512, ttft_ns: 5e9, sim_time_ns: 512e9 },
  };
  point.elapsed_ns.fill(1e9);
  point.result_sha256 = hash(files.reference);
  files.experiment = { ...flags, nodes: 4, norm_policy: 'stream', mode: 'timing', precision: 'w4a8', schedule: 'paired',
    only_named_parameter_changes: true, service_ratio: [5,4], baseline_summary_sha256: old, parameters,
    image_sha256: item.image_sha256, reference_sha256: point.result_sha256, firmware_sha256: hash(fw),
    engine_sha256: sha('synthetic engine'), tool_sha256: sha('synthetic driver') };
  summary.experiment_sha256 = hash(files.experiment);
  files.summary = summary;
  const write = (name, value) => writeFileSync(join(root, name + '.json'), JSON.stringify(value));
  for (const [name, data] of Object.entries(files)) write(name, data);
  const { index, groups } = timing.verify(), group = groups.get(key);
  const verify = (pin = hash(summary), row = group) => inDirectory(root, dir =>
    verifyBoardSensitivity(dir, pin, item, row));
  return { ...source, key, item, files, index, groups, group, verify, write, hash, root };
}
