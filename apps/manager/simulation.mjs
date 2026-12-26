import { basename, dirname } from 'node:path';
import { check, object, nonnegative, fraction, fields, readJSON, hasEntry, inDirectory } from './report-files.mjs';
import { compare } from './comparison.mjs';

const common = ['rows', 'macs', 'instructions', 'gemv_calls', 'request_frames', 'response_frames',
  'data_read_bytes', 'data_write_bytes', 'ddr_read_bytes', 'ddr_write_bytes',
  'cpu_busy_ns', 'dma_busy_ns', 'overlap_ns', 'wait_ns'];

function summary(manifest, result) {
  const { experiment, hardware, source, units } = manifest;
  check(manifest.schema_version === '0.1' && object(experiment) && object(hardware), 'manifest');
  check(source?.measured_hardware === false &&
    ['command', 'cpu', 'data', 'control', 'ddr'].every(key => source[key] === 'synthetic'), 'source');
  check(units?.time === 'ns' && units.storage === 'B', 'units');
  const { mode, id, status } = result;
  check(typeof id === 'string' && /^[\p{L}\p{N}_-][\p{L}\p{N}_. -]{0,95}$/u.test(id) && id === experiment.id, 'id');
  check(typeof status === 'string' && /^[A-Z][A-Z0-9_]{0,47}$/.test(status), 'status');
  check(['functional', 'timing', 'full'].includes(mode) && mode === experiment.mode && mode === manifest.mode, 'mode');
  check(['fill32', 'gemv-2x3', 'gemv-4096-w8a8'].includes(experiment.workload), 'workload');
  check(result.schedule == null || (['serial', 'pipeline'].includes(result.schedule) &&
    result.schedule === experiment.schedule), 'schedule');
  const count = hardware.node_count;
  check([1, 2, 4, 8].includes(count) && (result.node_count == null || count === result.node_count), 'node_count');
  const seen = new Set();
  const nodes = result.nodes ?? [];
  check(Array.isArray(nodes) && nodes.length <= count, 'nodes');
  const byNode = nodes.map(row => {
    check(object(row) && nonnegative(row.node) && row.node < count && !seen.has(row.node), 'node');
    seen.add(row.node);
    return {
      node: row.node,
      ...fields(row, [...common, 'first_row', 'end_ns', 'compute_busy_ns', 'dma_queue_ns',
        'uart_busy_ns', 'longest_dma_ns', 'peak_axi_bytes', 'peak_dtcm_bytes']),
      ...fields(row, ['cpu_utilization', 'dma_utilization', 'overlap_fraction'], fraction),
    };
  });
  const numeric = fields(result, ['numeric_checked', 'numeric_valid'], value => typeof value === 'boolean');
  const checked = mode === 'timing' ? false : numeric.numeric_checked;

  // Only scalar counters for the simulator's final repetition and per-node
  // summaries cross the API. No raw vectors, command frames, build or paths.
  return {
    available: true, source: 'siant-sim', measured_hardware: false,
    id, workload: experiment.workload, mode, status, schedule: result.schedule ?? null,
    node_count: count, nodes: byNode.sort((a, b) => a.node - b.node),
    numeric_checked: checked, numeric_valid: checked ? numeric.numeric_valid : null,
    ...fields(result, [...common, 'repetition', 'sim_time_ns', 'columns', 'tile_rows', 'failed_batch',
      'failed_index', 'request_bytes', 'response_bytes', 'command_bytes', 'control_bytes',
      'ddr_busy_ns', 'ddr_wait_ns', 'control_busy_ns', 'control_wait_ns',
      'window_count', 'window_bytes', 'windows_per_node']),
    ...fields(result, ['control_utilization', 'ddr_utilization', 'overlap_fraction',
      'window_occupancy_fraction'], fraction),
    ...fields(result, ['macs_per_second', 'ddr_Bps'], value => Number.isFinite(value) && value >= 0),
  };
}

function readRun(dir) {
  const manifest = readJSON(dir, 'manifest.json', 256 * 1024);
  const result = readJSON(dir, 'result.json', 16 * 1024 * 1024);
  return { manifest, report: summary(manifest, result) };
}

export function openSimulation(path) {
  const runs = new Map();
  let index = { available: false };
  if (path !== undefined) {
    check(typeof path === 'string' && path.trim(), 'directory');
    const file = basename(path) === 'comparison.json';
    index = inDirectory(file ? dirname(path) : path, dir => {
      if (file || hasEntry(dir, 'comparison.json')) return compare(dir, readRun, runs);
      return readRun(dir).report;
    });
  }
  return { index, runs };
}

export const loadSimulation = path => openSimulation(path).index;
