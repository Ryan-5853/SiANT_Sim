import { basename, dirname } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { timelines } from './timeline.mjs';
import { check, object, nonnegative, fraction, fields, readJSON, hasEntry, inDirectory } from './report-files.mjs';
import { compare } from './comparison.mjs';
import { isModel, readModel } from './model.mjs';
import { design } from './design.mjs';
import { readCalibration } from './calibration.mjs';
import { costModel } from './cost-profile.mjs';

const common = ['rows', 'macs', 'instructions', 'gemv_calls', 'request_frames', 'response_frames',
  'data_read_bytes', 'data_write_bytes', 'ddr_read_bytes', 'ddr_write_bytes',
  'cpu_busy_ns', 'dma_busy_ns', 'overlap_ns', 'wait_ns'];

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
    available: true, source: 'siant-sim', measured_hardware: false, ...costs,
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

export function openSimulation(path) {
  const runs = new Map();
  const extras = new Map();
  let index = { available: false };
  if (path !== undefined) {
    check(typeof path === 'string' && path.trim(), 'directory');
    const file = ['comparison.json', 'design.json', 'calibration.json'].includes(basename(path)) ? basename(path) : null;
    index = inDirectory(file ? dirname(path) : path, dir => {
      if (file === 'calibration.json' || (!file && hasEntry(dir, 'calibration.json'))) return readCalibration(dir);
      if (file === 'design.json' || (!file && hasEntry(dir, 'design.json'))) return design(dir, summary, runs, extras);
      if (file || hasEntry(dir, 'comparison.json')) return compare(dir, child => readRun(child, extras, true), runs);
      return readRun(dir, extras).report;
    });
  }
  return { index, runs, extras };
}

export const loadSimulation = path => openSimulation(path).index;
