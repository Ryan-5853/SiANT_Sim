import { isDeepStrictEqual } from 'node:util';
import { check, object, nonnegative, fraction, fields, readJSON, hasEntry, inChild } from './report-files.mjs';

const counts = [1, 2, 4, 8];
const schedules = ['serial', 'pipeline'];
const counters = [
  'node_count', 'window_count', 'windows_per_node', 'sim_time_ns', 'macs', 'gemv_calls',
  'command_bytes', 'control_bytes', 'request_frames', 'response_frames', 'ddr_read_bytes',
  'ddr_write_bytes', 'ddr_busy_ns', 'ddr_wait_ns', 'control_busy_ns', 'control_wait_ns',
  'cpu_busy_ns', 'dma_busy_ns', 'overlap_ns', 'wait_ns',
];
const ratios = ['ddr_utilization', 'cpu_utilization', 'dma_utilization', 'window_occupancy_fraction'];
const positive = n => Number.isFinite(n) && n > 0;
const agrees = (a, b) => Math.abs(a - b) <= 1e-10 * Math.max(1, Math.abs(b));

function readRow(item) {
  check(object(item) && schedules.includes(item.schedule) && counts.includes(item.node_count), 'comparison.results');
  const row = {
    ...fields(item, [...counters, 'window_budget_bytes', 'max_axi_bytes', 'max_dtcm_bytes']),
    ...fields(item, ratios, fraction),
    ...fields(item, ['speedup', 'parallel_efficiency'], positive),
  };
  const nodes = row.node_count;
  const time = row.sim_time_ns;
  const windows = item.schedule === 'pipeline' ? 2 : 1;
  check(!Object.values(row).includes(null) && time > 0 && row.macs === 4096 ** 2 &&
    row.windows_per_node === windows && row.window_count === Math.max(8, windows * nodes) &&
    row.window_budget_bytes === row.window_count * 65536, 'comparison.resources');
  check(row.ddr_busy_ns <= time && row.control_busy_ns <= time &&
    agrees(row.ddr_utilization, row.ddr_busy_ns / time) &&
    agrees(row.cpu_utilization, row.cpu_busy_ns / time / nodes) &&
    agrees(row.dma_utilization, row.dma_busy_ns / time / nodes), 'comparison.utilization');
  return { id: `${item.schedule}-${nodes}`, schedule: item.schedule, ...row };
}

function match(data, row, manifest, report) {
  check(report.id === row.id && report.mode === 'full' && report.status === 'OK' &&
    report.numeric_checked && report.numeric_valid && report.schedule === row.schedule &&
    report.workload === data.workload && report.nodes.length === row.node_count &&
    report.rows === 4096 && report.columns === 4096, 'comparison.run');
  check(isDeepStrictEqual(data.build, manifest.build), 'comparison.build');
  for (const [summaryKey, key] of [['ddr', 'ddr'], ['control', 'control'],
    ['data_per_node', 'data'], ['command_per_node', 'command']]) {
    check(isDeepStrictEqual(data[summaryKey], manifest.hardware[key]), 'comparison.hardware');
  }
  for (const key of [...counters, 'window_occupancy_fraction']) {
    check(row[key] === report[key], `comparison.${key}`);
  }
  check(row.window_budget_bytes === report.window_count * report.window_bytes &&
    report.nodes.every(n => nonnegative(n.peak_axi_bytes) && nonnegative(n.peak_dtcm_bytes)) &&
    row.max_axi_bytes === Math.max(...report.nodes.map(n => n.peak_axi_bytes)) &&
    row.max_dtcm_bytes === Math.max(...report.nodes.map(n => n.peak_dtcm_bytes)), 'comparison.memory');
}

export function compare(dir, readRun, runs) {
  const data = readJSON(dir, 'comparison.json', 256 * 1024);
  check(data.schema_version === 1 && data.measured_hardware === false &&
    data.workload === 'gemv-4096-w8a8' && object(data.build) && Array.isArray(data.results) &&
    data.results.length === 8, 'comparison');
  const input = data.results.map(readRow);
  const results = [];
  // The comparison can be copied alone. If a run is present, verify it
  // against both the measured counters and the shared synthetic profile.
  for (const schedule of schedules) {
    const baseline = input.find(x => x.schedule === schedule && x.node_count === 1);
    for (const count of counts) {
      const id = `${schedule}-${count}`;
      const row = input.find(x => x.id === id);
      check(row && baseline && agrees(row.speedup, baseline.sim_time_ns / row.sim_time_ns) &&
        agrees(row.parallel_efficiency, row.speedup / count), 'comparison.speedup');
      if (hasEntry(dir, id)) {
        const { manifest, report } = inChild(dir, id, child => inChild(child, 'run', readRun));
        match(data, row, manifest, report);
        runs.set(id, report);
      }
      results.push({ ...row, detail_available: runs.has(id) });
    }
  }
  function resource(key, keys) {
    check(object(data[key]), key);
    const values = fields(data[key], keys);
    check(!Object.values(values).includes(null) && (values.bandwidth_Bps ?? values.baud) > 0, key);
    return values;
  }
  return {
    available: true, kind: 'comparison', schema_version: 1, source: 'siant-sim', measured_hardware: false,
    workload: data.workload, results,
    ddr: resource('ddr', ['bandwidth_Bps', 'capacity_bytes', 'servers', 'setup_ns', 'turnaround_ns']),
    control: resource('control', ['bandwidth_Bps', 'servers', 'setup_ns', 'turnaround_ns']),
    data_per_node: resource('data_per_node', ['bandwidth_Bps', 'channels_per_node', 'setup_ns', 'turnaround_ns']),
    command_per_node: resource('command_per_node', ['baud', 'bits_per_byte', 'event_slots', 'max_records']),
  };
}
