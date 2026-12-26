import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export function fixture(t, mode = 'full') {
  const base = fileURLToPath(new URL('./test-results/', import.meta.url));
  mkdirSync(base, { recursive: true });
  const directory = mkdtempSync(base + 'report-');
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const manifest = {
    schema_version: '0.1', mode,
    source: { measured_hardware: false, cpu: 'synthetic', command: 'synthetic',
      control: 'synthetic', data: 'synthetic', ddr: 'synthetic' },
    units: { storage: 'B', time: 'ns' },
    experiment: { id: 'fixture', mode, workload: 'gemv-4096-w8a8', schedule: 'pipeline' },
    hardware: { node_count: 4 },
  };
  const result = {
    id: 'fixture', mode, status: 'OK', schedule: 'pipeline', node_count: 4, rows: 4096, columns: 4096,
    sim_time_ns: 100000000, command_bytes: 0, numeric_valid: true, numeric_checked: true,
    nodes: Array.from({ length: 4 }, (_, node) => ({
      node, rows: 1024, first_row: node * 1024, cpu_utilization: 0.22, dma_utilization: 0.51,
      cpu_busy_ns: 22000000, dma_busy_ns: 51000000, wait_ns: 20000000, overlap_ns: 12000000,
    })),
  };
  const write = () => {
    writeFileSync(directory + '/manifest.json', JSON.stringify(manifest));
    writeFileSync(directory + '/result.json', JSON.stringify(result));
    return directory;
  };
  return { directory: write(), manifest, result, write };
}
