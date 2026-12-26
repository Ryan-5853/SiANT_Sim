import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, symlinkSync, unlinkSync } from 'node:fs';
import { cubeBundle, hash } from './cubemx-fixture.mjs';
import { rebuildFixture, fixtureRunner } from './rebuild-fixture.mjs';
import { compareBuild, eligibleBaseline } from '../../apps/manager/cubemx-runner.mjs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';
import { createManager } from '../../apps/manager/server.mjs';

test('CubeMX comparison validates rebuilt files and separates path-dependent digests from stable ones', t => {
  const baseline = loadCubeReport(cubeBundle(t, true).directory).reports[0];
  assert.equal(!!eligibleBaseline(baseline), true);
  const f = rebuildFixture(t);
  const compare = () => compareBuild(f.dir, baseline);
  assert.equal(compare().matches, true);
  f.command.source_tree_sha256 = hash('different-directory');
  f.write();
  assert.equal(compare().matches, true);
  assert.ok(compare().fingerprints.some(entry => !entry.required && !entry.match));
  f.command.vendor_tree_sha256 = hash('different-source');
  f.write();
  assert.equal(compare().matches, false);
  assert.equal(compare().simulated_boot, false);
  for (const file of ['command/arm-build/SiANT_H723ZE.bin', 'command/arm-build/SiANT_H723ZE.hex',
    'command/arm-build/SiANT_H723ZE.elf', 'command/identity.json', 'command/vectors.json',
    'generated/pinout.csv', 'generated/SiANT_H723ZE.ioc']) {
    const other = rebuildFixture(t);
    appendFileSync(other.dir + '/' + file, 'modified');
    assert.throws(() => compareBuild(other.dir, baseline), /UNBOUND_ARTIFACT/);
  }
  const vec = f.dir + '/command/vectors.json';
  unlinkSync(vec);
  symlinkSync('identity.json', vec);
  assert.throws(compare, /文件类型/);
  assert.throws(() => compareBuild(rebuildFixture(t, 2).dir, baseline), /UNBOUND_ARTIFACT/);
  baseline.settings.timeout_ms = 50;
  assert.equal(eligibleBaseline(baseline), false);
});

async function start(t, fake) {
  const service = createManager({
    tickMs: 0, cubeReport: cubeBundle(t, true).directory, cubeRunner: fake?.run,
  });
  const base = await service.start(0);
  let stopped = false;
  const close = async () => { if (!stopped) { stopped = true; await service.stop(); } };
  t.after(close);
  const url = base + '/api/v1/firmware/cubemx-rebuild';
  const get = async () => (await fetch(url)).json();
  const initial = await get();
  const owner = { mode: 'mock', inventory_revision: service.cluster.revision };
  const headers = { Origin: base, 'Content-Type': 'application/json' };
  const http = (path, body, extra) => fetch(path, {
    method: 'POST', headers: { ...headers, ...extra }, body: JSON.stringify(body),
  });
  const preview = await (await http(base + '/api/v1/firmware/preview', { ...owner, settings: {} })).json();
  const request = { ...owner, service_id: service.cluster.serviceId, ticket: initial.ticket, rx_stream: 0,
    expected_input_sha256: preview.input_sha256, confirmed: true };
  const post = (patch, extra) => http(url, { ...request, ...patch }, extra);
  return { service, close, get, post, initial, request, url };
}

test('CubeMX launch is disabled by default and invalid Linux tool roots fail closed', async t => {
  const { initial, post } = await start(t);
  assert.deepEqual(initial, { enabled: false });
  assert.equal((await post({})).status, 403);
  assert.throws(() => createManager({ cubeRoot: '/no-such-tool' }), /锁定版本/);
  assert.throws(() => createManager({ cubeRunner() {} }), /完整链接摘要/);
});

test('CubeMX API pins a preview, immutable service ticket and one job independent of the router', async t => {
  const fake = fixtureRunner(t);
  const { service, get, post, initial, url } = await start(t, fake);
  assert.deepEqual(initial.rx_streams, [0,2]);
  assert.equal((await fetch(url + '?rx_stream=2')).status, 400);
  assert.equal((await post({}, { Origin: 'https://example.invalid' })).status, 403);
  for (const patch of [
    { command: 'anything' }, { path: 'other' }, { ioc: 'other' }, { confirmed: false },
    { rx_stream: '0' }, { rx_stream: 7 }, { rx_stream: 2 }, { ticket: 'changed' },
    { service_id: 'other' }, { expected_input_sha256: hash('wrong-preview') },
    { inventory_revision: 'old' }, { mode: 'physical' },
  ]) assert.ok((await post(patch)).status >= 400);
  assert.equal(fake.calls.length, 0);
  assert.equal((await get()).ticket, initial.ticket);
  const first = await post({});
  assert.equal(first.status, 202);
  const active = await first.json();
  assert.equal(active.busy, true);
  assert.equal(active.job.phase, 'generating');
  assert.equal((await (await post({})).json()).job.job_id, active.job.job_id);
  assert.equal((await post({ rx_stream: 2 })).status, 409);
  assert.equal(fake.calls.length, 1);
  fake.done.resolve();
  const result = await get();
  assert.equal(result.busy, false);
  assert.notEqual(result.ticket, initial.ticket);
  assert.equal(result.job.status, 'matched');
  assert.equal(result.job.result.matches, true);
  assert.equal(result.job.result.simulated_boot, false);
  assert.equal(result.job.result.hardware_verified, false);
  assert.doesNotMatch(JSON.stringify(result), /private|\.py|file:|\/home\//);
  assert.equal((await post({ rx_stream: 2 })).status, 409);
  assert.equal((await (await post({})).json()).job.job_id, active.job.job_id);
  assert.equal(fake.calls.length, 1);
  assert.equal(service.cluster.cursor, 0n);
  assert.equal(service.router.adapter.history.length, 0);
  assert.equal(service.cluster.jobs.length, 0);
});

test('CubeMX failures do not expose tool output and shutdown aborts an owned build', async t => {
  const fake = fixtureRunner(t);
  const { post, get } = await start(t, fake);
  assert.equal((await post({})).status, 202);
  fake.done.reject(new Error('/private/compiler/diagnostics'));
  const failure = await get();
  assert.equal(failure.job.status, 'failed');
  assert.equal(failure.job.error, 'TOOL_FAILED');
  assert.doesNotMatch(JSON.stringify(failure), /private/);
  const other = fixtureRunner(t);
  const pending = await start(t, other);
  await pending.post({});
  await pending.close();
  await assert.rejects(other.done.promise, { code: 'STOPPED' });
});
