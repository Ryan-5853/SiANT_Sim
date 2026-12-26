import { writeFileSync } from 'node:fs';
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
