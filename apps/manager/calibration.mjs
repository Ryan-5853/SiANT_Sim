import { createHash } from 'node:crypto';
import { basename, dirname } from 'node:path';
import { isDeepStrictEqual as same } from 'node:util';
import { check, inDirectory, nonnegative, object, parseObject, readBytes, readJSON, readText } from './report-files.mjs';
import { externalProfile } from './cost-profile.mjs';
import { linkAmbiguity } from './calibration-links.mjs';

const u32 = 0xffffffff;
const links = ['control', 'data', 'ddr'];
const header = 'id,group,split,unit,observed,predicted,error,count,bytes,change,arithmetic_base_cycles,axi_bytes,dtcm_bytes';
const features = header.split(',').slice(7);
const identifier = s => typeof s === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(s);
const digest = s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s);
const bounded = (v, lo = 1, hi = u32) => nonnegative(v) && v >= lo && v <= hi;
const rowMax = 12000;
const splits = ['train', 'holdout'];
const operationKey = row => 'op-' + row.op + '-' + row.fmt;

// Match the simulator's ceil rounding before summing. x * ns or x * ppm
// can exceed 2^53 even for an otherwise ordinary holdout point.
function scale(x, rate, divisor = 1000000) {
  const d = BigInt(divisor);
  const result = Number((BigInt(x) * BigInt(rate) + d - 1n) / d);
  check(nonnegative(result), 'calibration.range');
  return result;
}

function predict(columns, key, profile, rates) {
  const [n, bytes, change, base, axi, dtcm] = columns.map(text => {
    check(text === '' || /^(0|[1-9]\d{0,9})$/.test(text), 'samples.feature');
    return text === '' ? null : Number(text);
  });
  if (key === 'dispatch') {
    check(bounded(n, 1, 16) && [bytes, change, base, axi, dtcm].every(x => x === null), 'samples.dispatch');
    return n * profile.dispatch_cycles;
  }
  if (key === 'axi' || key === 'dtcm' || links.includes(key)) {
    check(bounded(bytes, 1, 2 ** 28) && [n, base, axi, dtcm].every(x => x === null), 'samples.bytes');
    if (!links.includes(key)) {
      check(change === null, 'samples.change');
      return scale(bytes, profile[key + '_cycles_per_byte_ppm']);
    }
    check(change === 0 || change === 1, 'samples.change');
    const link = rates[key];
    return link.setup_ns + change * link.turnaround_ns + scale(bytes, 1e9, link.bandwidth_Bps);
  }
  check([n, bytes, change].every(x => x === null) && bounded(base) && bounded(axi, 0, 2 ** 24) &&
    bounded(dtcm, 0, 2 ** 24) && axi + dtcm > 0, 'samples.operation');
  const factor = profile.ops.find(op => operationKey(op) === key);
  const bus = scale(axi, profile.axi_cycles_per_byte_ppm) + scale(dtcm, profile.dtcm_cycles_per_byte_ppm);
  return profile.dispatch_cycles + factor.extra_cycles + Math.max(bus, scale(base, factor.scale_ppm));
}

// The optional original is an explicit local input, never a path from the
// calibration report. Bind both digest and content to the same bounded read.
function readObservations(path, raw) {
  let bytes;
  try {
    if (typeof path !== 'string' || !path.trim()) throw new Error();
    bytes = inDirectory(dirname(path), dir => readBytes(dir, basename(path), 8 * 1024 * 1024));
  } catch {
    throw new Error('--calibration-observations 需指定不超过 8 MiB 的可读取本地 JSON 文件');
  }
  check(createHash('sha256').update(bytes).digest('hex') === raw.observations_sha256,
    'observations.sha256，原始观测摘要与校准报告不符');
  let doc;
  try {
    const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
    doc = parseObject(text, 'observations', { integersOnly: true });
  } catch {
    throw new Error('原始观测 JSON 无效，请检查 UTF-8、重复字段和整数格式');
  }
  const { samples, conditions, ...source } = doc;
  const printable = s => s === s.trim() && !/[\p{C}\p{Z}]/u.test(s.replaceAll(' ', ''));
  check(same(source, { schema_version: 1, kind: 'siant-observations-v1', id: raw.id, source: raw.source,
    measured_hardware: raw.measured_hardware, provenance: raw.provenance }) && printable(raw.provenance),
  'observations.source，原始观测来源与校准报告不符');
  // Compare the original labels before the view suppresses free-form paths.
  check(same(conditions, raw.conditions) && Object.keys(conditions).length === 5 &&
    ['board', 'compiler', 'cache', 'firmware'].every(key => printable(conditions[key])),
  'observations.conditions，原始观测条件与校准报告不符');
  check(Array.isArray(samples) && samples.length > 0 && samples.length <= rowMax, 'observations.count');
  const byId = new Map();
  for (const row of samples) {
    check(object(row) && identifier(row.id) && !byId.has(row.id), 'observations.id，原始观测编号无效或重复');
    byId.set(row.id, row);
  }
  return byId;
}

function checkSamples(text, profile, rates, groups, observations) {
  // fit.py emits a strict ASCII subset: these fields never contain quotes,
  // commas or newlines. Reject a second header, blank lines and extra rows.
  const lines = text.slice(0, -1).split('\n', rowMax + 2);
  check(lines.length <= rowMax + 1 && lines.shift() === header && text.endsWith('\n') &&
    !/[^\x21-\x7E\n]/.test(text), 'samples.csv');
  const ids = new Set();
  for (const line of lines) {
    check(line.length <= 256, 'samples.row');
    const [id, key, split, unit, actual, prediction, residual, ...columns] = line.split(',');
    const group = groups.get(key);
    check(identifier(id) && !ids.has(id) && group && splits.includes(split) && group.unit === unit &&
      columns.length === 6, 'samples.id');
    ids.add(id);
    const point = columns.join(',');
    check(!group.points.has(point) || group.points.get(point) === split, 'samples.overlap');
    group.points.set(point, split);
    const observed = Number(actual);
    const predicted = predict(columns, key, profile, rates);
    const error = predicted - observed;
    check(String(observed) === actual && bounded(observed, 1, unit === 'ns' ? 1e13 : u32) &&
      nonnegative(predicted) && String(predicted) === prediction && String(error) === residual, 'samples.prediction');
    if (observations) {
      // fit.py sorts the CSV by group, split and ID. The original JSON may
      // use a different order. Empty columns represent absent features.
      const row = observations.get(id);
      check(row && row.group === key && row.split === split && row.unit === unit && row.observed === observed,
        'observations.sample，样本编号、分组、拆分、单位或观测值与样本表不符');
      const inputs = columns.filter(value => value !== '');
      check(Object.keys(row).length === 5 + inputs.length &&
        features.every((name, i) => columns[i] === '' ? !Object.hasOwn(row, name) : row[name] === Number(columns[i])),
      'observations.features，样本输入字段或数值与样本表不符');
    }
    const sample = { observed, predicted, error };
    if (group.unit === 'ns') {
      sample.bytes = Number(columns[1]);
      sample.change = Number(columns[2]);
    }
    group[split].push(sample);
  }
  if (observations) check(observations.size === ids.size, 'observations.count，原始观测与样本表行数不符');
  return ids.size;
}

function metrics(declared, rows, split) {
  const count = rows.length;
  check(object(declared) && declared.count === count && (split === 'train' ? count >= 3 && count <= 512 : count > 0),
    'calibration.count');
  const sorted = rows.map(row => Math.abs(row.error)).sort((a,b) => a - b);
  const exactSum = xs => Number(xs.reduce((s, x) => s + BigInt(x), 0n));
  const stats = {
    count, mae: exactSum(sorted) / count, max_abs: sorted.at(-1), p95_abs: sorted[Math.ceil(count * 95 / 100) - 1],
    bias: exactSum(rows.map(row => row.error)) / count,
    mape: rows.reduce((sum, row) => sum + Math.abs(row.error) / row.observed, 0) / count,
  };
  for (const field of ['mae', 'max_abs', 'p95_abs', 'bias', 'mape']) {
    // Python's compensated float sums can differ slightly from JS when
    // averaging ratios. All integral counters are checked exactly.
    const tol = field === 'mape' ? Math.abs(stats.mape) * count * Number.EPSILON :
      ['bias', 'mae'].includes(field) ? Math.abs(stats[field]) * Number.EPSILON : 0;
    check(Number.isFinite(declared[field]) && Math.abs(declared[field] - stats[field]) <= tol,
      'calibration.' + field);
  }
  return stats;
}

function conditionsOf(raw, measured) {
  check(object(raw) && bounded(raw.clock_hz, 1, 550000000), 'calibration.clock');
  const result = { clock_hz: raw.clock_hz };
  for (const key of ['board', 'compiler', 'cache', 'firmware']) {
    const label = raw[key];
    check(typeof label === 'string' && label.length <= 128 && label.trim().length > 0 &&
      (!measured || key !== 'firmware' || digest(label)), 'calibration.conditions');
    // Preserve simple descriptive labels. Do not echo tool paths, source
    // locations, logs, notes or unstructured provenance from the archive.
    result[key] = /^[\p{L}\p{N}_.+(), #%-]+$/u.test(label) ? label : null;
  }
  return result;
}

export function readCalibration(dir, observationPath) {
  const digests = new Map();
  const raw = readJSON(dir, 'calibration.json', 256 * 1024);
  const profile = readJSON(dir, 'profile.json', 64 * 1024, digests);
  const csv = readText(dir, 'samples.csv', 4 * 1024 * 1024, digests);
  const measured = raw.source === 'measured';
  check(raw.schema_version === 1 && raw.kind === 'siant-calibration-v1' &&
    (measured || raw.source === 'synthetic') && raw.measured_hardware === measured &&
    identifier(raw.id) && raw.id === profile.id && profile.source === (measured ? 'fitted' : 'synthetic') &&
    typeof raw.provenance === 'string' && raw.provenance.trim() && raw.provenance.length <= 512 &&
    raw.provenance === profile.provenance, 'calibration.source');
  check(raw.profile_sha256 === digests.get('profile.json') && raw.samples_sha256 === digests.get('samples.csv') &&
    digest(raw.observations_sha256), 'calibration.sha256');
  const conditions = conditionsOf(raw.conditions, measured);
  const model = externalProfile(profile);
  check(profile.ops.length && profile.dispatch_cycles > 0 && object(raw.links), 'calibration.profile');
  const rates = {};
  for (const [name, row] of Object.entries(raw.links)) {
    check(links.includes(name) && object(row) && bounded(row.bandwidth_Bps) &&
      bounded(row.setup_ns, 0) && bounded(row.turnaround_ns, 0), 'calibration.links');
    rates[name] = { bandwidth_Bps: row.bandwidth_Bps, setup_ns: row.setup_ns, turnaround_ns: row.turnaround_ns };
  }
  const data = new Map();
  const keys = ['dispatch', 'axi', 'dtcm', ...profile.ops.map(operationKey), ...Object.keys(rates)];
  for (const key of keys) data.set(key, {
    unit: links.includes(key) ? 'ns' : 'cycles', train: [], holdout: [], points: new Map(),
  });
  check(Array.isArray(raw.groups) && raw.groups.length === data.size, 'calibration.groups');
  const observations = observationPath === undefined ? null : readObservations(observationPath, raw);
  const total = checkSamples(csv, profile, rates, data, observations);
  const counts = { total, train: 0, holdout: 0 };
  const groups = raw.groups.map(item => {
    const row = data.get(item?.key);
    check(row && item.unit === row.unit, 'calibration.unit');
    data.delete(item.key);
    const group = { key: item.key, unit: row.unit };
    for (const split of splits) {
      group[split] = metrics(item[split], row[split], split);
      counts[split] += group[split].count;
    }
    const worst = row.holdout.reduce((a, b) => Math.abs(a.error) >= Math.abs(b.error) ? a : b);
    if (row.unit === 'ns') group.link_ambiguity = linkAmbiguity(row.train, worst);
    const { observed, predicted, error } = worst;
    return { ...group, worst_holdout: { observed, predicted, error } };
  }).sort((a,b) => keys.indexOf(a.key) - keys.indexOf(b.key));
  // A measurement label describes the input observations only. Even when all
  // rows agree, this is not a board validation or an invocation of siant-sim.
  return {
    available: true, kind: 'calibration', source: 'siant-fit', id: raw.id, measured_hardware: false,
    sample_source: raw.source, observations_measured: measured, conditions,
    profile_sha256: raw.profile_sha256, samples_sha256: raw.samples_sha256,
    observations_sha256: raw.observations_sha256, observations_verified: observations !== null, samples_verified: true,
    counts, groups, links: rates, ...model,
  };
}
