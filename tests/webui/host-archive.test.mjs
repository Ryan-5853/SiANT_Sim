import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync,
  writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { exportArchive, verifyArchive, openHostArchive, matchContinuous } from '../../apps/manager/host-archive.mjs';
import { verifyHalReview } from '../../apps/manager/hal-review.mjs';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { open } from './browser-harness.mjs';
import { fixture, indexFor } from './feedback-fixture.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { applyEvent } from '../../apps/webui/state.mjs';
import { SteadyHost } from '../../apps/manager/steady-host.mjs';
import { archive, session } from './steady-fixture.mjs';

const sha = data => createHash('sha256').update(data).digest('hex');
const cli = fileURLToPath(new URL('../../apps/manager/host-archive.mjs', import.meta.url));
const load = file => JSON.parse(readFileSync(file, 'utf8'));
const tags = ['steady4c','steady4l','steady8p','steady8l','steadyfp','steadyfl','steady4x','steady8x'];

function setup(t) {
  const source = archive(t), output = join(archive(t), 'host');
  const runs = {};
  for (const tag of tags) runs[tag] = session(source, tag, { positions: 512, close: true,
    peer: tag === 'steady4x' ? runs.steady4c : tag === 'steady8x' ? runs.steady8p : undefined });
  const origin = load(join(runs.steady4c.path, 'origin.json'));
  const index = sha('synthetic') + '  ./example\n';
  writeFileSync(join(source, 'SOURCE'), 'a'.repeat(40) + '\n' + 'b'.repeat(40) + '\n');
  writeFileSync(join(source, 'SOURCE.sha256'), index);
  writeFileSync(join(source, 'BIN.sha256'), [
    sha(index) + '  ' + source + '/SOURCE.sha256',
    origin.planner_sha256 + '  ' + source + '/build/bin/siant-fw-steady-plan',
    origin.header.peer_sha256 + '  ' + source + '/build/tests/firmware/libsiant-fw-replay.so',
  ].join('\n') + '\n');
  return { source, output, runs };
}

function change(file, mutate, check) {
  const original = readFileSync(file);
  try {
    writeFileSync(file, mutate(original.toString('utf8')));
    check();
  } finally { writeFileSync(file, original); }
}

const patch = changes => text => JSON.stringify({ ...JSON.parse(text), ...changes }) + '\n';

test('CLI exports eight complete Host sessions and reopens them without machine paths or binary state', t => {
  const { source, output, runs } = setup(t);
  const state = join(runs.steady4x.path, 'through-015', 'state');
  mkdirSync(state);
  symlinkSync('no-such-file', join(state,'weights.bin'));
  writeFileSync(join(source,'steady8x-496.json'), 'outdated review');
  const original = readFileSync(runs.steady4x.log + '.log');
  const call = (...args) => {
    const result = spawnSync(process.execPath, [cli,...args], { encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout);
  };
  const summary = call('export', source, output);
  assert.equal(summary.sessions, 8);
  assert.equal(summary.files, 312);
  assert.equal(summary.compared_to_original, true);
  const manifest = join(output, 'manifest.json'), data = load(manifest);
  assert.equal(summary.manifest_sha256, sha(readFileSync(manifest)));
  assert.equal(data.source.bin_sha256, sha(readFileSync(join(source, 'BIN.sha256'))));
  assert.equal(data.sessions.steady4x.original_log.sha256, sha(original));
  assert.equal(data.sessions.steady8x.peer, 'steady8p');
  assert.equal(data.sessions.steady4x.peer, 'steady4c');
  assert.deepEqual(Object.keys(data.sessions).sort(), [...tags].sort());
  for (const [name, entry] of Object.entries(data.files)) {
    const bytes = readFileSync(join(output, name));
    assert.deepEqual(entry, { bytes: bytes.length, sha256: sha(bytes) });
    assert.doesNotMatch(name, /^\/|\.bin$|\/state\//);
    assert.doesNotMatch(bytes.toString(), /never-export-this|Command being timed|Exit status/);
    if (!name.endsWith('.log')) assert.deepEqual(bytes, readFileSync(join(source, name)));
  }
  assert.ok(!readFileSync(manifest).includes(source));
  assert.deepEqual(original, readFileSync(runs.steady4x.log + '.log'));
  assert.deepEqual(call('verify', output, source), summary);
  renameSync(source, source + '-hidden');
  try {
    assert.deepEqual(call('verify', output), { ...summary, compared_to_original: false });
    const cluster = { clock: Date.now };
    new SteadyHost(output, cluster);
    for (const row of cluster.host_sessions) {
      const receipt = data.sessions[row.tag];
      assert.equal(row.state, 'closed');
      assert.equal(row.review, 'linked');
      assert.equal(row.saved.positions, 512);
      assert.equal(row.receipt.verified_binary32, 75300864);
      assert.equal(receipt.snapshots, 32);
      assert.equal(receipt.ended_ms, row.ended_ms);
      assert.equal(row.report_sha256, receipt.report_sha256);
      assert.equal(receipt.review_sha256, row.receipt.sha256);
    }
  } finally { renameSync(source + '-hidden', source); }
});

test('export rejects live, unreviewed or inconsistent sessions before creating any output', t => {
  const { source, output, runs } = setup(t);
  const { log, review, path } = runs.steady8x;
  const reject = reason => {
    assert.throws(() => exportArchive(source, output), reason);
    assert.equal(existsSync(output), false);
  };
  for (const file of [log + '.exit', review, join(path,'through-127','report.json')]) {
    renameSync(file, file + '.hold');
    reject(/steady8x/);
    renameSync(file + '.hold', file);
  }
  change(log + '.exit', () => '2\n', () => reject(/steady8x/));
  change(log + '.end', () => '2000-01-01T00:00:00Z\n', () => reject(/steady8x/));
  change(log + '.log', s => s.replace('"top1":701','"top1":702'), () => reject(/steady8x/));
  change(review, patch({ peer_report_sha256: sha('unrelated') }), () => reject(/steady8x/));
  change(runs.steadyfl.review, patch({ full_index_sha256: sha('different') }), () => reject(/Full index/));
  change(review, patch({ extra: '/some/host/path' }), () => reject(/unexpected text/));
  change(join(source,'BIN.sha256'), s => s.replace(/^.{64}/, sha('unrelated')), () => reject(/BIN.sha256/));
  change(join(source,'BIN.sha256'), s => s.replace(/^(.+\n).{64}/, '$1' + sha('wrong planner')),
    () => reject(/runtime/));
  assert.throws(() => exportArchive(source,join(source,'copy')), /来源目录/);
  mkdirSync(output);
  writeFileSync(join(output,'keep'), 'existing');
  assert.throws(() => exportArchive(source,output), /已存在/);
  assert.equal(readFileSync(join(output,'keep'), 'utf8'), 'existing');
});

test('Host export rolls back only its own files on cancellation or a change during export',
  { timeout: 30000 }, async t => {
    const { source, output } = setup(t);
    const stamp = join(source, 'SOURCE'), original = readFileSync(stamp);
    const keep = join(output, 'keep');
    const barrier = new URL('./host-export-barrier.mjs', import.meta.url).href;
    for (const [action, expected, message] of [
      ['SIGINT', 130, 'SIGINT'], ['SIGTERM', 143, 'SIGTERM'],
      ['change', 1, 'original mismatch'], ['closed', 1, 'export barrier closed'],
      ['extra', 1, 'unexpected archive entries'],
    ]) {
      let stdout = '', stderr = '';
      const child = spawn(process.execPath, ['--import', barrier, cli, 'export', source, output],
        { stdio: ['pipe', 'pipe', 'pipe', 'pipe'] });
      child.stdout.on('data', data => { stdout += data; });
      child.stderr.on('data', data => { stderr += data; });
      const closed = once(child, 'close');
      try {
        // Use private pipes instead of an inotify watch or a timed race.
        const ready = await Promise.race([once(child.stdio[3], 'data'), closed.then(() => [])]);
        assert.equal(ready[0]?.toString(), '1', stderr);
        assert.ok(existsSync(join(output, 'logs', 'steady8x.log')));
        if (action === 'change') writeFileSync(stamp, 'c'.repeat(40) + '\n' + 'b'.repeat(40) + '\n');
        else if (action === 'extra') writeFileSync(keep, 'unrelated');
        else if (action !== 'closed') assert.ok(child.kill(action));
        child.stdin.end(action === 'closed' ? undefined : '1');
        const [code, reason] = await closed;
        assert.equal(reason, null);
        assert.equal(code, expected, stderr);
        assert.equal(stdout, '');
        assert.ok(stderr.includes(message), stderr);
        if (action === 'extra') {
          assert.deepEqual(readdirSync(output), ['keep']);
          assert.equal(readFileSync(keep, 'utf8'), 'unrelated');
        } else assert.equal(existsSync(output), false);
      } finally {
        if (!child.stdin.writableEnded) child.stdin.end();
        await closed;
        if (action === 'change') writeFileSync(stamp, original);
      }
    }
  });

test('verify rejects extra or indirect files, changes with rebound hashes, and a different raw log', t => {
  const { source, output, runs } = setup(t);
  exportArchive(source,output);
  const verify = () => verifyArchive(output);
  const manifest = join(output,'manifest.json');
  const extra = join(output, 'cases','steady4x','through-015','state.bin');
  writeFileSync(extra,'not permitted');
  assert.throws(verify, /unexpected archive entries/);
  rmSync(extra);
  const log = join(output,'logs','steady4x.log');
  change(log, s => s + '\tExit status: 0\n', () => assert.throws(verify, /trailer/));
  change(manifest, patch({ deployable: true }), () => assert.throws(verify, /manifest/));
  const file = 'cases/steady4x/through-015/report.json';
  const part = join(output, file);
  renameSync(part, part + '.hold');
  symlinkSync(part + '.hold', part);
  assert.throws(verify, /steady4x/);
  rmSync(part);
  renameSync(part + '.hold', part);
  change(part, patch({ mode: 'c' }), () => change(manifest, text => {
    const m = JSON.parse(text), bytes = readFileSync(part);
    m.files[file] = { bytes: bytes.length, sha256: sha(bytes) };
    return JSON.stringify(m, null, 2) + '\n';
  }, () => assert.throws(verify, /steady4x/)));
  change(runs.steady4x.log + '.log', s => s.replace('never-export-this','another-host'), () => {
    assert.equal(verify().compared_to_original, false);
    assert.throws(() => verifyArchive(output,source), /original mismatch/);
  });
});

test('static Host startup rejects incompatible options, missing sessions, swapped receipts and a different pin', t => {
  const { source, output } = setup(t);
  const summary = exportArchive(source, output);
  const reject = (options, reason) => assert.throws(() => createManager({ hostArchive: output, ...options,
    journal: () => assert.fail('invalid archive must fail before opening a journal') }), reason);
  reject({ hostSession: source }, /不能同时/);
  reject({ hostArchive: undefined, hostArchiveSha256: summary.manifest_sha256 }, /须同时/);
  reject({ hostArchiveSha256: 'xyz' }, /host-archive-sha256/);
  reject({ hostArchiveSha256: sha('other release') }, /预期摘要/);
  const missing = join(output, 'cases','steadyfl');
  renameSync(missing, missing + '-hold');
  reject({}, /steadyfl/);
  renameSync(missing + '-hold', missing);
  change(join(output,'steady8x-complete.json'), patch({ peer_report_sha256:
    load(join(output,'steady4c-complete.json')).report_sha256 }), () => reject({}, /steady8x/));
  change(join(output,'manifest.json'), patch({ hardware_verified: true }), () => reject({}, /manifest/));
});

test('static Host snapshots stay fixed without their directory and retire the digest on service changes',
  { timeout: 30000 }, async t => {
    const { source, output } = setup(t);
    const summary = exportArchive(source,output);
    const pin = summary.manifest_sha256;
    const rig = await open(t, 1440, 960, undefined, '#/host', {
      tickMs: 0, hostArchive: output, hostArchiveSha256: pin, hostPollMs: 1,
    });
    const { service, page } = rig;
    const snapshot = async () => (await fetch(new URL('/api/v1/snapshot', rig.base))).json();
    const first = await snapshot();
    assert.equal(first.host_archive.manifest_sha256, pin);
    assert.equal(first.host_archive.expected_matched, true);
    assert.equal(first.host_archive.compared_to_original, false);
    assert.equal(first.host_sessions.length, 8);
    assert.ok(first.host_sessions.every(r => r.state === 'closed' && r.review === 'linked' &&
      r.progress.modified_ms === r.ended_ms && !r.deployable && r.simulated && !r.hardware_verified));
    assert.ok(!JSON.stringify(first).includes(output));
    assert.throws(() => { service.cluster.host_sessions[0].saved.nodes[0].frames = 0; }, TypeError);
    const row = first.host_sessions[0];
    assert.equal(applyEvent(first, { event_type: 'host.observed', service_id: first.service_id,
      target_id: null, cursor: String(BigInt(first.cursor)+1n), revision: '2',
      payload: { ...row, revision: '2', state: 'observed' } }), 'gap');
    await page.locator('#host-scope').filter({ hasText: '八路闭合归档' }).waitFor();
    assert.equal(await page.locator('#host-select option').count(), 8);
    assert.match(await page.innerText('.hs-archive'), /清单与指定摘要一致/);
    assert.equal(await page.innerText('.hs-archive code'), pin);
    assert.match(await page.innerText('.hs-source'), /SmolLM2-135M/);
    assert.match(await page.innerText('.hs-nodes'), /四个 M7 软件实例/);

    renameSync(output, output + '-moved');
    await page.setViewportSize({ width: 320, height: 780 });
    await page.selectOption('#host-select', 'steadyfl');
    await page.locator('.hs-progress h2').filter({ hasText: '宿主 C' }).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(await page.innerText('.hs-archive code'), pin);
    assert.deepEqual((await snapshot()).host_sessions, first.host_sessions);
    assert.equal(service.cluster.jobs.length, 0);
    assert.equal(service.router.adapter.history.length, 0);

    await rig.restart({ hostArchive: output + '-moved', hostArchiveSha256: undefined });
    await page.locator('.hs-archive').filter({ hasText: '未指定外部摘要' }).waitFor();
    assert.equal(await page.innerText('.hs-archive code'), pin);
    assert.equal((await snapshot()).host_archive.expected_matched, false);
    await rig.restart({ hostArchive: undefined, hostArchiveSha256: undefined, hostSession: source,
      hostPollMs: 5000 });
    await page.locator('.hs-source').filter({ hasText: '本机动态文件' }).waitFor();
    assert.equal(await page.locator('.hs-archive').count(), 0);
    assert.doesNotMatch(await page.innerText('#host-view'), /八路闭合归档/);
    assert.equal((await snapshot()).host_archive, undefined);
  });

// These HAL and Full inputs only exist in the test process. The production
// review pin is not involved and there is no manager override for it.
function jointFixture(runs) {
  const { cases, doc } = fixture();
  const full = doc.full_sha256 = load(runs.steady4x.review).full_index_sha256;
  doc.runs = [];
  const files = {};
  for (const tag of ['steady4x', 'steady8x']) {
    const bytes = readFileSync(join(runs[tag].path, 'report.json'));
    const report = JSON.parse(bytes);
    files[tag] = { data: report, hash: sha(bytes) };
    const { name: key, rx, schedule, image_sha256, mmio, steps, generated_ids, checkpoints_sha256 } = report;
    const item = structuredClone(cases.get(key));
    cases.set(key, item);
    item.image_sha256 = image_sha256;
    Object.assign(item.long, { steps: steps.map(({ checkpoints, batches, ...step }) => step),
      generated_ids, checkpoints_sha256, vocab: 49152 });
    const elf_sha256 = report.header.elf_sha256;
    item.short.schedules.find(s => s.schedule === schedule).paths.find(p => p.id === 'hal-rx' + rx).elf_sha256 = elf_sha256;
    item.long.schedules.find(s => s.schedule === schedule).batches = steps.map(s => s.batches);
    for (const first of [0,510]) doc.runs.push({
      kind: first ? 'segment' : 'continuous', key, rx, schedule, first, last: 511, image_sha256, elf_sha256, mmio,
      report_sha256: first ? sha('segment ' + tag) : sha(bytes),
      restore_sha256: first ? sha('restore ' + tag) : null, restore_frames: first ? 3600 : 0,
      steps_sha256: sha(Buffer.from(steps.slice(first).map(r => r.sha256).join(''), 'hex')),
      workload_batches: (512 - first) * 8, mcu_frames: (512 - first) * 4,
    });
  }
  function verify(rows = doc.runs) {
    const bytes = Buffer.from(JSON.stringify({ ...doc, runs: rows }));
    const extra = verifyHalReview(bytes, sha(bytes), cases, full);
    return { index: indexFor(cases, full, extra), cases, segments: extra.groups };
  }
  return { files, full, verify, rows: doc.runs };
}

test('joint Host and HAL review requires both continuous reports and exact Full steps, batches and picks', t => {
  const { runs } = setup(t);
  const { files, full, verify, rows } = jointFixture(runs);
  const feedback = verify();
  const compare = (fb = feedback, file = files.steady8x) => matchContinuous('steady8x', file, full, fb);
  assert.equal(compare().generated, 508);
  const missing = verify(rows.filter(r => r.rx !== 0 || r.kind === 'segment'));
  assert.equal(matchContinuous('steady4x', files.steady4x, full, missing).positions, 512);
  assert.throws(() => compare(missing), /steady8x.*缺少 HAL 整程/);
  assert.throws(() => compare({ index: {} }), /缺少 HAL 审核索引/);
  assert.throws(() => matchContinuous('steady4x', files.steady4x, sha('another'), feedback), /Full 索引/);
  for (const change of [{ report_sha256: rows[0].report_sha256 }, { mmio: 'hooks' }, { mmio: undefined },
    { mcu_frames: 2047 }]) {
    const other = verify(rows.map((r,i) => i === 2 ? { ...r, ...change } : r));
    assert.throws(() => compare(other), /steady8x.*不一致/);
  }
  for (const edit of [
    r => r.header.elf_sha256 = sha('other'), r => r.image_sha256 = sha('other'),
    r => r.steps[0].input_id++, r => r.steps[511].top1++, r => r.steps[127].top2_f32le = '0000803e',
    r => r.steps[383].logits_sha256 = sha('other'), r => r.steps[4].sha256 = sha('other'),
    r => { r.steps[4].batches++; r.steps[5].batches--; },
    r => r.checkpoints_sha256 = sha('other'), r => r.generated_ids[507]++,
  ]) {
    const file = structuredClone(files.steady8x);
    edit(file.data);
    file.hash = sha(JSON.stringify(file.data));
    const other = verify(rows.map((r,i) => i === 2 ? { ...r, report_sha256: file.hash } : r));
    assert.throws(() => compare(other, file), /steady8x.*不一致/);
  }
});

test('joint Host and HAL links select the matching continuous run and reject stale archives',
  { timeout: 30000 }, async t => {
    const { source, output, runs } = setup(t);
    const { manifest_sha256: pin } = exportArchive(source, output);
    const { verify, rows } = jointFixture(runs);
    const partial = verify(rows.filter(r => r.rx !== 0 || r.kind === 'segment'));
    assert.throws(() => openHostArchive(output, pin, partial), /steady8x.*缺少 HAL 整程/);
    assert.equal(partial.index.host_archive, undefined);
    const feedback = verify();
    const { index, cases, segments } = feedback;
    const frozen = openHostArchive(output, pin, feedback);
    assert.equal(index.host_archive, frozen.info);
    const cluster = new Cluster();
    cluster.host_sessions = frozen.rows;
    cluster.host_archive = frozen.info;
    const { page } = await open(t, 1440, 960, undefined, '#/host', { tickMs: 0, cluster });
    let mixed = false;
    await page.route('**/api/v1/feedback**', route => {
      const [key, section] = new URL(route.request().url()).pathname.split('/').slice(4);
      if (!key) return route.fulfill({ json: index });
      if (!section) return route.fulfill({ json: cases.get(key) });
      const data = structuredClone(segments.get(key));
      if (mixed) data.host_archive.manifest_sha256 = sha('other');
      return route.fulfill({ json: data });
    });
    const host = page.locator('#host-select'), link = page.locator('.hs-source .hs-link');
    const panel = page.locator('#feedback-hal');
    const widthFits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
    await host.selectOption('steady4c');
    assert.equal(await link.count(), 0);
    for (const [tag, key, rx, width] of [
      ['steady4x','canonical-w4a8',2,1440], ['steady8x','canonical-w8a8',0,320],
    ]) {
      await page.setViewportSize({ width, height: 900 });
      await host.selectOption(tag);
      await link.waitFor();
      assert.ok(await widthFits());
      const hashes = [pin, index.hal_review.review_sha256, runs[tag].report_sha256];
      const sourceText = await page.textContent('.hs-source');
      assert.ok(hashes.every(h => sourceText.includes(h)));
      await link.click();
      const lane = panel.locator('.fb-hal-lane[aria-label="配对 · RX' + rx + '"]');
      await lane.locator('.hs-link').waitFor();
      assert.equal(await page.inputValue('#feedback-case'), key);
      assert.match(await lane.innerText(), /512 个位置与 508 次选词一致/);
      assert.ok(await widthFits());
      const laneText = await lane.innerText();
      assert.ok(hashes.every(h => laneText.includes(h)));
      const choose = lane.locator('select');
      assert.match(await choose.locator('option:checked').innerText(), /整程连跑/);
      await choose.selectOption({ label: '510–511 · 恢复段' });
      assert.equal(await lane.locator('.hs-link').count(), 0);
      await choose.selectOption({ label: '0–511 · 整程连跑' });
      await lane.locator('.hs-link').click();
      await link.waitFor();
      assert.equal(await host.inputValue(), tag);
    }
    mixed = true;
    await link.click();
    await panel.getByText(/未能读取相符的 HAL/).waitFor();
    assert.equal(await panel.locator('.hs-link').count(), 0);
    await page.goto(page.url().replace(pin, sha('another')));
    await page.getByText('归档不符').waitFor();
    assert.equal(await panel.count(), 0);
    await page.goto(page.url().replace('#/feedback/', '#/host/'));
    await page.locator('#host-content').getByText(/当前未载入链接对应的联合归档/).waitFor();
    assert.equal(await link.count(), 0);
    assert.equal(cluster.jobs.length, 0);
  });
