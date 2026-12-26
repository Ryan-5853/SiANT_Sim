/**
 * Explicit Linux-only process lifetime check. Start the pinned generator
 * with no hardware, interrupt it under bwrap and verify that all owned
 * descendants exit. Never identify processes by name outside our own tree.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { readFileSync, existsSync } from 'node:fs';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';
import { linuxRunner } from '../../apps/manager/cubemx-runner.mjs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';

const cubeRoot = process.env.SIANT_WEBUI_REBUILD;
const cubeReport = process.env.SIANT_WEBUI_M7;
if (!cubeRoot || !cubeReport) throw new Error('请分别设置 SIANT_WEBUI_REBUILD 和 SIANT_WEBUI_M7');

function descendants(pid) {
  let children;
  try {
    children = readFileSync(`/proc/${pid}/task/${pid}/children`, 'ascii').trim().split(/\s+/).filter(Boolean);
  } catch { return []; }
  return children.flatMap(child => {
    try {
      const name = readFileSync(`/proc/${child}/comm`, 'utf8').trim();
      return [{ pid: child, name }, ...descendants(child)];
    } catch { return []; }
  });
}

function running(pid) {
  try { return !/State:\s*Z/.test(readFileSync(`/proc/${pid}/status`, 'utf8')); }
  catch { return false; }
}

test('Linux manager shutdown reaps the isolated generator and clears the worktree lock', { timeout: 80000 }, async t => {
  const service = createManager({ tickMs: 0, cubeRoot, cubeReport });
  let closed = false;
  t.after(async () => { if (!closed) await service.stop(); });
  const base = await service.start(0);
  const cfg = { mode: 'mock', inventory_revision: service.cluster.revision };
  const post = data => ({ method: 'POST', body: JSON.stringify({ ...cfg, ...data }),
    headers: { 'Content-Type': 'application/json', Origin: base } });
  const endpoint = base + '/api/v1/firmware/cubemx-rebuild';
  const initial = await (await fetch(endpoint)).json();
  const preview = await (await fetch(base + '/api/v1/firmware/preview', post({ settings: {} }))).json();
  const started = await (await fetch(endpoint, post({
    rx_stream: 0, confirmed: true, expected_input_sha256: preview.input_sha256,
    ticket: initial.ticket, service_id: initial.service_id,
  }))).json();
  assert.equal(started.busy, true);
  const dir = fileURLToPath(new URL('../../build/webui-cube-' + started.job.job_id, import.meta.url));
  t.diagnostic('build/webui-cube-' + started.job.job_id);
  let owned = [];
  for (let i = 0; i < 500; i++) {
    owned = descendants(process.pid);
    if (owned.some(p => p.name === 'bwrap') && owned.some(p => p.name === 'java')) break;
    await wait(100);
  }
  assert.ok(owned.some(p => p.name === 'bwrap') && owned.some(p => p.name === 'java'));
  const runner = linuxRunner(cubeRoot);
  const signal = new AbortController();
  await assert.rejects(runner(randomUUID(), loadCubeReport(cubeReport).reports[0], () => {}, signal.signal),
    { code: 'BUSY' });
  await service.stop();
  closed = true;
  for (let i = 0; i < 50 && owned.some(p => running(p.pid)); i++) await wait(100);
  assert.deepEqual(owned.filter(p => running(p.pid)), []);
  assert.equal(existsSync(dir + '/command'), false);
  const parent = fileURLToPath(new URL('../../build/', import.meta.url));
  execFileSync('/usr/bin/flock', ['-n', parent, '/usr/bin/true']);
  t.diagnostic('Stopped ' + owned.map(p => p.name).join(', '));
});
