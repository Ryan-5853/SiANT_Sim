import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { decoderFixture } from './reference-fixture.mjs';

export function designFixture(t) {
  const f = decoderFixture(t);
  const directory = f.directory + '/design';
  const index = { kind: 'decoder-design-v1', schema_version: 1, measured_hardware: false,
    prompt_ids: [2,5,7,7,7], max_new_tokens: 4, baseline: 'w8-n4-row',
    revision: f.manifest.model.revision, results: [] };
  const values = [
    ['w8-n4-row', 'scale', 'row-sharded', 100000000],
    ['w8-n4-pipe', 'scale', 'pipeline', 80000000],
    ['w4-n4-pipe', 'precision', 'pipeline', 70000000],
  ];
  for (const [key, group, schedule, step] of values) {
    const dir = directory + '/' + key + '/run/';
    mkdirSync(dir, { recursive: true });
    const hash = name => createHash('sha256').update(readFileSync(dir + name + '.json')).digest('hex');
    const emit = (name, data) => writeFileSync(dir + name + '.json', JSON.stringify(data));
    const { manifest, summary, validation, reference } = structuredClone({
      manifest: f.manifest, summary: f.summary, validation: f.validation, reference: f.reference,
    });
    const precision = group === 'scale' ? 'w8a8' : 'w4a8';
    const windows_per_node = schedule === 'pipeline' ? 2 : 1;
    const generated_ids = [7,7,7,group === 'scale' ? 7 : 3];
    const input_ids = [...index.prompt_ids, ...generated_ids.slice(0, -1)];
    manifest.model.precision = precision;
    Object.assign(manifest.experiment, { id: key, precision, schedule, windows_per_node,
      prompt_ids: index.prompt_ids, max_new_tokens: 4, norm_policy: 'stream', sampling: 'greedy' });
    manifest.hardware = { node_count: 4, mcu: { clock_hz: 520000000, axi_pool_bytes: 262144,
      dtcm_pool_bytes: 98304 }, command: { baud: 3000000 }, data: { bandwidth_Bps: 64000000 },
      control: { bandwidth_Bps: 100000000 }, ddr: { bandwidth_Bps: 320000000 } };
    const positions = input_ids.map((input_id, position) => ({
      input_id, position, phase: position < 5 ? 'prefill' : 'decode', past_after: position + 1,
      start_ns: step * position, end_ns: step * (position + 1), host_start_ns: step * (position + 1) - 1000,
    }));
    const nodes = Array.from({ length: 4 }, (_, node) => ({ node, peak_axi_bytes: 120000,
      peak_dtcm_bytes: 45000, cpu_busy_ns: step, dma_busy_ns: step * 2 }));
    Object.assign(summary, { id: key, precision, input_ids, generated_ids, positions, past: 8, schedule,
      windows_per_node, window_count: 8, window_bytes: 65536, tile_rows: 128, sim_time_ns: step * 8,
      ttft_ns: step * 5, token_times_ns: [5,6,7,8].map(i => i * step), tokens_per_second: 1e9 / step,
      nodes, cpu_busy_ns: step * 4, dma_busy_ns: step * 8, ddr_busy_ns: step,
      ddr_utilization: .125, control_busy_ns: step * 2, control_utilization: .25, window_occupancy_fraction: .15 });
    Object.assign(validation, { id: key, precision, steps: positions.map(p => ({
      ...p, layers: validation.steps[0].layers, max_abs_error: null,
    })) });
    emit('manifest', manifest);
    emit('summary', summary);
    emit('validation-summary', validation);
    Object.assign(reference, { id: key, precision, prompt_ids: index.prompt_ids, max_new_tokens: 4,
      input_ids, generated_ids, elements: reference.elements * 2, manifest_sha256: hash('manifest'),
      summary_sha256: hash('summary'), validation_summary_sha256: hash('validation-summary'),
      positions: positions.map(({ position, input_id }) => {
        const winner = { id: generated_ids[position - 4] ?? 7, margin: 1.5 };
        return { ...reference.positions[0], position, input_id, greedy: winner, reference_greedy: winner };
      }),
    });
    emit('reference-check', reference);
    index.results.push({ key, group, manifest_sha256: hash('manifest'), summary_sha256: hash('summary'),
      reference_check_sha256: hash('reference-check'), ledger_sha256: 'a'.repeat(64) });
  }
  function write() {
    writeFileSync(directory + '/design.json', JSON.stringify(index));
    return directory;
  }
  return { directory: write(), index, write };
}
