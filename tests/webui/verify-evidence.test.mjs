import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { deliveryCounts, verifyEvidence } from '../../apps/manager/verify-evidence.mjs';
import { identity, slots } from '../../apps/manager/steady-records.mjs';
import { fixture, indexFor, sha } from './feedback-fixture.mjs';

// Exercise release counts on synthetic, already-decoded objects only. The
// file reader and CLI have no test switch to replace the published HAL pin.
function sample() {
  const { cases, full, doc, add, verify } = fixture();
  doc.runs.length = 0;
  for (const key of cases.keys()) for (const schedule of ['pipeline', 'paired']) {
    for (const rx of [0,2]) for (let i = 0; i < 9; i++) add(i, i, rx, schedule, 'segment', key);
  }
  const continuous = ['steady4x','steady8x'].map(tag => {
    const { name: key, schedule, rx } = identity(tag);
    add(0, 511, rx, schedule, 'continuous', key);
    return { tag, key, schedule, rx, positions: 512, generated: 508, report_sha256: doc.runs.at(-1).report_sha256 };
  });
  const extra = verify();
  const info = { sessions: 8, expected_matched: true, continuous, hal_review_sha256: extra.index.review_sha256 };
  const rows = Object.keys(slots).map(tag => ({
    ...identity(tag), tag, state: 'closed', review: 'linked', peer: 'aligned', simulated: true,
    timed: false, deployable: false, hardware_verified: false, progress: { positions: 512, generated: 508 },
    report_sha256: continuous.find(row => row.tag === tag)?.report_sha256 ?? sha(tag),
    receipt: { positions: 512, generated: 508, session_complete: true, sha256: sha(tag + ' receipt') },
  }));
  const index = { ...indexFor(cases, full, extra), host_archive: info };
  return [{ index, segments: extra.groups }, { rows, info }];
}

test('delivery totals require 24 independent routes, two linked sessions and all eight complete receipts', () => {
  const fixture = sample();
  const { rows, info } = fixture[1];
  assert.deepEqual(deliveryCounts(...fixture), { records: 218, routes: 24, segments: 216, sessions: 8,
    continuous: info.continuous.map((run, i) => ({ ...run, receipt_sha256: rows[i].receipt.sha256 })) });
  const reject = (edit, reason) => {
    const [feedback, host] = structuredClone(fixture);
    edit(feedback, host);
    assert.throws(() => deliveryCounts(feedback, host), reason);
  };
  const w8 = fb => fb.segments.get('canonical-w8a8');
  reject(fb => w8(fb).runs.pop(), /2 条整程/);
  // The total stays 218 and the continuous RX0 still exists. Moving all
  // independent paired RX0 segments to RX2 must not count as a full grid.
  reject(fb => {
    for (const row of w8(fb).runs) if (row.schedule === 'paired' && row.rx === 0 && row.kind === 'segment') {
      row.rx = 2;
      row.first += 16;
      row.last += 16;
    }
  }, /24 条通路/);
  reject(fb => w8(fb).runs.at(-1).report_sha256 = sha('another'), /steady8x/);
  reject(fb => fb.index.hal_review.hardware_verified = true, /范围/);
  reject((_,host) => host.info.expected_matched = false, /联合/);
  reject((_,host) => host.rows.pop(), /八路/);
  reject((_,host) => host.rows[2].schedule = 'pipeline', /steady4c/);
  reject((_,host) => host.rows.at(-1).receipt.session_complete = false, /steadyfl/);
  reject((_,host) => host.rows[1].receipt.positions--, /steady8x/);
  reject((_,host) => host.info.continuous[0].generated--, /steady4x/);
  reject((_,host) => host.info.continuous[1].rx = 2, /steady8x/);
  reject((_,host) => host.info.hal_review_sha256 = sha('another'), /联合/);
});

test('offline CLI requires four unambiguous inputs and emits no success JSON on failure', () => {
  const cli = fileURLToPath(new URL('../../apps/manager/verify-evidence.mjs', import.meta.url));
  const args = ['--feedback', cli, '--host-archive', cli, '--host-archive-sha256', sha('host')];
  const pin = ['--hal-review-sha256', sha('review')];
  for (const [argv, message] of [[args, /--hal-review-sha256/], [[...args,...pin,...pin], /只出现一次/],
    [[...args,...pin], /目录无效/]]) {
    const child = spawnSync(process.execPath, [cli, ...argv], { encoding: 'utf8' });
    assert.equal(child.status, 1);
    assert.equal(child.stdout, '');
    assert.match(child.stderr, message);
  }
  const options = { feedback: cli, hostArchive: cli, hostArchiveSha256: sha('a'), halReviewSha256: sha('b') };
  assert.throws(() => verifyEvidence({ ...options, hostArchiveSha256: '0'.repeat(63) }), /--host-archive-sha256/);
  assert.throws(() => verifyEvidence({ ...options, halReviewSha256: 'A'.repeat(64) }), /--hal-review-sha256/);
});
