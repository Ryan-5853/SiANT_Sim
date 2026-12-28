import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync, watch,
  writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { exportArchive, verifyArchive } from '../../apps/manager/host-archive.mjs';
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
    for (const [action, expected, message] of [
      ['SIGINT', 130, 'SIGINT'], ['SIGTERM', 143, 'SIGTERM'],
      ['change', 1, 'original mismatch'], ['extra', 1, 'unexpected archive entries'],
    ]) {
      let triggered = false, stdout = '', stderr = '';
      // The CLI has collected its input as soon as it reserves the new
      // directory. Use this boundary, not a machine-dependent sleep.
      const watcher = watch(dirname(output), (_, entry) => {
        if (triggered || entry !== 'host' || !existsSync(output)) return;
        triggered = true;
        if (action === 'change') writeFileSync(stamp, 'c'.repeat(40) + '\n' + 'b'.repeat(40) + '\n');
        else if (action === 'extra') writeFileSync(keep, 'unrelated');
        else child.kill(action);
      });
      const child = spawn(process.execPath, [cli, 'export', source, output]);
      child.stdout.on('data', data => { stdout += data; });
      child.stderr.on('data', data => { stderr += data; });
      try {
        const [code, reason] = await once(child, 'close');
        assert.equal(triggered, true);
        assert.equal(reason, null);
        assert.equal(code, expected, stderr);
        assert.equal(stdout, '');
        assert.ok(stderr.includes(message), stderr);
        if (action === 'extra') {
          assert.deepEqual(readdirSync(output), ['keep']);
          assert.equal(readFileSync(keep, 'utf8'), 'unrelated');
        } else assert.equal(existsSync(output), false);
      } finally {
        watcher.close();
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
    const { open } = await import('./browser-harness.mjs');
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
