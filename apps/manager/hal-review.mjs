import { createHash } from 'node:crypto';
import { hasEntry, inChild, parseObject, readBytes } from './report-files.mjs';

// Only replace this digest after independent review of the exact published
// bytes. No path, environment variable or HTTP argument can add trust.
const reviewSha256 = 'fd61761189e89640a785849ca34ba0b3b509ddfb211a31bd886c1a894103e0be';
const revision = 'd9387a005d8565e5448cb9ccab3fb05f0cec44b8';
const archive = revision.slice(0, 7);
const digest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const limit = 8 * 1024 * 1024;

function check(condition, name) {
  if (!condition) throw new Error('HAL 分段索引核对失败（' + name + '）');
}

// Pure, separately testable verifier. Production always calls it through
// loadHalReview with the single local pin, after opening a bounded file.
export function verifyHalReview(bytes, pin, cases, full) {
  check(digest(pin) && bytes.length <= limit && createHash('sha256').update(bytes).digest('hex') === pin,
    'review.json SHA-256');
  const data = parseObject(new TextDecoder('utf-8', { fatal: true }).decode(bytes), 'review.json');
  check(data.schema === 'siant-hal-segments-review-v1' && data.revision === revision &&
    data.complete === true && data.hardware_verified === false && data.timed === false &&
    data.deployable === false && data.full_sha256 === full && digest(full), '归档与范围');
  check(Array.isArray(data.runs) && data.runs.length > 0 && data.runs.length <= 3072, '记录数');
  const scope = { archive, revision, base_archive: '0aaad35', review_sha256: pin, full_sha256: full,
    schema: data.schema, complete: true, simulated: true, hardware_verified: false, timed: false, deployable: false };
  const groups = new Map();
  for (const [key, item] of cases) if (item.long) {
    groups.set(key, { ...scope, key, image_sha256: item.image_sha256, runs: [] });
  }
  const seen = new Set(), methods = new Map();
  for (const row of data.runs) {
    const { key, schedule, rx, image_sha256, elf_sha256, kind, first, last, restore_frames,
      report_sha256, steps_sha256, restore_sha256, workload_batches, mcu_frames, mmio } = row;
    const group = groups.get(key);
    check(group && group.runs.length < 512 && image_sha256 === group.image_sha256 &&
      ['pipeline','paired'].includes(schedule) && [0,2].includes(rx), '模型与通路');
    const item = cases.get(key);
    const run = item.long.schedules.find(s => s.schedule === schedule);
    const short = item.short.schedules.find(s => s.schedule === schedule);
    check(digest(elf_sha256) && short.paths.find(p => p.id === 'hal-rx' + rx)?.elf_sha256 === elf_sha256 &&
      digest(report_sha256), 'HAL 映像与报告');
    const segment = kind === 'segment';
    check(Number.isInteger(first) && Number.isInteger(last) && first >= 0 && first <= last && last < 512 &&
      (segment ? last - first < 16 && digest(restore_sha256) :
        kind === 'continuous' && first === 0 && last === 511 && restore_sha256 === null), '位置与运行方式');
    // A legacy route may lack MMIO information throughout. Never infer it
    // from another segment, a continuous run, or the shared HAL ELF.
    const route = [key, schedule, rx, kind].join('/');
    check((mmio === undefined || ['hooks', 'pages', 'audit'].includes(mmio)) &&
      (!methods.has(route) || methods.get(route) === mmio), 'MMIO 外设访问方式');
    methods.set(route, mmio);
    const id = [route, first, last].join('/');
    check(!seen.has(id), '重复区间');
    seen.add(id);
    const hash = createHash('sha256');
    let batches = 0;
    for (let i = first; i <= last; i++) {
      hash.update(Buffer.from(item.long.steps[i].sha256, 'hex'));
      batches += run.batches[i];
    }
    check(hash.digest('hex') === steps_sha256 && workload_batches === batches &&
      restore_frames === 900 * Math.ceil(first / 128) && Number.isSafeInteger(mcu_frames) &&
      mcu_frames > 0 && mcu_frames <= batches, '逐位置读回与计数');
    // Never forward unrelated source fields (e.g. a future local path).
    group.runs.push({ schedule, rx, kind, first, last, elf_sha256, report_sha256, steps_sha256,
      restore_sha256, restore_frames, workload_batches, mcu_frames, ...(mmio === undefined ? {} : { mmio }) });
  }
  // The two HTTP requests can straddle a service restart. Bind the exact
  // per-model JSON returned by the manager to this index as well.
  const records = Object.fromEntries([...groups].map(([key, group]) => [key, {
    count: group.runs.length, sha256: createHash('sha256').update(JSON.stringify(group)).digest('hex'),
  }]));
  return { index: { ...scope, records }, groups };
}

export function loadHalReview(root, cases, full) {
  if (!hasEntry(root, archive)) return null;
  return inChild(root, archive, dir => {
    if (!hasEntry(dir, 'review.json')) return null;
    return verifyHalReview(readBytes(dir, 'review.json', limit), reviewSha256, cases, full);
  });
}
