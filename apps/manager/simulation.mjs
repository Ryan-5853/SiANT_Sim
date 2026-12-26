import { openSync, closeSync, constants, fstatSync, readSync, realpathSync } from 'node:fs';
import { resolve } from 'node:path';

const { O_RDONLY, O_DIRECTORY, O_NOFOLLOW, O_NONBLOCK } = constants;
const object = item => item && typeof item === 'object' && !Array.isArray(item);
const nonnegative = value => Number.isSafeInteger(value) && value >= 0;
const fraction = value => Number.isFinite(value) && value >= 0 && value <= 1;

function check(valid, field) {
  if (!valid) throw new Error(`仿真结果无效（${field}）`);
}

// JSON.parse accepts duplicate keys and keeps only the last. Check for those
// (including escaped spellings), excessive nesting and non-finite numbers.
function parse(text, name) {
  // Bound nesting before allocating the object graph in JSON.parse.
  const stack = [];
  const tokens = /"(?:[^"\\]|\\.)*"(\s*:)?|[\[\]{}]|-?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?/gu;
  for (const [token, key] of text.matchAll(tokens)) {
    if (key) {
      const field = JSON.parse(token.slice(0, -key.length));
      const keys = stack.at(-1);
      check(!keys.has(field) && keys.size < 512, name);
      keys.add(field);
    } else if (token === '{' || token === '[') {
      check(stack.length < 32, name);
      stack.push(token === '{' ? new Set() : null);
    } else if (token === '}' || token === ']') stack.pop();
    else if (token[0] !== '"') check(Number.isFinite(Number(token)), name);
  }
  const value = JSON.parse(text);
  check(object(value), name);
  return value;
}

// The CLI selects a trusted local directory once. Pin its descriptor while
// opening the two literal names on Linux. Never follow report links, named
// pipes, manifest references or a filename received from the HTTP client.
function readJSON(dir, name, limit) {
  let fd;
  try {
    fd = openSync(`/proc/self/fd/${dir}/${name}`, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    const stat = fstatSync(fd);
    check(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= limit, name);
    const data = Buffer.alloc(stat.size + 1);
    let size = 0;
    while (size < data.length) {
      const count = readSync(fd, data, size, data.length - size);
      if (!count) break;
      size += count;
    }
    check(size === stat.size, name);
    return parse(new TextDecoder('utf-8', { fatal: true }).decode(data.subarray(0, size)), name);
  } catch {
    throw new Error(`仿真结果无效，检查 ${name} 的文件类型、大小、UTF-8 与 JSON 格式`);
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

function fields(record, keys, accepts = nonnegative) {
  return Object.fromEntries(keys.map(key => {
    const value = record[key] ?? null;
    check(value === null || accepts(value), key);
    return [key, value];
  }));
}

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

export function loadSimulation(directory) {
  if (directory === undefined) return { available: false };
  check(typeof directory === 'string' && directory.trim(), 'directory');
  let dir;
  try {
    const path = resolve(directory);
    check(realpathSync(path) === path, 'directory');
    dir = openSync(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
  } catch {
    throw new Error('仿真结果目录无效，请指定可读取且不含符号链接的本地目录');
  }
  try {
    return summary(readJSON(dir, 'manifest.json', 256 * 1024), readJSON(dir, 'result.json', 16 * 1024 * 1024));
  } finally {
    closeSync(dir);
  }
}
