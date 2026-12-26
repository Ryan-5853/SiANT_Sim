/** Explicit browser-driven integration. Requires pinned Linux tools and creates a real project in build/. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { open } from './browser-harness.mjs';
import { checkRebuildPage } from './rebuild-flow.mjs';

const cubeRoot = process.env.SIANT_WEBUI_REBUILD;
const cubeReport = process.env.SIANT_WEBUI_M7;
if (!cubeRoot || !cubeReport) throw new Error('请分别设置 SIANT_WEBUI_REBUILD 和 SIANT_WEBUI_M7');

test('Linux browser-driven CubeMX generation remains independent of mock sessions', { timeout: 940000 }, async t => {
  const { page, service, base } = await open(t, 1440, 970, undefined, '', { cubeRoot, cubeReport, tickMs: 0 });
  await checkRebuildPage(page);
  const report = await (await fetch(base + '/api/v1/firmware/cubemx-rebuild')).json();
  assert.equal(report.job.status, 'matched');
  assert.equal(report.job.rx_stream, 2);
  assert.equal(service.router.adapter.history.length, 0);
  assert.equal(service.cluster.jobs.length, 0);
  t.diagnostic('build/webui-cube-' + report.job.job_id);
});
