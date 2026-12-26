import { writeFileSync } from 'node:fs';
import { fixture } from './report-fixture.mjs';

export function modelFixture(t, mode = 'full') {
  const { directory, manifest } = fixture(t, mode);
  const checked = mode !== 'timing';
  const precision = 'w8a8';
  const common = { id: 'fixture', repetition: 1, precision, numeric_checked: checked,
    numeric_valid: checked ? true : null };
  manifest.model = { id: 'tiny-zero', context: 16, layers: 2, hidden_size: 32, heads: 4, kv_heads: 2,
    head_dim: 8, precision, vocab_size: 64, image_bytes: 8192 };
  manifest.experiment = { workload: 'tiny-zero', id: common.id, mode, precision, trace: false, repetitions: 1 };
  const input = [2, 5, 7, 7];
  const positions = input.map((input_id, i) => ({ input_id, phase: i < 3 ? 'prefill' : 'decode', position: i,
    past_after: i + 1, start_ns: i * 50000000, end_ns: (i + 1) * 50000000,
    host_start_ns: (i + 1) * 50000000 - 1100 }));
  const summary = { ...common, mode, status: 'OK', node_count: 4, schedule: 'row-sharded',
    sim_time_ns: 200000000, input_ids: input, positions, generated_ids: checked ? [7,7] : [],
    replayed_ids: checked ? [] : [7,7], past: 4, kv_block: 2, kv_capacity_bytes: 4096, kv_read_bytes: 2560,
    kv_write_bytes: 1024, host_ddr_read_bytes: 1024, host_read_ns: 4400, host_sample_ns: 0,
    stop_reason: 'max_new_tokens', token_times_ns: [150000000, 200000000], ttft_ns: 150000000,
    tokens_per_second: 20, logits: ['private-vector'] };
  const validation = { ...common, schema_version: '0.1', reference: 'Tiny dense causal FP64 with binary32 Q8/Q4 scales',
    atol: 1e-4, rtol: 1e-3, first_mismatch: null, max_abs_error: checked ? 5e-7 : null,
    steps: positions.map(p => ({ ...p, max_abs_error: 5e-7, logits: ['private-vector'],
      layers: checked ? [0,1].map(layer => ({ layer, max_abs_error: 3e-7, valid: true,
        producer_batch: 10 * (p.position + 1) + layer, q: ['private-vector'] })) : [] })) };
  function write() {
    for (const [name, value] of Object.entries({ manifest, summary, 'validation-summary': validation })) {
      writeFileSync(`${directory}/${name}.json`, JSON.stringify(value));
    }
    return directory;
  }
  return { directory: write(), manifest, summary, validation, write };
}
