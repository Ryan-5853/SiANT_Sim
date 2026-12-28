import { mkdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { fixture } from './report-fixture.mjs';

export function sweep(t, details = true, ddrWait = 50000) {
  const { directory, manifest, result } = fixture(t);
  unlinkSync(directory + '/manifest.json');
  unlinkSync(directory + '/result.json');
  const data = {
    schema_version: 1, measured_hardware: false, build: { revision: 'test-fixture' },
    workload: 'gemv-4096-w8a8', results: [],
    ddr: { bandwidth_Bps: 320000000, capacity_bytes: 1073741824, servers: 1, setup_ns: 200, turnaround_ns: 100 },
    control: { bandwidth_Bps: 100000000, servers: 1, setup_ns: 1000, turnaround_ns: 0 },
    data_per_node: { bandwidth_Bps: 64000000, channels_per_node: 1, setup_ns: 2000, turnaround_ns: 500 },
    command_per_node: { baud: 3000000, bits_per_byte: 10, event_slots: 8, max_records: 16 },
  };
  for (const schedule of ['serial', 'pipeline']) {
    for (const node_count of [1, 2, 4, 8]) {
      const id = `${schedule}-${node_count}`;
      const pipeline = schedule === 'pipeline';
      const time = (pipeline ? 640000000 : 800000000) / node_count;
      const windows = pipeline && node_count === 8 ? 16 : 8;
      const row = {
        node_count, schedule, sim_time_ns: time, speedup: node_count, parallel_efficiency: 1,
        windows_per_node: pipeline ? 2 : 1, window_count: windows, window_budget_bytes: windows * 65536,
        macs: 4096 ** 2, gemv_calls: 256, command_bytes: 1000, control_bytes: 5000,
        request_frames: 500, response_frames: 500, ddr_read_bytes: 16826400, ddr_write_bytes: 16384,
        ddr_busy_ns: 60000000, ddr_wait_ns: ddrWait, control_busy_ns: 5600, control_wait_ns: 0,
        cpu_busy_ns: time * node_count / 4, dma_busy_ns: time * node_count / 2, overlap_ns: 0,
        wait_ns: 0, window_occupancy_fraction: 0.5, max_axi_bytes: 65536, max_dtcm_bytes: 4096,
        ddr_utilization: 60000000 / time, cpu_utilization: 0.25, dma_utilization: 0.5,
      };
      data.results.push(row);
      if (!details) continue;
      const run = `${directory}/${id}/run`;
      mkdirSync(run, { recursive: true });
      const hardware = { node_count, ddr: data.ddr, control: data.control, data: data.data_per_node,
        command: data.command_per_node };
      writeFileSync(run + '/manifest.json', JSON.stringify({
        ...manifest, hardware, build: data.build, experiment: { ...manifest.experiment, id, schedule },
      }));
      const nodes = Array.from({ length: node_count }, (_, node) => ({
        node, first_row: (4096 / node_count) * node, rows: 4096 / node_count,
        peak_axi_bytes: 65536, peak_dtcm_bytes: 4096, cpu_utilization: 0.25, dma_utilization: 0.5,
      }));
      writeFileSync(run + '/result.json', JSON.stringify({ ...result, ...row, id, nodes, window_bytes: 65536 }));
    }
  }
  const write = () => {
    writeFileSync(directory + '/comparison.json', JSON.stringify(data));
    return directory;
  };
  return { directory: write(), data, write };
}
