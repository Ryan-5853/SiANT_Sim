import { isDeepStrictEqual } from 'node:util';
import { check, fields, inChild, nonnegative, object, readJSON } from './report-files.mjs';
import { readModel } from './model.mjs';

const groups = ['scale', 'schedule', 'window', 'transport', 'tile', 'precision', 'residency', 'clock', 'combined'];
const key = id => typeof id === 'string' && /^[a-z0-9-]{1,48}$/.test(id);
const sha = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const near = (actual, expected) => Number.isFinite(actual) &&
  Math.abs(actual - expected) <= 1e-9 * Math.max(1, expected);
const positive = n => nonnegative(n) && n > 0;
const limit = 128 * 1024;

function hardware(h, e) {
  const params = {
    clock_hz: h.mcu?.clock_hz, baud: h.command?.baud,
    ddr_Bps: h.ddr?.bandwidth_Bps, control_Bps: h.control?.bandwidth_Bps,
    data_Bps: h.data?.bandwidth_Bps, axi_bytes: h.mcu?.axi_pool_bytes, dtcm_bytes: h.mcu?.dtcm_pool_bytes,
  };
  check(Object.values(params).every(positive) && typeof e.norm_policy === 'string' &&
    /^[a-z][a-z0-9_-]{0,39}$/.test(e.norm_policy), 'design.hardware');
  return {
    ...params, norm_policy: e.norm_policy,
    ...fields({ data_setup_ns: h.data?.setup_ns, control_setup_ns: h.control?.setup_ns,
      ddr_setup_ns: h.ddr?.setup_ns, dispatch_cycles: h.cost?.dispatch_cycles },
    ['data_setup_ns', 'control_setup_ns', 'ddr_setup_ns', 'dispatch_cycles']),
  };
}

function loadRow(dir, summary, data, item, runs, extras) {
  const digests = new Map();
  const manifest = readJSON(dir, 'manifest.json', limit, digests);
  const experiment = manifest.experiment;
  check(object(experiment) && experiment.id === item.key && experiment.workload === 'decoder' &&
    experiment.mode === 'full' && experiment.sampling === 'greedy' &&
    isDeepStrictEqual(experiment.prompt_ids, data.prompt_ids) &&
    experiment.max_new_tokens === data.max_new_tokens && experiment.forced_ids?.length === 0 &&
    manifest.model?.revision === data.revision && manifest.model?.layers === 30, 'design.identity');
  const details = new Map();
  const { report: r } = readModel(dir, manifest, details, summary, digests, limit);
  for (const [name, field] of [
    ['manifest.json', 'manifest_sha256'], ['summary.json', 'summary_sha256'],
    ['reference-check.json', 'reference_check_sha256'],
  ]) check(sha(item[field]) && digests.get(name) === item[field], 'design.digest');
  check(r.status === 'OK' && r.validation.independent && r.numeric_checked && r.numeric_valid &&
    r.positions.length === 8 && r.generated_ids.length === 4 && r.past === 8 &&
    r.nodes.length === r.node_count && r.nodes.every(n => positive(n.peak_axi_bytes) && positive(n.peak_dtcm_bytes)) &&
    positive(r.sim_time_ns) && positive(r.ttft_ns) && positive(r.batch_count) &&
    positive(r.windows_per_node) && positive(r.window_bytes) && positive(r.window_count) &&
    positive(r.tile_rows) && positive(r.kv_block) &&
    r.window_occupancy_fraction != null, 'design.result');
  const nodeBudget = r.sim_time_ns * r.node_count;
  function utilization(counter) {
    const total = r.nodes.reduce((sum, row) => {
      check(nonnegative(row[counter]) && row[counter] <= r.sim_time_ns, 'design.node');
      return sum + row[counter];
    }, 0);
    check(nonnegative(total) && total === r[counter], 'design.total');
    return total / nodeBudget;
  }
  const cpu = utilization('cpu_busy_ns');
  const dma = utilization('dma_busy_ns');
  check(nonnegative(r.ddr_busy_ns) && near(r.ddr_utilization, r.ddr_busy_ns / r.sim_time_ns) &&
    nonnegative(r.control_busy_ns) && near(r.control_utilization, r.control_busy_ns / r.sim_time_ns),
  'design.shared');
  const params = hardware(manifest.hardware, experiment);
  const maxAxi = Math.max(...r.nodes.map(n => n.peak_axi_bytes));
  const maxDtcm = Math.max(...r.nodes.map(n => n.peak_dtcm_bytes));
  check(maxAxi <= params.axi_bytes && maxDtcm <= params.dtcm_bytes, 'design.memory');
  if (r.batches_sha256 != null) check(r.batches_sha256 === item.ledger_sha256, 'design.ledger');
  r.design_key = item.key;
  r.ledger_sha256 = item.ledger_sha256; // Declared digest. No access to the optional, large batch log.
  runs.set(item.key, r);
  for (const [path, detail] of details) extras.set(`runs/${item.key}/${path}`, detail);
  return {
    key: item.key, group: item.group, precision: r.precision, schedule: r.schedule, params,
    ...fields(r, ['node_count', 'windows_per_node', 'window_count', 'window_bytes', 'tile_rows', 'kv_block',
      'sim_time_ns', 'ttft_ns', 'batch_count', 'command_bytes', 'control_bytes',
      'weight_read_bytes', 'data_read_bytes', 'data_write_bytes', 'ddr_wait_ns', 'control_wait_ns']),
    cpu_utilization: cpu, dma_utilization: dma, ddr_utilization: r.ddr_utilization,
    control_utilization: r.control_utilization, window_occupancy_fraction: r.window_occupancy_fraction,
    overlap_fraction: r.overlap_fraction, max_axi_bytes: maxAxi, max_dtcm_bytes: maxDtcm,
    tokens_per_second: r.tokens_per_second, generated_ids: r.generated_ids, numeric_valid: true,
  };
}

export function design(dir, summary, runs, extras) {
  const data = readJSON(dir, 'design.json', limit);
  check(data.schema_version === 1 && data.kind === 'decoder-design-v1' && data.measured_hardware === false &&
    typeof data.revision === 'string' && /^[a-f0-9]{40}$/.test(data.revision) &&
    key(data.baseline) && Array.isArray(data.results) && data.results.length > 0 && data.results.length <= 64 &&
    Array.isArray(data.prompt_ids) && data.prompt_ids.length === 5 && data.max_new_tokens === 4, 'design');
  const results = data.results.map(item => {
    check(object(item) && key(item.key) && groups.includes(item.group) && !runs.has(item.key) &&
      sha(item.ledger_sha256), 'design.row');
    return inChild(dir, item.key, child =>
      inChild(child, 'run', run => loadRow(run, summary, data, item, runs, extras)));
  });
  const baseline = results.find(row => row.key === data.baseline);
  check(baseline, 'design.baseline');
  for (const row of results) {
    row.speedup = baseline.sim_time_ns / row.sim_time_ns;
    row.same_output = isDeepStrictEqual(row.generated_ids, baseline.generated_ids);
  }
  return {
    available: true, kind: 'design', source: 'siant-sim', measured_hardware: false,
    revision: data.revision, baseline: data.baseline, prompt_ids: data.prompt_ids,
    max_new_tokens: data.max_new_tokens, results,
  };
}
