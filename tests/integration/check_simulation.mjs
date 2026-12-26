// Exercise the actual CLI and the read-only simulation import as separate clients.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const simulator = resolve(process.argv[2]);
const load = path => JSON.parse(readFileSync(path, 'utf8'));

async function checkRun(sandbox, id, mode) {
  const experiments = join(root, 'configs', 'experiments');
  const ex = load(join(experiments, id + '.json'));
  const hw = load(resolve(experiments, ex.hardware));
  const name = id + '-' + mode;
  const simulation = join(sandbox, name);
  const hardware = name + '-hw.json';
  writeFileSync(join(sandbox, hardware), JSON.stringify(hw));
  writeFileSync(join(sandbox, name + '.json'), JSON.stringify({ ...ex, mode, hardware, trace: false }));
  execFileSync(simulator, ['--experiment', name + '.json', '--output', name],
    { cwd: sandbox, timeout: 30000 });
  const raw = load(join(simulation, 'result.json'));
  const service = createManager({ simulation, tickMs: 0 });
  try {
    const base = await service.start(0) + '/api/v1/';
    async function get(resource) {
      const response = await fetch(base + resource, { signal: AbortSignal.timeout(5000) });
      assert.equal(response.status, 200);
      return response.json();
    }
    const before = await get('snapshot');
    const data = await get('simulation');
    assert.equal(data.source, 'siant-sim');
    assert.equal(data.measured_hardware, false);
    assert.equal(data.available, true);
    assert.equal(data.workload, ex.workload);
    assert.equal(data.node_count, hw.node_count);
    assert.equal(data.numeric_checked, mode === 'full');
    assert.equal(data.numeric_valid, mode === 'full' ? true : null);
    for (const key of ['id', 'mode', 'status', 'sim_time_ns', 'ddr_read_bytes',
      'ddr_write_bytes', 'data_read_bytes', 'data_write_bytes', 'request_bytes',
      'response_bytes', 'command_bytes', 'macs']) {
      assert.equal(data[key], raw[key] ?? null, name + '.' + key);
    }
    assert.equal(data.nodes.length, raw.nodes?.length ?? 0);
    for (const [i, summary] of data.nodes.entries()) {
      for (const key of ['node', 'rows', 'first_row', 'cpu_busy_ns', 'dma_busy_ns',
        'cpu_utilization', 'dma_utilization', 'wait_ns', 'overlap_ns']) {
        assert.equal(summary[key], raw.nodes[i][key], name + ' node ' + i + '.' + key);
      }
    }
    const encoded = JSON.stringify(data);
    assert(!encoded.includes(sandbox));
    assert.doesNotMatch(encoded, /"(batches|output_hex|output_f32|partial_i32|request_hex|response_hex)"/);
    const after = await get('snapshot');
    assert.deepEqual(after.targets, before.targets);
    assert.deepEqual(after.jobs, before.jobs);
    assert.equal(service.router.adapter.history.length, 0);
    console.log(name, data.sim_time_ns, 'ns,', data.node_count, 'virtual node(s)');
  } finally {
    await service.stop();
  }
}

const scratch = mkdtempSync(join(tmpdir(), 'siant results '));
try {
  for (const id of ['p1-fill', 'p2-gemv', 'p3-w8a8']) {
    await checkRun(scratch, id, 'full');
  }
  await checkRun(scratch, 'p3-w8a8', 'timing');
} finally {
  rmSync(scratch, { recursive: true });
}
