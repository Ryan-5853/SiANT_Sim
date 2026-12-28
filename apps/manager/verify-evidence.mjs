// Offline packaging check. No server, journal, WebSocket or npm dependencies.
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { openFeedback } from './feedback.mjs';
import { openHostArchive } from './host-archive.mjs';
import { identity, slots } from './steady-records.mjs';

const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const complete = row => row?.positions === 512 && row.generated === 508;
const simulated = row => row.simulated === true && row.hardware_verified === false &&
  row.deployable === false && row.timed === false;
function requireEvidence(ok, message) {
  if (!ok) throw new Error(message);
}

// Count already authenticated data. The readers own the byte, mapping,
// per-step and receipt checks. This release also requires the exact grid
// and both linked whole sessions. A segment must never stand in for one.
export function deliveryCounts({ index, segments }, { rows, info }) {
  const review = index.hal_review;
  requireEvidence(review && simulated(review) && info.expected_matched === true && index.host_archive === info &&
    info.hal_review_sha256 === review.review_sha256, 'Host 与 HAL 联合核对缺失或范围不符');
  const paths = new Set();
  const whole = [];
  let parts = 0;
  for (const [key, group] of segments) for (const row of group.runs) {
    if (row.kind === 'continuous') whole.push({ key, row });
    else {
      requireEvidence(row.kind === 'segment', 'HAL 记录类型不符');
      paths.add([key, row.schedule, row.rx].join('/'));
      parts++;
    }
  }
  requireEvidence(segments.size === 6 && paths.size === 24, 'HAL 独立段未覆盖 24 条通路');
  requireEvidence(parts === 216 && whole.length === 2, 'HAL 需要 216 条独立段和 2 条整程连跑');

  const sessions = new Map(rows.map(row => [row.tag, row]));
  requireEvidence(info.sessions === 8 && rows.length === 8 && info.continuous?.length === 2,
    '需要八路闭合 Host 和两路联合记录');
  for (const tag of Object.keys(slots)) {
    const row = sessions.get(tag);
    const expected = identity(tag);
    requireEvidence(row && Object.entries(expected).every(([name, value]) => row[name] === value) &&
      simulated(row) && row.state === 'closed' && row.review === 'linked' &&
      complete(row.progress) && complete(row.receipt) && row.receipt.session_complete === true &&
      digest(row.report_sha256) && digest(row.receipt.sha256), tag + ' 身份、闭合或审阅不一致');
  }
  const continuous = ['steady4x', 'steady8x'].map(tag => {
    const { name: key, schedule, rx } = identity(tag);
    const host = sessions.get(tag), link = info.continuous.find(run => run.tag === tag);
    const run = whole.find(r => r.key === key && r.row.schedule === schedule && r.row.rx === rx)?.row;
    requireEvidence(run && complete(link) && link.key === key && link.schedule === schedule && link.rx === rx &&
      host.peer === 'aligned' && run.report_sha256 === link.report_sha256 && link.report_sha256 === host.report_sha256,
      tag + ' 整程身份或报告不一致');
    return { tag, key, schedule, rx, positions: link.positions, generated: link.generated,
      report_sha256: host.report_sha256, receipt_sha256: host.receipt.sha256 };
  });
  return { records: parts + whole.length, routes: paths.size, segments: parts, sessions: sessions.size, continuous };
}

export function verifyEvidence({ feedback, hostArchive, hostArchiveSha256, halReviewSha256 }) {
  requireEvidence(typeof feedback === 'string' && feedback && typeof hostArchive === 'string' && hostArchive,
    '必须指定 --feedback 和 --host-archive');
  requireEvidence(digest(hostArchiveSha256), '--host-archive-sha256 须为 64 位小写十六进制');
  requireEvidence(digest(halReviewSha256), '--hal-review-sha256 须为 64 位小写十六进制');
  // A caller's digest can only narrow the release accepted by openFeedback.
  const archive = openFeedback(feedback);
  const { hal_review, attention_format } = archive.index;
  requireEvidence(hal_review && hal_review.review_sha256 === halReviewSha256, '缺少 HAL 审核索引或与指定摘要不符');
  requireEvidence(['original', 'shared'].includes(attention_format), '注意力存储格式不符');
  const host = openHostArchive(hostArchive, hostArchiveSha256, archive);
  return { schema: 'siant-evidence-check-v1', ok: true, simulated: true, hardware_verified: false,
    deployable: false, timed: false, manifest_sha256: host.info.manifest_sha256,
    review_sha256: hal_review.review_sha256, full_sha256: hal_review.full_sha256, attention_format,
    ...deliveryCounts(archive, host) };
}

export function parseEvidenceArgs(args = process.argv.slice(2)) {
  const keys = ['feedback', 'host-archive', 'host-archive-sha256', 'hal-review-sha256'];
  const options = Object.fromEntries(keys.map(name => [name, { type: 'string', multiple: true }]));
  const { values } = parseArgs({ args, options });
  for (const key of keys) requireEvidence(values[key]?.length === 1, '--' + key + ' 必须指定且只出现一次');
  const [feedback, hostArchive, hostArchiveSha256, halReviewSha256] = keys.map(key => values[key][0]);
  return { feedback, hostArchive, hostArchiveSha256, halReviewSha256 };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  try {
    console.log(JSON.stringify(verifyEvidence(parseEvidenceArgs())));
  } catch (error) {
    console.error('交付核对失败，' + error.message);
    process.exitCode = 1;
  }
}
