import { basename, dirname } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { startupFailure, timelines } from './timeline.mjs';
import { check, object, nonnegative, fraction, fields, readJSON, hasEntry, inDirectory } from './report-files.mjs';
import { compare } from './comparison.mjs';
import { isModel, readModel } from './model.mjs';
import { design } from './design.mjs';
import { readCalibration } from './calibration.mjs';
import { costModel } from './cost-profile.mjs';
import { qwenModel, qwenSingle, qwenSuite } from './qwen.mjs';

const common = ['rows', 'macs', 'instructions', 'gemv_calls', 'request_frames', 'response_frames',
  'data_read_bytes', 'data_write_bytes', 'ddr_read_bytes', 'ddr_write_bytes',
  'cpu_busy_ns', 'dma_busy_ns', 'overlap_ns', 'wait_ns'];

const causes = ['cpu', 'wait', 'dma', 'frame_serial', 'ddr_contention',
  'port_busy', 'window_not_ready', 'barrier', 'idle'];
const metric = n => Number.isFinite(n) && n >= 0;
const close = (a, b) => Math.abs(a - b) <= 1e-11 * Math.max(1, Math.abs(b));

function primary(row, expected) {
  if (row.primary_ns == null) return null;
  const values = row.primary_ns;
  check(object(values) && Object.keys(values).length === causes.length &&
    causes.every(k => nonnegative(values[k])) && nonnegative(expected) &&
    causes.reduce((n, k) => n + values[k], 0) === expected, 'primary_ns');
  return fields(values, causes);
}

// Exclusive primary times sum to simulated node-time. Resource busy times
// overlap and must never be added to, or substituted for, this partition.
function accounting(hardware, result, nodes) {
  const elapsed = result.sim_time_ns;
  const count = hardware.node_count;
  const primary_ns = primary(result, nonnegative(elapsed) ? elapsed * count : null);
  if (primary_ns || nodes.some(n => n.primary_ns)) {
    check(primary_ns && nodes.length === count && nodes.every(n => n.primary_ns) &&
      causes.every(k => nodes.reduce((n, row) => n + row.primary_ns[k], 0) === primary_ns[k]),
    'primary_ns.nodes');
  }
  const dispatch = hardware.host?.dispatch_ns ?? null;
  check(dispatch === null || (nonnegative(dispatch) && dispatch <= 1000000000), 'host.dispatch_ns');
  const counters = {
    primary_ns, dispatch_ns: dispatch,
    ...fields(result, ['host_dispatches', 'host_dispatch_busy_ns', 'host_dispatch_wait_ns',
      'longest_window_ns', 'effective_macs', 'executed_macs', 'weight_read_bytes', 'distinct_weight_bytes']),
    ...fields(result, ['host_dispatch_utilization'], fraction),
    ...fields(result, ['effective_macs_per_second', 'cpu_busy_max_over_mean', 'weight_read_factor'], metric),
  };
  const { host_dispatches: starts, host_dispatch_busy_ns: busy, host_dispatch_utilization: usage,
    longest_window_ns: longest, effective_macs: effective, effective_macs_per_second: rate } = counters;
  if (longest != null && nodes.length === count && nodes.every(n => n.longest_window_ns != null)) {
    check(longest === Math.max(...nodes.map(n => n.longest_window_ns)), 'longest_window_ns');
  }
  if (busy != null) {
    check(nonnegative(elapsed) && busy <= elapsed, 'host_dispatch_busy_ns');
    if (usage != null && elapsed) check(close(usage, busy / elapsed), 'host_dispatch_utilization');
    if (starts != null && dispatch != null) {
      const charge = BigInt(starts) * BigInt(dispatch);
      // One started dispatch can be truncated at the run's deadline.
      check(BigInt(busy) <= charge && (result.status === 'OK' ? BigInt(busy) === charge :
        BigInt(busy) + BigInt(dispatch) >= charge), 'host_dispatches');
    }
  }
  if (rate != null && effective != null && elapsed > 0) {
    check(close(rate, effective * 1e9 / elapsed), 'effective_macs_per_second');
  }
  return counters;
}

function summary(manifest, result) {
  const { experiment, hardware, units } = manifest;
  check(manifest.schema_version === '0.1' && object(experiment) && object(hardware), 'manifest');
  const costs = costModel(manifest);
  check(units?.time === 'ns' && units.storage === 'B', 'units');
  const { mode, id, status } = result;
  check(typeof id === 'string' && /^[\p{L}\p{N}_-][\p{L}\p{N}_. -]{0,95}$/u.test(id) && id === experiment.id, 'id');
  check(typeof status === 'string' && /^[A-Z][A-Z0-9_]{0,47}$/.test(status), 'status');
  check(['functional', 'timing', 'full'].includes(mode) && mode === experiment.mode && mode === manifest.mode, 'mode');
  const model = isModel(manifest);
  check(model || ['fill32', 'gemv-2x3', 'gemv-4096-w8a8'].includes(experiment.workload), 'workload');
  if (model) {
    const schedule = result.schedule;
    const multi = ['pipeline', 'batched', 'paired'].includes(schedule);
    if (schedule === 'paired') {
      check([2, 4].includes(hardware.node_count) && result.windows_per_node === 2 &&
        experiment.windows_per_node === 2, 'paired.windows_per_node');
    }
    check((multi || ['row-sharded', 'serial'].includes(schedule)) &&
      schedule === (experiment.schedule ?? 'row-sharded'), 'schedule');
    const n = result.windows_per_node;
    // Original Tiny and decoder summaries had no schedule / window policy
    // in their experiment. Those only used the single-window row scheduler.
    if (experiment.schedule != null || experiment.windows_per_node != null || n != null) {
      check((n === 1 || (multi && n === 2)) &&
        n === (experiment.windows_per_node ?? (multi ? 2 : 1)), 'windows_per_node');
    }
  } else {
    check(result.schedule == null || (['serial', 'pipeline'].includes(result.schedule) &&
      result.schedule === experiment.schedule), 'schedule');
  }
  const count = hardware.node_count;
  check([1, 2, 4, 8].includes(count) && (result.node_count == null || count === result.node_count), 'node_count');
  const seen = new Set();
  const nodes = result.nodes ?? [];
  check(Array.isArray(nodes) && nodes.length <= count, 'nodes');
  const byNode = nodes.map(row => {
    check(object(row) && nonnegative(row.node) && row.node < count && !seen.has(row.node), 'node');
    seen.add(row.node);
    return {
      node: row.node, primary_ns: primary(row, result.sim_time_ns),
      ...fields(row, [...common, 'first_row', 'end_ns', 'compute_busy_ns', 'dma_queue_ns',
        'uart_busy_ns', 'longest_dma_ns', 'peak_axi_bytes', 'peak_dtcm_bytes', 'longest_window_ns',
        'axi_high_water_bytes', 'axi_valid_bytes', 'axi_gap_bytes', 'dtcm_high_water_bytes', 'dtcm_valid_bytes']),
      ...fields(row, ['cpu_utilization', 'dma_utilization', 'overlap_fraction'], fraction),
    };
  });
  const numeric = fields(result, ['numeric_checked', 'numeric_valid'], value => typeof value === 'boolean');
  const checked = mode === 'timing' ? false : numeric.numeric_checked;

  // Only scalar counters for the simulator's final repetition and per-node
  // summaries cross the API. No raw vectors, command frames, build or paths.
  return {
    available: true, source: 'siant-sim', measured_hardware: false, ...costs,
    ...accounting(hardware, result, byNode),
    ...startupFailure(experiment, result, model),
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

function readRun(dir, extras, comparison = false) {
  const digests = new Map();
  const manifest = readJSON(dir, 'manifest.json', 256 * 1024, digests);
  if (!comparison && qwenModel(manifest)) return { manifest, report: qwenSingle(dir, manifest, digests) };
  if (!comparison && isModel(manifest)) return readModel(dir, manifest, extras, summary, digests);
  const { repetitions, ...latest } = readJSON(dir, 'result.json', 16 * 1024 * 1024);
  const records = repetitions ?? [latest];
  check(Array.isArray(records) && records.length > 0 && records.length <= 64 &&
    (!comparison || records.length === 1) && isDeepStrictEqual(latest, records.at(-1)), 'repetitions');
  const reports = records.map((record, i) => {
    check(object(record) && (repetitions == null || record.repetition === i + 1), 'repetition');
    return summary(manifest, record);
  });
  const tracks = timelines(dir, manifest, records, reports);
  const report = { ...reports.at(-1) };
  if (tracks.at(-1)) extras.set(comparison ? `runs/${report.id}/timeline` : 'timeline', tracks.at(-1));
  if (repetitions) {
    report.rounds = reports.map((r, i) => {
      const path = `rounds/${r.repetition}`;
      extras.set(path, r);
      if (tracks[i]) extras.set(path + '/timeline', tracks[i]);
      return {
        repetition: r.repetition, status: r.status, sim_time_ns: r.sim_time_ns,
        numeric_checked: r.numeric_checked, numeric_valid: r.numeric_valid,
      };
    });
  }
  return { manifest, report };
}

export function openSimulation(path, calibrationObservations) {
  const requireFit = '--calibration-observations 仅可配合 --simulation 指定校准目录或 calibration.json';
  if (calibrationObservations !== undefined && path === undefined) throw new Error(requireFit);
  const runs = new Map();
  const extras = new Map();
  let index = { available: false };
  if (path !== undefined) {
    check(typeof path === 'string' && path.trim(), 'directory');
    const file = ['comparison.json', 'design.json', 'calibration.json', 'result.json'].includes(basename(path))
      ? basename(path) : null;
    index = inDirectory(file ? dirname(path) : path, dir => {
      if (file === 'calibration.json' || (!file && hasEntry(dir, 'calibration.json'))) {
        return readCalibration(dir, calibrationObservations);
      }
      if (calibrationObservations !== undefined) throw new Error(requireFit);
      if (file === 'result.json') {
        const hashes = new Map();
        const manifest = readJSON(dir, 'manifest.json', 64 * 1024, hashes);
        if (!qwenModel(manifest)) throw new Error('仿真结果目录无效，请指定标准仿真的结果目录');
        return qwenSingle(dir, manifest, hashes);
      }
      if (file === 'design.json' || (!file && hasEntry(dir, 'design.json'))) return design(dir, summary, runs, extras);
      if (file === 'comparison.json' || (!file && hasEntry(dir, 'comparison.json'))) {
        return compare(dir, child => readRun(child, extras, true), runs);
      }
      if (!file && hasEntry(dir, 'w8a8-tile')) return qwenSuite(dir);
      return readRun(dir, extras).report;
    });
  }
  return { index, runs, extras };
}

export const loadSimulation = (path, calibrationObservations) => openSimulation(path, calibrationObservations).index;
