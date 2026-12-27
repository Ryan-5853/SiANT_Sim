import { createHash } from 'node:crypto';
import { isDeepStrictEqual as same } from 'node:util';
import { hasEntry, inChild, parseObject, readBytes } from './report-files.mjs';

// Optional, immutable companion to the original failed native F32 comparison.
const doubleSha256 = '95d8d02c0994d8a6a0d2bceac1c853415a787a17ea44643a07e53783a8649447';
const config = '1d556eab73b69c7f11f64c557a2f9c6f440bd4c6b89bb2584a6b498c92603843';
const archive = 'd5-double-512', limit = 1024 * 1024;
const branches = ['ordered','uncached','cached'];
const offsets = { q: 0, q_rope: 576, heads: 1536, h: 2112, x: 2688 };
const hash = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const index = (i, n) => Number.isInteger(i) && i >= 0 && i < n;
const f32 = n => Number.isFinite(n) && Math.fround(n) === n;
const outside = (x, y) => Math.abs(x - y) > 0.0001 + 0.001 * Math.abs(y);

function check(ok, reason) {
  if (!ok) throw new Error('双精度诊断核对失败（' + reason + '）');
}

// Each comparison uses the same double logits and the exact top two F32 scores
// in the pinned native report. A winner bound is distinct from a top-two bound.
function ranks(doc, meta, name) {
  const rows = doc.ranks?.[name], total = doc[name];
  check(Array.isArray(rows) && rows.length === 508 &&
    ['selections','equal_top1','equal_top2','certified_winners','certified_pairs'].every(k => total?.[k] === 508),
    '选词数量');
  for (const [i, row] of rows.entries()) {
    const p = i + 4, ref = doc.ranks.ordered[i];
    const orig = name === 'ordered' ? meta.uncached.steps[p].ordered : meta[name].steps[p].native;
    check(row?.position === p && row.top1_match === true && row.top2_match === true &&
      row.winner === orig.top1 && row.runner_up === orig.top2 && row.winner === meta.generated_ids[i] &&
      ['winner','runner_up','third'].every(k => index(row[k], 49152) && row[k] === ref[k]) &&
      new Set([row.winner, row.runner_up, row.third]).size === 3 &&
      Array.isArray(row.scores) && row.scores.length === 3 && row.scores.every(Number.isFinite) &&
      same(row.scores, ref.scores), '位置、分数与选词');
    const [a,b,c] = row.scores, error = row.max_error;
    check(Array.isArray(row.max_values) && row.max_values.length === 2 && index(row.max_index, 49152) &&
      f32(row.max_values[0]) && Number.isFinite(row.max_values[1]) &&
      error === Math.abs(row.max_values[0] - row.max_values[1]), '最大 logits 误差');
    for (const [j, id] of [row.winner, row.runner_up, row.third].entries()) {
      if (id === row.max_index) check(row.max_values[1] === row.scores[j], '最大误差坐标');
      if (j === 2) continue;
      const score = Buffer.from(orig[j ? 'top2_f32le' : 'top1_f32le'], 'hex').readFloatLE();
      check(Math.abs(score - row.scores[j]) <= error &&
        (id !== row.max_index || score === row.max_values[0]), '前两名残差');
    }
    check(row.lead === a - b && row.second_lead === b - c && row.slack === row.lead - 2 * error &&
      row.pair_slack === Math.min(row.lead, row.second_lead) - 2 * error &&
      row.slack > 0 && row.pair_slack > 0, '首选与前两名余量');
  }
  const minimum = k => rows.reduce((a,b) => a[k] <= b[k] ? a : b);
  check(same(total.tightest, minimum('slack')) && same(total.weakest_pair, minimum('pair_slack')) &&
    same(total.max_logit_position, rows.reduce((a,b) => a.max_error >= b.max_error ? a : b)) &&
    Number.isFinite(total.max_logits) && total.max_logits >= total.max_logit_position.max_error,
    '余量极值');
  return { min_slack: total.tightest.slack, min_position: total.tightest.position,
    slack: rows.map(r => Number(r.slack.toFixed(6))) };
}

function coordinate(row, fields, cached, radius) {
  const { position: p, field, index: i, layer, offset, torch, numpy } = row ?? {};
  check(index(p, 512) && typeof field === 'string' && Object.hasOwn(fields, field) &&
    index(i, fields[field]), '超差坐标');
  if (field === 'logits') {
    check(layer === null && offset === 97920 + i && (!cached || p >= 4), '未返回或错位的 logits');
  } else {
    // K and V occupy interleaved 64-lane heads in each 3,264-value layer.
    const local = field === 'k' || field === 'v' ?
      1152 + Math.floor(i / 64) * 128 + (field === 'v' ? 64 : 0) + i % 64 : offsets[field] + i;
    check(index(layer, 30) && offset === 3264 * layer + local, '层内偏移');
  }
  check(Number.isFinite(torch) && Number.isFinite(numpy) && Math.abs(torch - numpy) <= radius, '双精度参考差异');
  return p * 147072 + offset;
}

function counts(doc, meta, name) {
  const part = doc[name], cached = name === 'cached', fields = meta.field_widths;
  const byField = Object.fromEntries(Object.keys(fields).map(k => [k, 0]));
  const byPosition = Array(512).fill(0), seen = new Set();
  check(part.compared === (cached ? 75104256 : 75300864) && Array.isArray(part.exceptions) &&
    part.exceptions.length === part.outside && part.outside > 0, '检查范围与超差数量');
  for (const row of part.exceptions) {
    const location = coordinate(row, fields, cached, doc.controls.max_absolute);
    check(!seen.has(location) && f32(row.value) && outside(row.value, row.torch) &&
      outside(row.value, row.numpy), '重复坐标或超差门槛');
    seen.add(location);
    byField[row.field]++;
    byPosition[row.position]++;
  }
  check(same(byField, part.outside_by_field) && byPosition.filter(Boolean).length === part.positions_outside,
    '超差字段与位置计数');
  if (name !== 'ordered') {
    // The companion cannot replace the original failure counts or score
    // logits for the four prompt positions omitted by cached generation.
    const old = meta[name];
    check(old.outside === part.original_exceptions?.outside && Array.isArray(part.disagreements) &&
      part.disagreements.length === old.outside, '原生报告的超差总数');
    const evidence = old.steps.map(s => ({ ...s.outside_by_field }));
    seen.clear();
    for (const row of part.disagreements) {
      const location = coordinate(row, fields, cached, doc.controls.max_absolute);
      check(!seen.has(location) && evidence[row.position][row.field] > 0 && f32(row.native) &&
        f32(row.ordered) && outside(row.native, row.ordered), '原生报告的超差分布');
      evidence[row.position][row.field]--;
      seen.add(location);
    }
  }
  return { compared: part.compared, outside: part.outside, by_position: byPosition };
}

export function verifyDoubleDiagnostic(bytes, meta, nativeSha, pin = doubleSha256) {
  check(hash(pin) && bytes.length <= limit && createHash('sha256').update(bytes).digest('hex') === pin,
    'double.json SHA-256');
  const doc = parseObject(new TextDecoder('utf-8', { fatal: true }).decode(bytes), 'double.json');
  check(doc.schema === 'siant-double-diagnostic-v1' && doc.diagnostic_only === true &&
    doc.measured_hardware === false && doc.original_numeric_valid === false && meta.numeric_valid === false &&
    ['deployable','hardware_verified','timed','numeric_valid'].every(k => !(k in doc) || doc[k] === false) &&
    doc.cpu_threads === 1 && doc.atol === meta.atol && doc.rtol === meta.rtol &&
    doc.input_history === 'fixed_original_greedy' && doc.reference === 'unconverted_bf16_to_torch_double' &&
    doc.crosscheck === 'converted_f32_to_numpy_double' &&
    doc.agreement === 'same_outside_masks_distance_signs_and_bound_conclusions', '诊断范围');
  check(hash(nativeSha) && doc.original_sha256 === nativeSha && doc.firmware_sha256 === meta.firmware_sha256 &&
    same(doc.images, { config, converted: meta.image_sha256, weights: meta.weights_sha256 }) &&
    same(doc.libraries, { numpy: meta.numpy, torch: meta.torch, transformers: meta.transformers }) &&
    typeof meta.numpy === 'string', '原生、固件、权重与库版本');
  const c = doc.controls;
  check(c?.elements === 75300864 && Number.isFinite(c.max_absolute) && c.max_absolute >= 0 &&
    c.max_absolute <= 1e-9 && index(c.worst_position, 512) && hash(c.numpy_sha256) && hash(c.torch_sha256) &&
    doc.ranks && Object.keys(doc.ranks).length === branches.length, '双精度参考');
  const view = { schema: doc.schema, report_sha256: pin, original_sha256: nativeSha, diagnostic_only: true,
    original_numeric_valid: false, measured_hardware: false };
  for (const name of branches) {
    view[name] = { ...ranks(doc, meta, name), ...counts(doc, meta, name) };
  }
  return view;
}

export function readDoubleDiagnostic(root) {
  if (!hasEntry(root, archive)) return null;
  return inChild(root, archive, dir => hasEntry(dir, 'double.json') ? readBytes(dir, 'double.json', limit) : null);
}
