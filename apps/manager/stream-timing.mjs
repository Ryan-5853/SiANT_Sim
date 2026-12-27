import { createHash } from 'node:crypto';
import { hasEntry, inChild, parseObject, readBytes } from './report-files.mjs';

// Lock the independently audited file only when its exact bytes are published.
// No environment or HTTP input can provide a trusted hash.
const comparisonSha256 = '4bb19551c3552e601a6f1d90fb9b2e3c1e4c6b79e9ed950592a55e9b1727493a';
const revision = 'f5277be95690e25094640a3f3a456d3558ae6075';
const archive = revision.slice(0, 7);
const models = ['canonical-w4a8','canonical-w8a8','canonical-f32'];
const speeds = [64000000, 52000000];
const schedules = ['pipeline','paired'];
const limit = 1024 * 1024;
const digest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const positive = n => Number.isSafeInteger(n) && n > 0;
const positions = rows => Array.isArray(rows) && rows.length === 512;

function check(condition, reason) {
  if (!condition) throw new Error('流式 Timing 对照核对失败（' + reason + '）');
}

function series(row, model) {
  check(row && row.image_sha256 === model.image_sha256 && digest(row.image_sha256) &&
    digest(row.request_sha256) && digest(row.reply_sha256) && digest(row.result_sha256) &&
    digest(row.comparison_sha256), '模型或报告摘要');
  const host = model.long.schedules.find(r => r.schedule === row.schedule);
  check(positions(row.input_ids) && row.input_ids.every((id, i) =>
    Number.isSafeInteger(id) && id >= 0 && id === model.long.steps[i].input_id), '输入 ID');
  check(positions(row.batches) && row.batches.every((n, i) =>
    positive(n) && n === host.batches[i]), '宿主 C 流式批次');
  const { schedule, data_Bps, request_sha256, reply_sha256, result_sha256, comparison_sha256, elapsed_ns } = row;
  check(positions(elapsed_ns) && elapsed_ns.every(positive), '逐位置时长');
  const sum = (a, b) => a + b;
  const ttft_ns = elapsed_ns.slice(0, 5).reduce(sum, 0);
  const tail = elapsed_ns.slice(5).reduce(sum, 0);
  check(positive(ttft_ns + tail), '总时长');
  return { schedule, data_Bps, request_sha256, reply_sha256, result_sha256, comparison_sha256,
    elapsed_ns, ttft_ns, sim_time_ns: ttft_ns + tail, steady_intervals: 507,
    steady_tokens_per_second: 507e9 / tail };
}

export function verifyStreamTiming(bytes, pin, cases, full) {
  check(digest(pin) && bytes.length <= limit && sha(bytes) === pin, 'comparison.json SHA-256');
  const data = parseObject(new TextDecoder('utf-8', { fatal: true }).decode(bytes), 'comparison.json');
  check(data.schema === 'siant-stream-timing-view-v1' && data.revision === revision &&
    data.full_sha256 === full && digest(full) && digest(data.timing_summary_sha256) &&
    data.hardware_verified === false && data.deployable === false && data.mode === 'timing' &&
    data.numeric === false && data.norm_policy === 'stream' && data.positions === 512, '归档与时序范围');
  check(Array.isArray(data.runs) && data.runs.length === 12, '对照数量');
  const scope = { archive, revision, base_archive: '0aaad35', schema: data.schema,
    view_sha256: pin, full_sha256: full, timing_summary_sha256: data.timing_summary_sha256,
    mode: 'timing', numeric: false, norm_policy: 'stream', positions: 512,
    simulated: true, hardware_verified: false, deployable: false };
  const groups = new Map();
  for (const key of models) {
    const item = cases.get(key);
    check(item?.long && positions(item.long.steps), '缺少宿主 C 长程记录');
    const runs = [];
    for (const rate of speeds) for (const schedule of schedules) {
      const source = data.runs.filter(r => r?.key === key && r.schedule === schedule && r.data_Bps === rate);
      check(source.length === 1, '缺少或重复调度与速率组合');
      const row = series(source[0], item);
      // Timing uses workload-only frames, not the earlier Host hashes that
      // include initialization. Only changing the link rate preserves them.
      const previous = runs.find(r => r.schedule === schedule);
      if (previous) check(previous.request_sha256 === row.request_sha256 &&
        previous.reply_sha256 === row.reply_sha256 && previous.comparison_sha256 === row.comparison_sha256 &&
        previous.result_sha256 !== row.result_sha256, '同调度跨速率帧与报告');
      runs.push(row);
    }
    check(runs[0].request_sha256 !== runs[1].request_sha256 && runs[0].reply_sha256 !== runs[1].reply_sha256,
      '跨调度帧');
    groups.set(key, { ...scope, key, image_sha256: item.image_sha256, runs });
  }
  const records = Object.fromEntries([...groups].map(([key, group]) => [key, {
    count: group.runs.length, sha256: sha(JSON.stringify(group)),
  }]));
  return { index: { ...scope, records }, groups };
}

export function loadStreamTiming(root, cases, full) {
  if (!hasEntry(root, archive)) return null;
  return inChild(root, archive, dir => {
    if (!hasEntry(dir, 'comparison.json')) return null;
    return verifyStreamTiming(readBytes(dir, 'comparison.json', limit), comparisonSha256, cases, full);
  });
}
