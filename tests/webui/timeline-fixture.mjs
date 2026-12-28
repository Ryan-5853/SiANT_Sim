import { writeFileSync } from 'node:fs';
import { modelFixture } from './model-fixture.mjs';
import { decoderFixture } from './reference-fixture.mjs';
import { fixture } from './report-fixture.mjs';

export function rounds(t) {
  const { directory, manifest, result, write } = fixture(t);
  manifest.experiment.repetitions = 3;
  manifest.experiment.trace = true;
  const traceEvents = [];
  const records = [];
  for (const repetition of [1, 2, 3]) {
    const duration = 100000000 * repetition;
    const nodes = result.nodes.map(n => ({
      ...n, cpu_busy_ns: 20000000, dma_busy_ns: 30000000, wait_ns: 100,
      cpu_utilization: 20000000 / duration, dma_utilization: 30000000 / duration,
    }));
    records.push({ ...result, repetition, sim_time_ns: duration, nodes });
    for (const n of nodes) {
      for (const [resource, start_ns, end_ns, name] of [
        ['cpu', 1, 10000001, 'GEMV.I8'], ['cpu', 12000000, 22000000, 'GEMV.I8'],
        ['data', 0, 30000000, 'LOAD_ASYNC'], ['wait', 23000000, 23000100, 'WAIT'],
      ]) {
        traceEvents.push({
          ph: 'X', cat: resource === 'wait' ? 'wait' : 'service', name, ts: start_ns / 1000,
          dur: (end_ns - start_ns) / 1000, args: {
            resource, start_ns, end_ns, batch: 2, node: n.node, repetition, instruction: 0, reason: '',
            request_hex: 'private', token: 'private',
          },
        });
      }
    }
  }
  Object.assign(result, records.at(-1), { repetitions: records });
  const save = () => {
    writeFileSync(directory + '/trace.json', JSON.stringify({ traceEvents }));
    return write();
  };
  return { directory: save(), result, manifest, traceEvents, save };
}

export function startupTimeout(t, kind = 'tiny') {
  const f = kind === 'tiny' ? modelFixture(t) : kind === 'decoder' ? decoderFixture(t, 'timing') : fixture(t);
  const result = f.summary ?? f.result;
  Object.assign(f.manifest.experiment, { trace: true, repetitions: 1, timeout_ns: 200000, max_retries: 0 });
  const counts = { request_frames: 1, response_frames: 1, instructions: 1, request_bytes: 52, response_bytes: 52 };
  const tx = { ...counts, batch: 0, epoch: 0, seq: 0, endpoint: 0, status: 'TIMEOUT',
    start_ns: 0, end_ns: 200000, request_hex: 'private' };
  Object.assign(result, { ...counts, stage: 'probe', command_bytes: 104, repetition: 1, status: 'TIMEOUT',
    sim_time_ns: 200000, numeric_checked: false, numeric_valid: null, nodes: [
      { node: 0, cpu_busy_ns: 100, uart_busy_ns: 199900, dma_busy_ns: 0, wait_ns: 0, end_ns: 200000 },
    ] });
  if (f.summary) {
    Object.assign(result, { stop_reason: 'probe', past: 0, input_ids: [], positions: [], generated_ids: [],
      replayed_ids: [], token_times_ns: [], ttft_ns: null, tokens_per_second: null });
    Object.assign(f.validation, { numeric_checked: false, numeric_valid: null, steps: [] });
    if (kind === 'decoder') Object.assign(result, { startup: tx, batch_count: 0 });
  } else result.batches = [tx];
  const traceEvents = [
    ['request_start', 'uart_tx', 0, 173334], ['instruction_start', 'cpu', 173334, 173434],
    ['response_start', 'uart_rx', 173434, 200000],
  ].map(([name, resource, start_ns, end_ns]) => ({
    ph: 'X', cat: 'service', name, ts: start_ns / 1000, dur: (end_ns - start_ns) / 1000,
    args: { start_ns, end_ns, node: 0, batch: 0, repetition: 1, resource, attempt: 1, reason: '',
      instruction: resource === 'cpu' ? 0 : null, ...(resource === 'uart_rx' && { incomplete: true }) },
  }));
  function save() {
    const text = kind === 'decoder' ? 'do not open' : JSON.stringify({ traceEvents });
    writeFileSync(f.directory + '/trace.json', text);
    return f.write();
  }
  return { ...f, result, tx, traceEvents, save, directory: save() };
}
