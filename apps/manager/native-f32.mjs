import { createHash } from 'node:crypto';
import { isDeepStrictEqual as same } from 'node:util';
import { hasEntry, inChild, parseObject, readBytes } from './report-files.mjs';
import { readDoubleDiagnostic, verifyDoubleDiagnostic } from './double-diagnostic.mjs';

// Only the independently reviewed original bytes may be registered here.
const nativeSha256 = '3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85';
const archive = 'd5-native-512';
const key = 'canonical-f32';
const revision = '93efa2f097d58c2a74874c7e644dbc9b0cee75a2';
const limit = 2 * 1024 * 1024;
const fields = { h: 576, heads: 576, k: 192, logits: 49152, q: 576, q_rope: 576, v: 192, x: 576 };
const width = name => fields[name] * (name === 'logits' ? 1 : 30);
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const digest = s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s);
const count = (v, max) => Number.isSafeInteger(v) && v >= 0 && v <= max;
const vector = (v, n) => Array.isArray(v) && v.length === n;
const f32 = x => Number.isFinite(x) && Math.fround(x) === x;
const sum = rows => rows.reduce((a, b) => a + b, 0);

function check(condition, reason) {
  if (!condition) throw new Error('原生 F32 对照核对失败（' + reason + '）');
}

function rank(row, reference) {
  const score = hex => {
    check(typeof hex === 'string' && /^[a-f0-9]{8}$/.test(hex), '分数编码');
    return Buffer.from(hex, 'hex').readFloatLE();
  };
  const a = score(row?.top1_f32le), b = score(row.top2_f32le);
  check(count(row.top1, 49151) && count(row.top2, 49151) && row.top1 !== row.top2 &&
    Number.isFinite(a) && Number.isFinite(b) && row.gap === a - b &&
    (a > b || (a === b && row.top1 < row.top2)), '候选与分差');
  if (reference) check(['top1','top2','top1_f32le','top2_f32le'].every(k => row[k] === reference[k]),
    '有序分数与宿主 C');
}

function point(value, row, failure) {
  const { field, layer, index, ordered, native } = value ?? {};
  check(value?.position === row.position && typeof field === 'string' && Object.hasOwn(row.outside_by_field, field) &&
    count(index, fields[field] - 1) && (field === 'logits' ? layer === null :
      count(layer, 29) && count(value.layer_producer_batch, Number.MAX_SAFE_INTEGER)), '误差位置');
  if (['q','q_rope','k','v','heads'].includes(field)) {
    check(value.head === Math.floor(index / 64) && value.lane === index % 64, '头与通道');
  }
  const error = Math.abs(ordered - native), allowed = 0.0001 + 0.001 * Math.abs(ordered);
  check(f32(ordered) && f32(native) && value.absolute_error === error && value.allowed === allowed &&
    value.ratio === error / allowed && (!failure || error > allowed) &&
    (error <= allowed || row.outside_by_field[field] > 0), '逐值门槛');
}

function totals(rows) {
  return { elements: sum(rows.map(r => r.elements)), outside: sum(rows.map(r => r.outside)),
    logits_outside: sum(rows.map(r => r.outside_by_field.logits ?? 0)),
    positions_outside: rows.filter(r => r.outside).length };
}

function audit(group, ids, cached, reference) {
  const rows = group?.steps;
  check(vector(rows, ids.length) && digest(group.native_sha256) && digest(group.ordered_sha256) &&
    digest(group.selection_logits_sha256), '位置数与读回摘要');
  for (const [i, r] of rows.entries()) {
    const omit = cached && i < 4;
    const names = Object.keys(fields).filter(k => !omit || k !== 'logits');
    const counts = r?.outside_by_field;
    check(r?.position === i && r.input_id === ids[i] && digest(r.native_sha256) && digest(r.ordered_sha256) &&
      r.elements === (omit ? 97920 : 147072) && counts && Object.keys(counts).length === names.length &&
      names.every(k => count(counts[k], width(k))) && sum(Object.values(counts)) === r.outside &&
      count(r.differing_binary32, r.elements) && r.outside <= r.differing_binary32, '输入与逐位置计数');
    rank(r.ordered, reference?.steps[i]);
    if (omit) check(r.native === null, '缓存调用前四位置不返回 logits');
    else rank(r.native);
    if (r.outside) point(r.first, r, true);
    else check(r.first === null, '无超差时的首差');
    point(r.worst, r, !!r.outside);
    point(r.max_abs, r, false);
    check((r.worst.ratio > 1) === !!r.outside && r.worst.ratio >= r.max_abs.ratio &&
      r.max_abs.absolute_error >= r.worst.absolute_error &&
      (!r.first || r.worst.ratio >= r.first.ratio && r.max_abs.absolute_error >= r.first.absolute_error), '超差与最大误差');
  }
  const summary = totals(rows);
  const maximum = (k, v) => rows.map(r => r[k]).reduce((a, b) => a[v] >= b[v] ? a : b);
  check(Object.entries(summary).every(([k, v]) => group[k] === v) &&
    group.numeric_valid === false && summary.outside > 0 &&
    vector(group.outside_by_layer, 30) && group.outside_by_layer.every(n => count(n, summary.outside)) &&
    sum(group.outside_by_layer) + summary.logits_outside === summary.outside &&
    same(group.first, rows.find(r => r.first)?.first) && same(group.max_abs, maximum('max_abs', 'absolute_error')) &&
    same(group.worst, maximum('worst', 'ratio')), '汇总与极值');
  for (const name of Object.keys(fields)) {
    const selected = rows.filter(r => name in r.outside_by_field);
    const field = group.fields?.[name];
    check(field?.elements === selected.length * width(name) &&
      field.outside === sum(selected.map(r => r.outside_by_field[name])), '字段计数');
  }
  const scored = rows.filter(r => r.native), selected = rows.slice(4);
  const matching = list => list.filter(r => r.ordered.top1 === r.native.top1).length;
  check(group.scored_positions === scored.length && group.top1_equal === matching(scored) &&
    group.selections === selected.length && group.selection_matches === matching(selected) &&
    group.selection_matches === selected.length, '首选与实际选词');
  if (!reference) return summary;
  for (const name of ['native','ordered']) {
    const best = selected.reduce((a, b) => a[name].gap <= b[name].gap ? a : b);
    check(same(group['min_' + name + '_gap'], { position: best.position, ...best[name] }), '最小分差');
  }
  check(same(group.blocks, [0,128,256,384].map(start => ({
    start, end: start + 127, ...totals(rows.slice(start, start + 128)),
  }))), '分块计数');
  // Send scalar columns and only one diagnostic coordinate per failing
  // position. No vectors, paths or complete framework reports leave Node.
  const worst = {};
  for (const r of rows) if (r.outside) {
    const { field, layer, index, ordered, native, ratio } = r.worst;
    worst[r.position] = { field, layer, index, ordered, native, ratio };
  }
  return { ...summary, selection_matches: group.selection_matches, selections: group.selections,
    top1_equal: group.top1_equal, scored_positions: group.scored_positions,
    native_sha256: group.native_sha256, ordered_sha256: group.ordered_sha256,
    first_position: group.first.position, worst_position: group.worst.position, worst,
    by_position: {
      outside: rows.map(r => r.outside), differing_binary32: rows.map(r => r.differing_binary32),
      logits_outside: rows.map(r => r.outside_by_field.logits ?? null),
      top1: rows.map(r => r.native?.top1 ?? null), top1_f32le: rows.map(r => r.native?.top1_f32le ?? null),
    } };
}

export function verifyNativeLong(bytes, pin, item, full, fullSha256, companion = null) {
  check(digest(pin) && bytes.length <= limit && sha(bytes) === pin, 'comparison.json SHA-256');
  const data = parseObject(new TextDecoder('utf-8', { fatal: true }).decode(bytes), 'comparison.json');
  const { uncached, cached, input_ids, generated_ids, common_outside_by_position: common } = data;
  const source = data.validation?.['53155b3/greedy/canonical-f32/full'];
  check(data.schema === 'siant-d5-native-long-1' && data.revision === revision && data.reference === 'ordered-binary32' &&
    data.diagnostic_only === true && data.measured_hardware === false && data.numeric_valid === false &&
    ['deployable','hardware_verified','timed'].every(k => !(k in data) || data[k] === false) &&
    data.cpu_threads === 1 && data.dtype === 'float32' && data.attention === 'eager' &&
    data.atol === 0.0001 && data.rtol === 0.001 && same(data.field_widths, fields) &&
    data.torch === '2.8.0+cpu' && data.transformers === '4.52.4', '版本、范围与门槛');
  check(item?.key === key && digest(fullSha256) && data.image_sha256 === item.image_sha256 &&
    data.firmware_sha256 === item.long.checkpoints_sha256 && digest(data.weights_sha256) &&
    source?.positions === 512 && digest(source.raw_sha256) && source.raw_sha256 === full.validation_sha256 &&
    digest(source.reference_sha256) && source.reference_sha256 === full.reference_sha256 &&
    item.long.schedules.every(r =>
      data.archive_sha256?.['dc076eb/long/canonical-f32-' + r.schedule + '.json'] === r.report_sha256),
    'Full、模型与宿主 C 摘要');
  check(same(data.uncached_shape, { inputs: [512], logits: 512, use_cache: false }) &&
    same(data.cached_shape, { prefill: 5, single_steps: 507, use_cache: true, logits: 508, missing_logits: [0,1,2,3] }) &&
    vector(input_ids, 512) && same(input_ids, item.long.steps.map(r => r.input_id)) &&
    vector(generated_ids, 508) && same(generated_ids, item.long.generated_ids) &&
    same(input_ids.slice(0, 5), [504,3575,282,4649,314]) && same(input_ids.slice(5), generated_ids.slice(0, -1)) &&
    vector(common, 512), '调用形状与生成序列');
  const controls = [];
  for (const threads of [1, 2]) {
    const control = data['control_' + threads];
    check(control?.cpu_threads === threads && same(control.input_ids, [504,3575,282,4649,314,7042,30]) &&
      control.ordered_sha256 === data.control_1.ordered_sha256, '固定前缀对照');
    const counts = audit(control, control.input_ids, false);
    check(counts.outside === (threads === 1 ? 23 : 20), '七位置超差');
    controls.push({ cpu_threads: threads, outside: counts.outside, elements: counts.elements });
  }
  const runs = [audit(uncached, input_ids, false, item.long), audit(cached, input_ids, true, item.long)];
  for (const [i, n] of common.entries()) {
    const a = uncached.steps[i], b = cached.steps[i];
    const overlap = sum(Object.entries(b.outside_by_field).map(([name, value]) => Math.min(a.outside_by_field[name], value)));
    check(count(n, overlap) && same(a.ordered, b.ordered) &&
      (i < 4 || (a.ordered_sha256 === b.ordered_sha256 && a.ordered.top1 === generated_ids[i - 4])),
      '共同超差与有序位置');
  }
  const scope = { key, archive, schema: data.schema, base_archive: '0aaad35', report_sha256: pin,
    full_sha256: fullSha256, image_sha256: data.image_sha256, firmware_sha256: data.firmware_sha256,
    diagnostic_only: true, numeric_valid: false, measured_hardware: false, hardware_verified: false,
    timed: false, deployable: false, positions: 512, cpu_threads: 1 };
  const diagnostic = companion && verifyDoubleDiagnostic(companion, data, pin);
  if (diagnostic) scope.double_sha256 = diagnostic.report_sha256;
  const group = { ...scope, reference: data.reference, transformers: data.transformers, torch: data.torch,
    atol: data.atol, rtol: data.rtol, fixed_prefix: controls,
    common_outside_by_position: common, uncached: runs[0], cached: runs[1] };
  if (diagnostic) group.double = diagnostic;
  return { index: { ...scope, sha256: sha(JSON.stringify(group)) }, group };
}

export function loadNativeLong(root, item, full, fullSha256) {
  const companion = readDoubleDiagnostic(root);
  const result = hasEntry(root, archive) && inChild(root, archive, dir => {
    if (!hasEntry(dir, 'comparison.json')) return null;
    return verifyNativeLong(readBytes(dir, 'comparison.json', limit), nativeSha256, item, full, fullSha256, companion);
  });
  check(!companion || result, '双精度诊断缺少原生对照');
  return result || null;
}
