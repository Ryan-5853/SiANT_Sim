import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { exportArchive, verifyArchive } from '../../apps/manager/host-archive.mjs';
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
