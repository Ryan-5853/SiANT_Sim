/**
 * Opt-in Linux integration check. This script generates an isolated CubeMX
 * project in build/ and validates the new artifacts against a local archive.
 * It is deliberately not part of npm test and does not talk to any hardware.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { setTimeout as wait } from 'node:timers/promises';
import { createManager } from '../../apps/manager/server.mjs';
import { compareBuild } from '../../apps/manager/cubemx-runner.mjs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';
import { fileURLToPath } from 'node:url';

const cubeRoot = process.env.SIANT_WEBUI_REBUILD;
const cubeReport = process.env.SIANT_WEBUI_M7;
if (!cubeRoot || !cubeReport) throw new Error('请分别设置 SIANT_WEBUI_REBUILD 和 SIANT_WEBUI_M7');

test('Linux CubeMX generates and binds a clean RX2 command project via a loopback API', { timeout: 930000 }, async t => {
  const service = createManager({ tickMs: 0, cubeRoot, cubeReport });
  const base = await service.start(0);
  t.after(() => service.stop());
  const endpoint = base + '/api/v1/firmware/cubemx-rebuild';
  const status = async () => (await fetch(endpoint)).json();
  const post = body => ({ method: 'POST', headers: { 'Content-Type': 'application/json', Origin: base },
    body: JSON.stringify(body) });
  const snapshot = await (await fetch(base + '/api/v1/snapshot')).json();
  const initial = await status();
  assert.equal(initial.enabled, true);
  assert.deepEqual(initial.rx_streams, [0, 2]);
  const owner = { mode: 'mock', inventory_revision: snapshot.inventory_revision };
  const preview = await (await fetch(base + '/api/v1/firmware/preview',
    post({ ...owner, settings: { rx_stream: 2 } }))).json();
  const request = post({ ...owner, ticket: initial.ticket, service_id: initial.service_id,
    confirmed: true, rx_stream: 2, expected_input_sha256: preview.input_sha256 });
  const start = await fetch(endpoint, request);
  assert.equal(start.status, 202);
  const { job } = await start.json();
  assert.equal(job.rx_stream, 2);
  t.diagnostic('build/webui-cube-' + job.job_id);
  const again = await (await fetch(endpoint, request)).json();
  assert.equal(again.job.job_id, job.job_id);
  let data = again;
  const phases = new Set();
  while (data.busy) {
    phases.add(data.job.phase);
    assert.equal(data.job.job_id, job.job_id);
    await wait(500);
    data = await status();
  }
  assert.equal(data.job.status, 'matched', JSON.stringify(data.job));
  assert.ok(phases.has('generating') && phases.has('linking'));
  assert.equal(data.job.result.artifacts_checked, true);
  assert.equal(data.job.result.simulated_boot, false);
  assert.equal(data.job.result.hardware_verified, false);
  assert.equal(service.router.adapter.history.length, 0);
  const dir = fileURLToPath(new URL('../../build/webui-cube-' + job.job_id, import.meta.url));
  const baseline = loadCubeReport(cubeReport).reports[1];
  assert.deepEqual(compareBuild(dir, baseline), data.job.result);
  const replay = await (await fetch(endpoint, request)).json();
  assert.equal(replay.busy, false);
  assert.equal(replay.job.job_id, job.job_id);
});
