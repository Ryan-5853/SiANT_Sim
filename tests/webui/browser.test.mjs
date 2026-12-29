import { test as nodeTest } from 'node:test';

const test = (name, run) => nodeTest(name, { timeout: 30000 }, run);
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { open, capture } from './browser-harness.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { fixture } from './report-fixture.mjs';
import { sweep } from './comparison-fixture.mjs';
import { rounds, startupTimeout } from './timeline-fixture.mjs';
import { metricsFixture } from './metrics-fixture.mjs';
import { qwenFixture, longQwen } from './qwen-fixture.mjs';
import { modelFixture } from './model-fixture.mjs';
import { channelFixture, decoderFixture, ledgerFixture, longFixture, rowFixture } from './reference-fixture.mjs';
import { designFixture } from './design-fixture.mjs';
import { costFixture } from './cost-fixture.mjs';
import { calibrationFixture, linkFixture, observationFixture } from './calibration-fixture.mjs';
import { cubeBundle } from './cubemx-fixture.mjs';
import { ospiFixture } from './ospi-fixture.mjs';
import { clockFixture, suiteFixture } from './cube-suite-fixture.mjs';

import { fixtureRunner } from './rebuild-fixture.mjs';
import { checkRebuildPage } from './rebuild-flow.mjs';

test('CubeMX UI requires an exact native candidate and keeps running after a dialog closes', async t => {
  const fake = fixtureRunner(t);
  const { page, service } = await open(t, 1440, 970, undefined, '', {
    cubeReport: cubeBundle(t, true).directory, cubeRunner: fake.run, tickMs: 0,
  });
  await checkRebuildPage(page, fake);
  assert.equal(fake.calls.length, 1);
  assert.equal(service.router.adapter.history.length, 0);
  assert.equal(service.cluster.jobs.length, 0);
});

test('calibration original review separates sample agreement from hardware qualification', async t => {
  const { directory, path } = observationFixture(t, true);
  const rig = await open(t, 1440, 960, directory, '/#/simulation', { tickMs: 0, calibrationObservations: path });
  const { page } = rig;
  const box = page.locator('#sim-fit-source');
  assert.match(await page.locator('.fit-summary').innerText(), /输入标记为实测/);
  assert.match(await page.locator('#simulation-view .page-heading p').innerText(), /非整机实测/);
  assert.match(await box.innerText(), /原始观测 · 已逐条核对/);
  assert.match(await box.innerText(), /已核对原文摘要、来源、条件和全部 21 条样本/);
  assert.match(await box.innerText(), /未重新拟合或验证测量过程/);
  assert.doesNotMatch(await box.innerText(), /仅报告声明|原始观测未读取|private|original-only/);
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    assert.ok(await box.evaluate(n => n.scrollWidth <= n.clientWidth));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  await rig.restart({ calibrationObservations: undefined });
  await page.reload();
  await box.filter({ hasText: '原始观测未读取' }).waitFor();
  assert.match(await box.innerText(), /仅报告声明/);
  assert.doesNotMatch(await box.innerText(), /已逐条核对/);
});

test('calibration links separate incomplete, inconsistent, unique and multiple exact rates', async t => {
  const rig = await open(t, 1440, 960, linkFixture(t), '/#/simulation', { tickMs: 0 });
  const { page } = rig;
  const select = key => page.locator('[data-group="' + key + '"]').click();
  const box = page.locator('.fit-bounds');
  const fits = async () => {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.ok(await page.locator('.fit-detail, .fit-bounds, .fit-choice').evaluateAll(nodes =>
      nodes.every(el => el.scrollWidth <= el.clientWidth)));
  };
  for (const width of [1440, 320]) {
    await page.setViewportSize({ width, height: 800 });
    await select('data');
    assert.match(await page.innerText('.fit-transfer'), /5 B · 换向/);
    assert.match(await box.innerText(), /多解 · 5,003,127 个带宽值[\s\S]*下限 72 ns[\s\S]*上限 74 ns/);
    assert.match(await box.innerText(), /中间时长不一定可达/);
    await fits();
    await select('control');
    assert.match(await box.innerText(), /未穷尽/);
    assert.doesNotMatch(await box.innerText(), /预测下限|无精确解/);
    await select('ddr');
    assert.match(await box.innerText(), /无精确解 · 0 个带宽值/);
    assert.doesNotMatch(await box.innerText(), /预测上限|未穷尽/);
    await select('dispatch');
    assert.equal(await box.count(), 0);
  }
  await rig.restart({ simulation: linkFixture(t, true) });
  await page.reload();
  await select('data');
  assert.match(await box.innerText(), /唯一解 · 1 个带宽值/);
  assert.match(await box.innerText(), /报告所选参数有训练误差/);
  assert.match(await box.innerText(), /下限 268,435,456,000,000,001 ns/);
  assert.match(await box.innerText(), /上限 268,435,456,000,000,001 ns/);
  assert.match(await page.innerText('#sim-fit-source'), /未重新拟合/);
  await fits();
  assert.equal(rig.service.router.adapter.history.length, 0);
});

test('calibration compares train and holdout in separate units and cannot select a device', async t => {
  const path = process.env.SIANT_WEBUI_CALIBRATION || calibrationFixture(t).directory;
  const { page, service } = await open(t, 1440, 960, path, '/#/simulation', { tickMs: 0 });
  assert.equal(await page.locator('#source').innerText(), '校准 · 只读');
  assert.match(await page.locator('#simulation-view h1').innerText(), /成本校准/);
  assert.match(await page.locator('#simulation-view .page-heading p').innerText(), /合成样本/);
  assert.equal(await page.locator('[data-scroll="sim-traffic"]').isVisible(), false);
  assert.equal(await page.locator('#tree').isVisible(), false);
  assert.equal(await page.locator('.fit-plot').count(), 2);
  await page.locator('[data-group="op-33-2"]').click();
  await page.locator('.fit-detail h3').filter({ hasText: 'GEMV' }).waitFor();
  await capture(page, 'simulation-calibration');
  await page.locator('#sim-errors select').selectOption('mape');
  assert.equal(await page.locator('[data-group="op-33-2"]').getAttribute('aria-pressed'), 'true');
  assert.match(await page.locator('.fit-detail .chosen').innerText(), /%/);
  await page.locator('[data-group="data"]').click();
  assert.match(await page.locator('.fit-detail').innerText(), /指标 · ns/);
  assert.match(await page.locator('#sim-fit-source').innerText(), /仅报告声明/);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => scrollTo(0, 0));
  await capture(page, 'simulation-calibration-mobile');
  await page.locator('[data-group="data"]').click();
  assert.ok((await page.locator('.fit-detail h3').boundingBox()).y > 52);
  await capture(page, 'simulation-calibration-detail-mobile');
  await page.locator('.fit-back').click();
  assert.equal(await page.locator('.fit-choice:focus').getAttribute('data-group'), 'data');
  await page.locator('#open-side').click();
  await page.locator('[data-scroll="sim-fit-source"]').click();
  assert.equal(await page.locator('#sim-fit-source').isVisible(), true);
  await page.locator('#open-side').click();
  await page.locator('#overview').click();
  await page.locator('#cluster-view').waitFor();
  await page.locator('#connection.connected').filter({ hasText: '服务已连接' }).waitFor();
  assert.equal(await page.locator('#source').innerText(), '模拟数据');
  assert.equal(service.cluster.jobs.length, 0);
  assert.equal(service.router.adapter.history.length, 0);
});

test('REPORT reachability stays separate from execution state on desktop and mobile, then recovers', async t => {
  const { page, service: { cluster, router } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  const state = structuredClone(cluster.get('sim-c').fields.state);
  await page.locator('#sim-c .node').click();
  router.reports.faults.set('sim-c', 'timeout');
  for (let count = 1; count <= 3; count++) {
    await page.locator('#refresh').click();
    await page.locator('#properties').filter({ hasText: count + ' 次 · 阈值 3 次' }).waitFor();
    assert.deepEqual(cluster.get('sim-c').fields.state, state);
    if (count < 3) assert.doesNotMatch(await page.locator('#properties').innerText(), /不可达/);
  }
  await page.locator('#filter').selectOption('unreachable');
  await page.locator('#sim-c .origin').filter({ hasText: '通路不可达' }).waitFor();
  assert.equal(await page.locator('#rows tr:visible').count(), 1);
  assert.equal(await page.locator('#sim-c .badge').innerText(), '就绪');
  assert.match(await page.locator('#properties').innerText(), /未应答/);
  assert.match(await page.locator('#properties').innerText(), /上次状态/);
  await capture(page, 'report-offline');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#router').evaluate(el => el.scrollIntoView({ block: 'center' }));
  await capture(page, 'report-offline-mobile');
  router.reports.faults.clear();
  await page.locator('#refresh').click();
  await page.locator('#sim-c').waitFor({ state: 'hidden' });
  await page.locator('#properties').filter({ hasText: '0 次 · 阈值 3 次' }).waitFor();
  assert.equal(await page.locator('#rows tr:visible').count(), 0);
  assert.equal(cluster.get('sim-c').fields.communication.value, 'online');
});

test('age, REPORT-only state, exact version and update filters use distinct evidence', async t => {
  const { page, service: { cluster, queue } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  const filter = page.locator('#filter');
  cluster.observe('sim-c', 'report', { state: 'RUNNING' });
  await page.locator('#sim-c .work').filter({ hasText: '进度未知' }).waitFor();
  assert.equal(await page.locator('#sim-c progress').isVisible(), false);
  for (const [state, caption] of [['IDLE', '空闲'], ['HALTED', '已停机']]) {
    cluster.observe('sim-c', 'report', { state });
    await filter.selectOption(state);
    await page.locator('#sim-c .badge').filter({ hasText: caption }).waitFor();
    assert.equal(await page.locator('#rows tr:visible').count(), 1);
  }
  await page.locator('#oldest').click();
  assert.equal(await filter.inputValue(), 'all');
  assert.match(await page.locator('#detail-name').innerText(), /MCU 03/);
  await page.locator('#sim-a .node').click();
  await filter.selectOption('unverified');
  await page.locator('#sim-a').waitFor();
  const plan = queue.preview({ profile: 'command', target_ids: ['sim-a'] });
  queue.submit({ preview_id: plan.preview_id, plan_digest: plan.plan_digest, idempotency_key: 'version-filter' });
  await filter.selectOption('pending');
  await page.locator('#sim-a .different').filter({ hasText: '已排队' }).waitFor();
  assert.equal(await page.locator('#rows tr:visible').count(), 1);
  await page.locator('#properties').filter({ hasText: '待完成更新' }).waitFor();
  for (let i = 0; i < 10; i++) queue.tick();
  await page.locator('#sim-a').waitFor({ state: 'hidden' });
  await page.locator('#properties').filter({ hasText: '模拟验证通过' }).waitFor();
  cluster.observe('sim-a', 'diagnostic', { running_input_sha256: 'f'.repeat(64) });
  await filter.selectOption('version');
  await page.locator('#sim-a .different').filter({ hasText: '摘要不符' }).waitFor();
});

test('Host admission separates command evidence from return to service on desktop and mobile', async t => {
  const { page, service: { cluster, router, queue } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  cluster.host.allowAdmission('sim-a', false);
  const plan = queue.preview({ target_ids: ['sim-a', 'sim-b'], profile: 'command' });
  const job = queue.submit({ preview_id: plan.preview_id, plan_digest: plan.plan_digest,
    idempotency_key: 'admission-test' });
  for (let i = 0; i < 12; i++) queue.tick();
  await page.locator('#last-job').filter({ hasText: '待 Host 接纳' }).click();
  await page.locator('#admission-note').waitFor();
  assert.match(await page.locator('#job-summary').innerText(), /调试通路已释放/);
  assert.equal(await page.locator('#review-job').isVisible(), false);
  assert.equal(await page.locator('#retry-job').isVisible(), false);
  assert.equal(await page.locator('#admit-host').isDisabled(), true);
  await page.locator('#admission-ttl').filter({ hasText: '还可用' }).waitFor();
  await capture(page, 'host-admission');
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await page.locator('#jobs').evaluate(el => el.scrollWidth <= el.clientWidth));
  await page.locator('#confirm-host').check();
  await capture(page, 'host-admission-mobile');
  cluster.host.allowAdmission('sim-a', true);
  await page.locator('#admit-host').click();
  await page.locator('#job-summary').filter({ hasText: '已停止后续任务' }).waitFor();
  assert.match(await page.locator('#job-items').innerText(), /模拟 Host 已接纳/);
  assert.equal(queue.get(job.job_id).items[0].writes, 1);
  assert.equal(router.adapter.history.length, 1);
  assert.equal(cluster.get('sim-a').maintenance, false);
});

test('host drain is visible before selection and a later callback cannot reopen the MCU', async t => {
  const { page, service } = await open(t);
  const { cluster, queue, router } = service;
  const binding = cluster.host.submit('sim-a', ['command', 'dma', 'window', 'dependency']);
  const plan = queue.preview({ profile: 'command', target_ids: ['sim-a'] });
  const job = queue.submit({ preview_id: plan.preview_id, plan_digest: plan.plan_digest,
    idempotency_key: 'browser-host-drain' });
  await page.locator('#properties').filter({ hasText: '正在排空' }).waitFor();
  await page.locator('#properties').filter({ hasText: '窗口 1' }).waitFor();
  assert.equal(router.adapter.history.length, 0);
  assert.equal(await page.locator('#metrics [data-state="MAINTENANCE"] b').innerText(), '1');
  assert.equal(await page.locator('#metrics [data-state="RUNNING"] b').innerText(), '0');
  await page.locator('#metrics [data-state="MAINTENANCE"]').click();
  assert.equal(await page.locator('#rows tr:visible').count(), 1);
  await capture(page, 'host-drain');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#detail').evaluate(el => el.scrollIntoView());
  await capture(page, 'host-drain-mobile');
  for (const kind of ['command', 'dma', 'window', 'dependency']) assert.equal(cluster.host.complete(binding, kind), true);
  await page.locator('#occupancy').filter({ hasText: '更新独占' }).waitFor();
  assert.equal(cluster.host.complete(binding, 'window'), false);
  await page.locator('#last-job').filter({ hasText: '已完成' }).waitFor();
  assert.equal(queue.get(job.job_id).status, 'completed');
});

test('route audit requires fresh, explicit confirmation and shows a verified disconnect', async t => {
  const { page, service } = await open(t);
  const { router } = service;
  const b = router.acquire('sim-b', 'console');
  router.release(b, b.token);
  router.adapter.fault = 'wrong_uid';
  assert.throws(() => router.acquire('sim-a', 'console'), { code: 'QUARANTINED' });
  router.adapter.fault = null;
  await page.locator('#router.faulted').waitFor();
  await page.locator('#open-audit').click();
  await page.locator('#audit-recovery input').waitFor();
  assert.match(await page.locator('#audit-identity').innerText(), /DEMO-UID-MISMATCH/);
  assert.equal(await page.locator('#audit-recovery button').isDisabled(), true);
  await capture(page, 'audit');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#audit-recovery input').check();
  assert.equal(await page.locator('#audit-recovery button').isEnabled(), true);
  await capture(page, 'audit-mobile');
  await page.locator('#audit-recovery button').click();
  await page.locator('#audit-events .recovered').waitFor();
  await page.locator('#router:not(.faulted)').waitFor();
  assert.equal(router.status().fault, null);
  assert.equal(await page.locator('#audit-recovery').isVisible(), false);
  await page.getByRole('button', { name: '关闭通路审计' }).click();
});

test('design explorer switches verified runs, metrics and position details without crossing output identities', async t => {
  const real = process.env.SIANT_WEBUI_DESIGN;
  const { page } = await open(t, 1440, 960, real || designFixture(t).directory, '/#/simulation');
  const candidates = page.locator('.design-list button');
  await page.locator('#run-detail .reference-errors').waitFor();
  assert.ok(await candidates.count() >= 2);
  assert.equal(await candidates.first().getAttribute('aria-pressed'), 'true');
  if (real) await capture(page, 'simulation-design');
  await page.getByLabel('比较指标').selectOption('ttft_ns');
  await page.getByLabel('方案分组').selectOption('scale');
  await page.locator('.design-list [data-key="w8-n4-pipe"]').click();
  await page.locator('#run-detail .run-meta h2').filter({ hasText: 'w8-n4-pipe' }).waitFor();
  await page.locator('#run-detail .position-chart button').last().click();
  await page.locator('#run-detail .reference-errors').waitFor();
  assert.match(await page.locator('#run-detail .position-title').innerText(), /位置 7/);
  await page.locator('.design-changes summary').click();
  assert.match(await page.locator('.design-changes').innerText(), /按行分片.*异步合帧/);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByLabel('比较指标').selectOption('tokens_per_second');
  await page.evaluate(() => scrollTo(0, 0));
  if (real) await capture(page, 'simulation-design-mobile');
  if (await page.locator('.design-tools option[value="precision"]').count()) {
    await page.getByLabel('方案分组').selectOption('precision');
    await page.locator('.design-list [data-key="w4-n4-pipe"]').click();
    await page.locator('#run-detail .run-meta h2').filter({ hasText: 'w4-n4-pipe' }).waitFor();
    assert.match(await page.locator('.design-ids').innerText(), /与基线不同/);
    await page.locator('.design-selected').evaluate(el => el.scrollIntoView());
    if (real) await capture(page, 'simulation-design-precision-mobile');
  }
  await page.setViewportSize({ width: 320, height: 850 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test('external CPU coefficients and inherited operations keep provenance visible on mobile', async t => {
  const source = process.env.SIANT_WEBUI_COST;
  const { page } = await open(t, 1440, 930, source || costFixture(t).directory, '/#/simulation');
  const panel = page.locator('#sim-cost');
  assert.match(await panel.innerText(), /外部合成参数/);
  assert.match(await panel.innerText(), /GEMV · 2/);
  assert.equal(await panel.locator('tbody tr').count(), 2);
  await panel.locator('.cost-inherited summary').click();
  assert.equal(await panel.locator('.cost-inherited span').count(), 20);
  const frame = () => panel.evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 66));
  await frame();
  if (source) await capture(page, 'simulation-cost');
  await page.setViewportSize({ width: 390, height: 844 });
  await frame();
  if (source) await capture(page, 'simulation-cost-mobile');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
});

test('fitted CPU times never imply an end-to-end board measurement', async t => {
  const { page } = await open(t, 390, 844, costFixture(t, 'fitted').directory, '/#/simulation');
  assert.match(await page.locator('#simulation-view .page-heading').innerText(), /CPU 拟合.*非硬件实测/);
  assert.match(await page.locator('#sim-cost').innerText(), /外部拟合参数/);
  assert.doesNotMatch(await page.locator('#sim-cost').innerText(), /private|provenance/);
});

test('long context pages keep a fixed row count and reject stale runs during navigation', async t => {
  const source = process.env.SIANT_WEBUI_CONTEXT;
  const { page } = await open(t, 1440, 940, source || longFixture(t).directory, '/#/simulation');
  const select = page.locator('.context-controls select');
  const chart = page.locator('.position-chart button[data-position]');
  const title = page.locator('.position-title h3');
  await page.locator('.reference-errors').waitFor();
  assert.equal(await chart.count(), 16);
  assert.equal(await select.locator('option').count(), 32);
  await page.locator('.context-controls .text').click();
  await title.filter({ hasText: '位置 511 ' }).waitFor();
  await page.locator('.reference-errors').waitFor();
  assert.equal(await select.inputValue(), '31');
  assert.equal(await chart.count(), 16);
  assert.match(await page.locator('.model-steps').innerText(), /512 \/ 512 个位置/);
  const frame = () => page.locator('#sim-steps').evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 67));
  await frame();
  if (source) await capture(page, 'simulation-context');
  await page.setViewportSize({ width: 390, height: 844 });
  await frame();
  await page.waitForFunction(() => {
    const plot = document.querySelector('.position-chart').getBoundingClientRect();
    const current = document.querySelector('.position-chart [aria-pressed=true]').getBoundingClientRect();
    return current.top >= plot.top && current.bottom <= plot.bottom;
  });
  if (source) await capture(page, 'simulation-context-mobile');
  await page.locator('.context-controls button').first().click();
  await title.filter({ hasText: '位置 480 ' }).waitFor();
  await page.route('**/positions/7', async route => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({ response, json: { ...data, read_id: 'different' } });
  }, { times: 1 });
  await select.selectOption('7');
  await page.locator('.context-retry').click();
  await title.filter({ hasText: '位置 112 ' }).waitFor();
  await select.selectOption('0');
  await title.filter({ hasText: '位置 0 ' }).waitFor();
  assert.equal(await chart.count(), 16);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test('digest-only ledger keeps long SHA values bounded and marks raw frames unavailable', async t => {
  const source = process.env.SIANT_WEBUI_LEDGER;
  const { page } = await open(t, 390, 844, source || ledgerFixture(t).directory, '/#/simulation');
  await page.locator('.batch-ledger summary').click();
  await page.locator('.position-ledger summary').click();
  assert.match(await page.locator('.batch-ledger').innerText(), /未保留可回放/);
  assert.match(await page.locator('.position-ledger').innerText(), /SHA-256 [a-f0-9]{64}/);
  await page.locator('.batch-ledger').evaluate(el => el.scrollIntoView());
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  if (source) await capture(page, 'simulation-ledger-mobile');
});

test('paired decoder describes its node groups and window count', async t => {
  const path = process.env.SIANT_WEBUI_PAIRED;
  const f = decoderFixture(t);
  for (const obj of [f.manifest.experiment, f.summary]) Object.assign(obj, { schedule: 'paired', windows_per_node: 2 });
  const { page } = await open(t, 390, 844, path ? path + '-smol-4-w8a8' : f.write(), '/#/simulation');
  assert.match(await page.locator('.run-flags').innerText(), /成对并行/);
  assert.match(await page.locator('#sim-model').innerText(), /每组 2 个节点/);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test('two-window decoder shows asynchronous scheduling and separate control frames', async t => {
  const real = process.env.SIANT_WEBUI_PIPELINE;
  const f = decoderFixture(t);
  Object.assign(f.manifest.experiment, { schedule: 'pipeline', windows_per_node: 2 });
  Object.assign(f.summary, { schedule: 'pipeline', windows_per_node: 2, submitted_batches: 120000,
    mcu_request_frames: 48000, control_request_frames: 72000, mcu_instructions: 190000 });
  const { page } = await open(t, 1440, 960, real || f.write(), '/#/simulation');
  assert.match(await page.locator('.run-flags').innerText(), /异步合帧/);
  assert.match(await page.locator('.run-flags').innerText(), /每节点 2 个窗口/);
  await page.locator('.model-output summary').filter({ hasText: '调度开销' }).click();
  assert.match(await page.locator('#sim-model').innerText(), /控制请求帧/);
  if (real) await capture(page, 'simulation-pipeline');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#sim-model').evaluate(el => el.scrollIntoView());
  if (real) await capture(page, 'simulation-pipeline-mobile');
});

test('row-fitted decoder exposes W4 steps independently of channel scaling', async t => {
  const source = process.env.SIANT_WEBUI_ROW_W4A8 || rowFixture(t).attach();
  const { page } = await open(t, 1440, 960, source, '/#/simulation');
  const identity = page.locator('.model-id');
  await identity.locator('summary').filter({ hasText: 'W4 逐行拟合' }).click();
  assert.match(await identity.innerText(), /拟合步长/);
  assert.match(await identity.innerText(), /row-symmetric-rne-fitted-w4-v1/);
  assert.match(await identity.innerText(), /独立参考与清单/);
  assert.doesNotMatch(await identity.innerText(), /缩放指数|通道均衡/);
  assert.equal(await identity.locator('code').count(), 3);
  await identity.evaluate(el => el.scrollIntoView({ block: 'center' }));
  await capture(page, 'simulation-row-fit');
  await page.setViewportSize({ width: 390, height: 844 });
  await identity.evaluate(el => el.scrollIntoView({ block: 'center' }));
  await capture(page, 'simulation-row-fit-mobile');
});

test('balanced decoder variant identifies the archived calibration, scaling and source digests without reading weights', async t => {
  const real = process.env.SIANT_WEBUI_CHANNEL_W8A8;
  const { page } = await open(t, 1440, 960, real || channelFixture(t).attach(), '/#/simulation');
  const model = page.locator('.model-id');
  await model.locator('summary').filter({ hasText: '通道均衡 v1' }).click();
  const details = model.locator('.model-conversion');
  assert.match(await details.innerText(), /网页未读取权重/);
  assert.match(await details.innerText(), /独立参考与清单/);
  assert.equal(await details.locator('code').count(), 3);
  for (const hash of await details.locator('code').allTextContents()) assert.match(hash, /^[a-f0-9]{64}$/);
  await model.evaluate(el => el.scrollIntoView({ block: 'center' }));
  await capture(page, 'simulation-balanced');
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await model.evaluate(el => el.scrollIntoView({ block: 'center' }));
    assert.ok(await model.evaluate(el => el.scrollWidth <= el.clientWidth));
    if (width === 390) await capture(page, 'simulation-balanced-mobile');
  }
});

test('decoder execution without a reference exposes layer batches without a verdict', async t => {
  const real = process.env.SIANT_WEBUI_DECODER;
  const { page } = await open(t, 1440, 960, real || decoderFixture(t).directory, '/#/simulation');
  await page.locator('.reference-batches:not(.position-ledger) summary').click();
  assert.equal(await page.locator('.reference-grid .model-stat').count(), 30);
  assert.match(await page.locator('.run-stats').innerText(), /未独立验证/);
  assert.doesNotMatch(await page.locator('#simulation-view').innerText(), /校验通过|最大绝对误差/);
  assert.equal(await page.locator('.model-layers').count(), 0);
  if (real) await capture(page, 'simulation-decoder');
});

test('decoder independent verification uses field aggregates, not per-layer precision claims', async t => {
  const real = process.env.SIANT_WEBUI_REFERENCE;
  const { page } = await open(t, 1440, 960, real || decoderFixture(t).attach(), '/#/simulation');
  await page.locator('.reference-errors').waitFor();
  assert.match(await page.locator('.run-stats').innerText(), /独立参考校验/);
  assert.equal(await page.locator('.reference-errors .model-stat').count(), 8);
  await page.locator('.position-chart button').last().click();
  await page.locator('.reference-errors').waitFor();
  assert.equal(await page.locator('.model-layers').count(), 0);
  assert.match(await page.locator('.reference-details').innerText(), /binary32/);
  if (real) {
    await capture(page, 'simulation-reference');
    const traffic = page.locator('.model-output summary').filter({ hasText: '权重流量与 CPU 负载' });
    await traffic.click();
    await page.evaluate(() => scrollTo(0, 0));
    await capture(page, 'simulation-reference-overview');
    await traffic.click();
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('.reference-batches:not(.position-ledger) summary').click();
  await page.locator('#sim-steps').evaluate(el => el.scrollIntoView());
  assert.equal(await page.locator('.reference-grid .model-stat').count(), 30);
  if (real) await capture(page, 'simulation-reference-mobile');
  await page.setViewportSize({ width: 320, height: 860 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test('model position selection rejects a late response and displays the right producer on mobile', async t => {
  const real = process.env.SIANT_WEBUI_MODEL;
  const { page } = await open(t, 1440, 960, real || modelFixture(t).directory, '/#/simulation');
  const rows = page.locator('.model-layers tbody tr');
  await rows.nth(1).waitFor();
  assert.equal(await rows.count(), 2);
  assert.match(await page.locator('#sim-model').innerText(), /含共享 DDR/);
  const old = await rows.nth(1).locator('td:last-child').innerText();
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  await page.route('**/simulation/validation/1', async route => {
    const response = await route.fetch();
    await delayed;
    await route.fulfill({ response });
  });
  const moving = page.waitForRequest('**/simulation/validation/1');
  await page.locator('.position-chart button').nth(1).click();
  await moving;
  await page.locator('.position-chart button').nth(3).click();
  await rows.nth(1).waitFor();
  const latest = await rows.nth(1).locator('td:last-child').innerText();
  assert.notEqual(latest, old);
  const complete = page.waitForResponse('**/simulation/validation/1');
  release();
  await complete;
  assert.match(await page.locator('.position-title').innerText(), /位置 3/);
  assert.equal(await rows.nth(1).locator('td:last-child').innerText(), latest);
  if (real) {
    assert.equal(await page.locator('.model-output').count(), 0);
    await capture(page, 'simulation-model');
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#sim-steps').evaluate(el => el.scrollIntoView());
  assert.equal(await page.locator('.model-layers thead').isVisible(), true);
  assert.equal(await rows.nth(1).locator('td:last-child').isVisible(), true);
  assert.equal(await rows.nth(1).locator('td:last-child').innerText(), latest);
  if (real) await capture(page, 'simulation-model-mobile');
  if (real && await page.locator('#sim-timeline').count()) {
    await page.locator('#sim-timeline summary').click();
    await page.locator('.timeline-board').waitFor();
    assert.match(await page.locator('.event-info').innerText(), /阶段/);
  }
});

test('model Timing labels replay, excludes numerics and never loads layers', async t => {
  const matrix = process.env.SIANT_WEBUI_MATRIX;
  const dir = matrix ? matrix + '/tiny-zero-w8a8-timing' : modelFixture(t, 'timing').directory;
  const { page } = await open(t, 390, 844, dir, '/#/simulation');
  const details = [];
  page.on('request', req => { if (req.url().includes('/simulation/validation/')) details.push(req.url()); });
  const report = page.locator('#simulation-view');
  assert.match(await report.innerText(), /回放速率/);
  assert.doesNotMatch(await report.innerText(), /误差|数值通过|生成 ID|生成速率|atol/);
  await page.locator('.model-output summary').click();
  assert.equal(await page.locator('.model-output .model-stat').count(), 2);
  await page.locator('.position-chart button').nth(3).click();
  assert.equal(await page.locator('.model-layers').count(), 0);
  assert.deepEqual(details, []);
  await page.evaluate(() => scrollTo(0,0));
  if (matrix) await capture(page, 'simulation-model-replay-mobile');
});

test('Qwen four-way selection keeps reference scope, frame comparison and traffic apart from timed runs', async t => {
  const report = process.env.SIANT_WEBUI_QWEN || qwenFixture(t).directory;
  const { page, service } = await open(t, 1440, 990, report, '/#/simulation', { tickMs: 0 });
  const cards = page.locator('.qw-choices button');
  await cards.first().waitFor();
  assert.equal(await cards.count(), 4);
  assert.equal(await page.locator('#sim-nodes').count(), 0);
  const root = page.locator('.qw-report');
  assert.match(await root.innerText(), /无仿真时钟/);
  assert.doesNotMatch(await root.innerText(), /虚拟耗时|生成速率|TTFT/);
  assert.match(await root.innerText(), /独立参考通过/);
  assert.match(await root.innerText(), /未重新读取 logits/);
  await cards.nth(1).click();
  assert.match(await page.locator('.qw-comparison').innerText(), /输出摘要和 ID 一致/);
  assert.match(await page.locator('#qw-output .run-heading').innerText(), /W8A8 · 分组/);
  await capture(page, 'simulation-qwen');
  await page.setViewportSize({ width: 390, height: 844 });
  await cards.last().click();
  assert.match(await page.locator('#qw-output .run-heading').innerText(), /W4A8 · 分组/);
  await page.evaluate(() => window.scrollTo(0,0));
  await capture(page, 'simulation-qwen-mobile');
  await page.locator('#qw-ops details').last().locator('summary').click();
  await page.locator('#qw-ops').evaluate(el => el.scrollIntoView({ block: 'start' }));
  await capture(page, 'simulation-qwen-ops-mobile');
  assert.equal(service.router.adapter.history.length, 0);
});

test('Qwen long records expose every input, selection and feedback with keyboard and mobile navigation', async t => {
  const source = process.env.SIANT_WEBUI_QWEN_GREEDY;
  const paths = source ? [source + '/w8a8', source + '/w4a8'] : [longQwen(t).directory];
  for (const dir of paths) {
    const raw = JSON.parse(await readFile(dir + '/result.json', 'utf8'));
    const { page, base, service } = await open(t, 1440, 980, dir, '/#/simulation', { tickMs: 0 });
    const [run] = (await (await fetch(base + '/api/v1/simulation')).json()).entries;
    const output = page.locator('#qw-output');
    const panel = output.locator('.qw-positions');
    await panel.waitFor();
    assert.match(await panel.innerText(), /选词 508 次 · 反馈 507 次/);
    if (source) {
      assert.match(await output.innerText(), /参考档字段一致/);
      assert.match(await output.innerText(), /未核对外部指定的参考档摘要，未读取或重算 logits/);
      assert.doesNotMatch(await output.innerText(), /独立参考通过|无独立参考/);
      assert.ok((await page.locator('#qw-ops').textContent()).includes(run.greedy_reference.report_sha256));
    } else assert.match(await output.innerText(), /无独立参考/);
    const jump = panel.getByRole('spinbutton', { name: '位置编号' });
    const current = panel.locator('tr[aria-current=true]');
    const buttons = panel.locator('.qw-pages button');
    for (const [width, height] of [[1440, 980], [320, 660]]) {
      await page.setViewportSize({ width, height });
      await buttons.first().evaluate(b => b.click());
      assert.equal(await panel.locator('tbody tr').count(), 16);
      assert.ok(await buttons.nth(1).isDisabled());
      const rows = await panel.evaluate(el => {
        const next = el.querySelectorAll('.qw-pages button')[2], rows = [];
        for (let i = 0; i < 32; i++) {
          for (const r of el.querySelectorAll('tbody tr')) rows.push([...r.cells].map(c => c.textContent));
          if (next.disabled) break;
          next.click();
        }
        return rows;
      });
      assert.equal(rows.length, 512);
      for (const [i, cells] of rows.entries()) {
        assert.deepEqual(cells.slice(0, 3), [i, raw.input_ids[i], raw.top1[i]].map(String));
        assert.equal(cells[3], i < 4 ? '仅预填' : i === 511 ? '末词未反馈' : '反馈至 ' + (i + 1));
      }
      assert.ok(await buttons.nth(2).isDisabled());
      await jump.fill('4');
      for (const [key, pos] of [['Enter', 4], ['ArrowDown', 3], ['ArrowUp', 4], ['PageDown', 20],
        ['PageUp', 4], ['Home', 0], ['End', 511]]) {
        await jump.press(key);
        assert.equal(await current.locator('th').textContent(), String(pos));
        assert.ok(await jump.evaluate(el => el === document.activeElement));
      }
      assert.ok(await current.evaluate(el => el.getBoundingClientRect().bottom <= innerHeight + 1));
      await jump.fill('512');
      await jump.press('Enter');
      assert.equal(await current.locator('th').textContent(), '511');
      assert.equal(await jump.evaluate(el => el.validity.rangeOverflow), true);
      const summary = panel.locator('summary');
      await summary.press('Enter');
      assert.deepEqual(await panel.locator('textarea').evaluateAll(fields => fields.map(f => f.readOnly && f.value)),
        [raw.prompt_ids, raw.input_ids, raw.generated_ids, raw.top1].map(ids => ids.join(' ')));
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth));
      await summary.press('Enter');
    }
    assert.equal(service.cluster.cursor, 0n);
    assert.equal(service.router.adapter.history.length, 0);
  }
});

test('Qwen short greedy reports keep chips and a partial last page never implies a prefill selection', async t => {
  const { page, restart } = await open(t, 320, 660, longQwen(t, 32).directory, '/#/simulation', { tickMs: 0 });
  await page.locator('#qw-output .qw-generated').waitFor();
  assert.equal(await page.locator('.qw-positions').count(), 0);
  assert.equal(await page.locator('.qw-generated b').count(), 28);
  await restart({ simulation: longQwen(t, 33, true).directory });
  await page.reload();
  const panel = page.locator('.qw-positions');
  await panel.getByText('末页', { exact: true }).click();
  assert.equal(await panel.locator('tbody tr').count(), 1);
  assert.match(await panel.innerText(), /仅预填，无生成/);
  assert.equal(await panel.locator('tbody tr td').last().textContent(), '仅预填');
});

test('Qwen prefix reports verified rollback and per-layer work without logits claims', async t => {
  const report = process.env.SIANT_WEBUI_QWEN_RETRY || qwenFixture(t, true).directory;
  const { page } = await open(t, 1440, 990, report, '/#/simulation', { tickMs: 0 });
  await page.locator('.qw-abort').filter({ hasText: '已验证回滚' }).waitFor();
  assert.equal(await page.locator('.qw-choices').count(), 0);
  const output = page.locator('#qw-output');
  assert.doesNotMatch(await output.innerText(), /生成 ID|独立参考通过/);
  await output.locator('summary').click();
  assert.equal(await output.locator('.qw-list > div').count(), 25);
  await capture(page, 'simulation-qwen-prefix');
});

test('primary timing chart selects per-node intervals and includes Host dispatch without changing device state', async t => {
  const report = process.env.SIANT_WEBUI_HOST ? process.env.SIANT_WEBUI_HOST + '/p3' : metricsFixture(t).directory;
  const { page, service } = await open(t, 1440, 990, report, '/#/simulation', { tickMs: 0 });
  const causes = page.locator('.run-causes');
  await causes.waitFor();
  assert.equal(await causes.locator('.cause-track').count(), 5);
  assert.equal(await causes.locator('.cause-legend div').count(), 9);
  assert.equal(await causes.locator('[aria-pressed=true] strong').innerText(), '全体节点');
  assert.match(await page.locator('.run-accounting').innerText(), /400\s*ns/);
  await causes.evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 70));
  await capture(page, 'simulation-causes');
  await page.setViewportSize({ width: 390, height: 844 });
  await causes.locator('.cause-track').nth(3).click();
  assert.match(await causes.locator('.cause-detail').innerText(), /节点 2 · 合计/);
  await causes.evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 60));
  await capture(page, 'simulation-causes-mobile');
  await page.locator('.run-node').first().locator('summary').click();
  assert.match(await page.locator('.run-node').first().innerText(), /AXI 有效/);
  await page.locator('#sim-timeline summary').click();
  await page.locator('.timeline-lane').filter({ hasText: 'Host 派发' }).first().waitFor();
  assert.equal(service.router.adapter.history.length, 0);
});

test('startup timeout distinguishes completed work from an interrupted reply', async t => {
  const { page } = await open(t, 390, 844, startupTimeout(t).directory, '/#/simulation', { tickMs: 0 });
  const failure = page.locator('.run-overview .run-failure');
  assert.match(await failure.innerText(), /启动探测.*批次 0.*已完成 1 条指令.*UART RX 被超时截断/);
  assert.match(await page.locator('.model-metrics').innerText(), /探测失败/);
  await page.locator('#sim-timeline summary').click();
  await page.locator('#sim-timeline rect.interrupted').click();
  assert.match(await page.locator('.event-detail').innerText(), /观测截止/);
  assert.match(await page.locator('.event-info').innerText(), /超时截断，尚未完成/);
  assert.doesNotMatch(await page.locator('.event-info').innerText(), /位置 |原计划结束/);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
});

test('startup timeout without resource observations identifies only the reported transaction', async t => {
  const { page } = await open(t, 390, 844, startupTimeout(t, 'decoder').directory, '/#/simulation', { tickMs: 0 });
  const note = await page.locator('.run-overview .run-failure').innerText();
  assert.match(note, /启动探测.*批次 0.*序号 0.*已完成 1 条指令.*缺少逐段观测/);
  assert.doesNotMatch(note, /被超时截断/);
  assert.equal(await page.locator('#sim-timeline').count(), 0);
});

test('startup timeout preserves subpixel CPU cutoffs and does not claim a completed reset', async t => {
  const f = startupTimeout(t);
  Object.assign(f.result, { status: 'TIMEOUT', stage: 'reset', stop_reason: 'reset', instructions: 0,
    sim_time_ns: 173400, response_frames: 0, response_bytes: 0, command_bytes: 52 });
  Object.assign(f.result.nodes[0], { cpu_busy_ns: 66, uart_busy_ns: 173334, end_ns: 173400 });
  f.manifest.experiment.timeout_ns = 173400;
  f.traceEvents.pop();
  const cpu = f.traceEvents.at(-1);
  cpu.dur = 0.066;
  Object.assign(cpu.args, { end_ns: 173400, incomplete: true });
  const { page } = await open(t, 390, 844, f.save(), '/#/simulation', { tickMs: 0 });
  assert.match(await page.locator('.run-overview .run-failure').innerText(), /启动复位.*已完成 0 条指令.*CPU 被超时截断/);
  assert.match(await page.locator('.model-metrics').innerText(), /复位失败/);
  await page.locator('#sim-timeline summary').click();
  await page.locator('#sim-timeline [data-channel="uart_tx"]').click();
  await page.locator('#sim-timeline rect.interrupted').click();
  assert.match(await page.locator('.event-detail').innerText(), /66 ns/);
  assert.match(await page.locator('.event-info').innerText(), /超时截断，尚未完成/);
});

test('resource timeline keeps round identity, exact intervals and keyboard navigation', async t => {
  const real = process.env.SIANT_WEBUI_ROUNDS;
  const { page } = await open(t, 1440, 960, real || rounds(t).directory, '/#/simulation');
  const selector = page.locator('.round-picker select');
  assert.equal(await selector.inputValue(), '3');
  await selector.selectOption('1');
  await page.locator('.run-flags').filter({ hasText: '第 1 次执行' }).waitFor();
  await page.locator('#sim-timeline summary').click();
  await page.locator('.timeline-board').waitFor();
  const plot = page.locator('.timeline-lane.active');
  const status = page.locator('.event-choice b');
  assert.match(await status.innerText(), /CPU.*1 \//);
  await plot.locator('svg').press('ArrowRight');
  assert.match(await status.innerText(), /CPU.*2 \//);
  await page.getByRole('button', { name: '上一段' }).click();
  await page.getByLabel('时间线缩放').selectOption('16');
  assert.equal(await page.locator('.timeline-tools input').isEnabled(), true);
  await page.locator('#sim-timeline').evaluate(el => el.scrollIntoView());
  if (real) await capture(page, 'simulation-timeline');
  await page.getByLabel('时间线范围').selectOption('3');
  await page.getByLabel('时间线缩放').selectOption('4');
  assert.match(await status.innerText(), /N3/);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#sim-timeline').evaluate(el => el.scrollIntoView());
  if (real) await capture(page, 'simulation-timeline-mobile');
  await page.setViewportSize({ width: 320, height: 640 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await selector.selectOption('2');
  await page.locator('.run-flags').filter({ hasText: '第 2 次执行' }).waitFor();
  assert.equal(await page.locator('.event-detail').count(), 0);
});

test('restarting with a same-name simulation cannot mix the old comparison with new details', async t => {
  // Both archives are valid in isolation and reuse every ID and virtual duration.
  const a = sweep(t), b = sweep(t, true, 2500000);
  const { page, base, restart } = await open(t, 390, 844, a.directory, '/#/simulation');
  const wait = page.locator('.pair-line').filter({ hasText: 'DDR 累计等待' }).locator('.picked');
  await page.locator('#run-detail .run-meta').waitFor();
  assert.equal(await wait.innerText(), '0.050 ms');
  assert.equal(await restart({ simulation: b.directory }), base);
  await page.locator('[data-run="serial-1"]').press('Enter');
  await page.locator('#run-detail .run-meta, #simulation-report > .run-empty').first().waitFor();
  assert.equal(await page.locator('#sim-traffic').count(), 0);
  assert.equal(await page.locator('.compare-cost').count(), 0);
  assert.match(await page.locator('#simulation-report').innerText(), /重读摘要/);
  assert.equal(await page.locator('#connection.connected').count(), 0);
  assert.ok(await page.locator('#read-report').evaluate(el => el === document.activeElement));
  await page.keyboard.press('Enter');
  await page.locator('#run-detail .run-meta').waitFor();
  assert.equal(await wait.innerText(), '2.500 ms');
  await page.locator('[data-run="serial-1"]').press('Enter');
  await page.locator('.run-meta h2').filter({ hasText: 'serial-1' }).waitFor();
  assert.match(await page.locator('#sim-traffic').innerText(), /2\.500\s+ms/);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test('a late timeline from a replaced service cannot invalidate a newer reread', async t => {
  const { page, restart } = await open(t, 1240, 840, rounds(t).directory, '/#/simulation');
  const toggle = page.locator('#sim-timeline summary');
  await toggle.waitFor();
  await restart({ simulation: rounds(t).directory });
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const timeline = '**/api/v1/simulation/timeline';
  await page.route(timeline, async route => {
    const response = await route.fetch();
    await held;
    await route.fulfill({ response });
  }, { times: 1 });
  const pending = page.waitForRequest(timeline);
  const late = page.waitForResponse(timeline);
  await toggle.press('Enter');
  await pending;
  try {
    await page.locator('#read-report').press('Enter');
    await page.locator('#sim-timeline:not([open]) summary').waitFor();
  } finally {
    release();
  }
  await (await late).finished();
  await toggle.press('Enter');
  await page.locator('.timeline-board').waitFor();
  assert.equal(await page.locator('#connection.connected').count(), 1);
  assert.equal(await page.locator('.round-picker select').inputValue(), '3');
});

test('comparison switches among eight diagnostics without mixing selected resources', async t => {
  const real = process.env.SIANT_WEBUI_COMPARISON;
  const { page, service } = await open(t, 1440, 960, real || sweep(t).directory, '/#/simulation');
  await page.locator('#run-detail .run-node').first().waitFor();
  assert.equal(await page.locator('.compare-group button').count(), 8);
  assert.equal(await page.locator('#run-detail .run-node').count(), 4);
  if (real) await capture(page, 'simulation-comparison');
  await page.locator('[data-run="serial-1"]').click();
  await page.locator('.run-meta h2').filter({ hasText: 'serial-1' }).waitFor();
  assert.equal(await page.locator('.run-node').count(), 1);
  await page.getByLabel('对比指标').selectOption('speedup');
  assert.match(await page.locator('[data-run="pipeline-1"] b').innerText(), /1\.00×/);
  await page.locator('[data-run="pipeline-8"]').click();
  await page.locator('.run-meta h2').filter({ hasText: 'pipeline-8' }).waitFor();
  assert.match(await page.locator('.pair-note').innerText(), /16 个窗口.*预算不同/);
  assert.equal(await page.locator('.run-node').count(), 8);
  assert.equal(await page.locator('#tree details').count(), 0);
  await page.setViewportSize({ width: 390, height: 844 });
  if (real) await capture(page, 'simulation-comparison-mobile');
  await page.setViewportSize({ width: 320, height: 640 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.equal(service.cluster.jobs.length, 0);
});

test('P3 report is independent of device inventory on desktop and mobile', async t => {
  // Point this offline test at an actual four-node full-mode P3 run for evidence.
  const real = process.env.SIANT_WEBUI_P3;
  const directory = real || fixture(t).directory;
  const { page, base, service } = await open(t, 1440, 960, directory);
  await page.locator('#B01 input').check();
  await page.locator('#tree-sim-c').click();
  await page.locator('#refresh').click();
  await page.locator('#notice').waitFor();
  const requests = [];
  service.server.on('request', req => { if (req.url.startsWith('/api/')) requests.push(req.url); });
  await page.locator('#open-simulation').click();
  await page.locator('.run-node').first().waitFor();
  assert.equal(await page.locator('.run-node').count(), 4);
  assert.equal(await page.locator('#tree, #open-jobs, #open-terminal, #dashboard, #notice').evaluateAll(els =>
    els.every(el => !el.getClientRects().length)), true);
  assert.match(await page.locator('#simulation-view').innerText(), /合成参数.*非硬件实测/);
  assert.match(await page.locator('.run-stats').innerText(), /通过/);
  assert.equal(await page.locator('.run-node progress').count(), 8);
  if (real) await capture(page, 'simulation');
  await page.locator('.run-node summary').first().click();
  await page.getByText('AXI 峰值').first().waitFor();
  await page.locator('#read-report').click();
  await page.locator('.run-node').first().waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await page.locator('.run-node').first().waitFor();
  if (real) await capture(page, 'simulation-mobile');
  await page.locator('.run-node summary').first().click();
  await page.setViewportSize({ width: 320, height: 640 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.deepEqual(requests, Array(3).fill('/api/v1/simulation'));
  assert.equal(page.url(), base + '/#/simulation');
  await page.locator('#open-side').click();
  await page.locator('#overview').click();
  await page.locator('#rows tr:visible').first().waitFor();
  await page.locator('#connection.connected').waitFor();
  assert.equal(await page.locator('#rows tr:visible').count(), 5);
  assert.equal(await page.locator('.run-node:visible').count(), 0);
  assert.equal(service.cluster.jobs.length, 0);
});

test('Timing suppresses numeric output and unconfigured services describe the offline CLI', async t => {
  const { page, base } = await open(t, 390, 844, fixture(t, 'timing').directory, '/#/simulation');
  assert.match(await page.locator('.run-stats').innerText(), /仅时序/);
  assert.doesNotMatch(await page.locator('#simulation-view').innerText(), /通过|精度/);
  assert.equal(await page.locator('#tree details').count(), 0);
  const empty = createManager({ tickMs: 0 });
  const origin = await empty.start(0);
  t.after(() => empty.stop());
  await page.goto(origin + '/#/simulation');
  assert.match(await page.locator('.run-empty').innerText(), /--simulation/);
  await page.goto(base + '/#/simulation');
  await page.locator('.run-node').first().waitFor();
});

test('desktop renders 4 boards and 5 unique MCUs, filters, drills down and updates', async t => {
  const { page } = await open(t);
  const rows = page.locator('#rows tr:visible');
  assert.equal(await page.locator('#tree details').count(), 4);
  assert.equal(await rows.count(), 5);
  await capture(page, 'desktop');
  await page.locator('#B01 summary > span').click();
  assert.equal(await page.locator('#B01 summary small').innerText(), '1 运行中 · 1 就绪');
  await page.locator('#B01 summary > span').click();
  await page.locator('#B01 input').check();
  await page.locator('#sim-a input').check();
  await page.locator('#select-all').check();
  assert.match(await page.locator('#selection').innerText(), /已选 5 颗/);
  await page.locator('#metrics [data-state="FAULT"]').click();
  assert.equal(await rows.count(), 1);
  assert.match(await rows.innerText(), /HAZARD/);
  await page.locator('#filter').selectOption('version');
  assert.match(await rows.innerText(), /cmd.041/);
  await page.locator('#tree-sim-d').click();
  assert.match(await page.locator('#properties').innerText(), /过期/);
  assert.equal(await page.locator('#refresh').isDisabled(), true);
  await page.locator('#raw').click();
  assert.match(await page.locator('#data-dialog pre').innerText(), /"source": "report"/);
  await page.keyboard.press('Escape');
  await page.locator('#snapshot').click();
  await page.locator('#connection.connected').waitFor();
  assert.equal(await rows.count(), 5);
  assert.equal(await page.locator('#sim-d .firmware').innerText(), '未知');
  const progress = await page.locator('#sim-a progress').getAttribute('value');
  await page.waitForFunction(p => document.querySelector('#sim-a progress').value !== Number(p), progress);
});

test('mobile device tree, search and detail fit at 390 px', async t => {
  const { page } = await open(t, 390, 844);
  await capture(page, 'mobile');
  await page.locator('#open-side').click();
  await page.locator('#tree-sim-e').click();
  assert.match(await page.locator('#detail-name').innerText(), /MCU 04/);
  await page.locator('#query').fill('B04');
  assert.equal(await page.locator('#rows tr:visible').count(), 1);
  await page.locator('#query').fill('不存在');
  assert.equal(await page.locator('#empty').isVisible(), true);
  await page.locator('#clear-filter').click();
  await page.setViewportSize({ width: 320, height: 640 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test('idle browser keeps one socket across watchdog periods and shows expired device data', async t => {
  const { page, service } = await open(t, 1280, 920, undefined, '', { tickMs: 0, heartbeatMs: 200 });
  let connections = 0;
  service.server.on('upgrade', () => connections++);
  await page.clock.install();
  const connected = page.waitForEvent('websocket');
  await page.reload();
  const ws = await connected;
  await page.locator('#connection.connected').waitFor();
  const start = Date.now();
  service.cluster.clock = () => start + 7000;
  for (let i = 0; i < 4; i++) {
    await ws.waitForEvent('framereceived', { predicate: frame => JSON.parse(frame.payload).event_type === 'heartbeat' });
    await page.clock.fastForward(4000);
  }
  assert.equal(connections, 1);
  assert.equal(ws.isClosed(), false);
  assert.equal(service.cluster.cursor, 0n);
  await page.locator('#sim-a .badge').filter({ hasText: '数据过期' }).waitFor();
});

test('browser keeps old values offline, replays an interruption and refreshes on service change', async t => {
  const { page, service } = await open(t);
  const { server, cluster } = service;
  let socket, snapshots = 0;
  server.on('upgrade', (_, next) => { socket = next; });
  server.on('request', req => { if (req.url === '/api/v1/snapshot') snapshots++; });
  await page.locator('#snapshot').click();
  await page.locator('#connection.connected').waitFor();
  assert.equal(snapshots, 1);

  const disconnect = async () => {
    socket.destroy();
    await page.locator('#warning').waitFor();
    assert.equal(await page.locator('#rows tr').count(), 5);
    assert.equal(await page.locator('#refresh').isDisabled(), true);
  };
  await disconnect();
  cluster.hostTick('sim-a');
  await page.locator('#connection.connected').waitFor();
  assert.equal(snapshots, 1);
  await disconnect();
  for (let i = 0; i < cluster.historySize + 2; i++) cluster.hostTick('sim-b');
  await page.locator('#connection.connected').waitFor();
  await page.locator('#notice').filter({ hasText: /事件 [0-9]+–[0-9]+ 已过期/ }).waitFor();
  assert.equal(snapshots, 2);
  await disconnect();
  cluster.serviceId = 'new-service';
  await page.locator('#connection.connected').waitFor();
  assert.equal(snapshots, 3);
  assert.equal(await page.locator('#rows tr').count(), 5);
});

test('two pages share one writer, isolate logs and drafts, and render raw console bytes', async t => {
  const { page, base, service } = await open(t);
  const other = await page.context().newPage();
  other.setDefaultTimeout(5000);
  await other.goto(base);
  await other.locator('#connection.connected').waitFor();
  await page.locator('#open-terminal').click();
  await page.locator('#terminal-target').selectOption('sim-b');
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  assert.equal(await page.locator('#confirmed').innerText(), 'MCU 01');
  assert.equal(await page.locator('#terminal-target').isDisabled(), true);
  await other.locator('#open-terminal').click();
  await other.getByText(/MCU 01 正独占/).waitFor();
  assert.equal(await other.locator('#acquire').isDisabled(), true);

  await page.locator('#ending').selectOption('crlf');
  await page.locator('#draft').fill('状态查询');
  await page.locator('#send').click();
  await page.locator('.frame.rx').waitFor();
  assert.match(await page.locator('.frame.rx').innerText(), /状态查询/);
  await page.locator('#ending').selectOption('none');
  await page.locator('#input-format').selectOption('hex');
  await page.locator('#draft').fill('00 F');
  assert.equal(await page.locator('#send').isDisabled(), true);
  await page.locator('#draft').fill('00 FF 10');
  await page.locator('#view-format').selectOption('hex');
  assert.equal(await page.locator('#draft').inputValue(), '00 FF 10');
  await page.locator('#send').click();
  await page.locator('.frame.rx').nth(1).waitFor();
  assert.match(await page.locator('.frame.rx').last().innerText(), /00 FF 10/);
  assert.equal(await other.locator('.frame').count(), 0);
  const downloading = page.waitForEvent('download');
  await page.locator('#export').click();
  const file = await downloading;
  const stream = await file.createReadStream();
  let exported = '';
  for await (const chunk of stream) exported += chunk.toString();
  const data = JSON.parse(exported);
  assert.equal(data.target_id, 'sim-b');
  assert.equal(data.frames[0].hex, Buffer.from('状态查询\r\n').toString('hex'));
  assert.equal(data.frames[3].hex, '00ff10');
  assert.equal(exported.includes('token'), false);

  await page.locator('#draft').fill('AA BB');
  await capture(page, 'terminal');
  await page.locator('#release').click();
  await page.locator('#terminal-target').selectOption('sim-a');
  assert.equal(await page.locator('#draft').inputValue(), '');
  assert.equal(await page.locator('.frame').count(), 0);
  await page.locator('#terminal-target').selectOption('sim-b');
  assert.equal(await page.locator('#draft').inputValue(), 'AA BB');
  await other.locator('#acquire').click();
  await other.getByText(/本页独占/).waitFor();
  assert.equal(service.router.status().confirmed_target, 'sim-a');
  await other.locator('#close-terminal').click();
  await other.locator('#terminal').waitFor({ state: 'hidden' });
  assert.equal(service.router.status().owner, null);
});

test('terminal REPORT distinguishes transmitted, timed out, rejected and verified probes', async t => {
  const { page, service: { router, cluster } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  const before = structuredClone(cluster.get('sim-c').fields);
  await page.locator('#open-terminal').click();
  await page.locator('#terminal-target').selectOption('sim-c');
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  router.reports.faults.set('sim-c', 'timeout');
  await page.locator('#send').click();
  await page.locator('#receipt').filter({ hasText: '未应答' }).waitFor();
  assert.equal(await page.locator('.frame.rx').count(), 0);
  router.reports.faults.set('sim-c', 'bad_crc');
  await page.locator('#send').click();
  await page.locator('#receipt').filter({ hasText: 'CRC 校验失败' }).waitFor();
  await page.locator('.frame.rx.invalid').waitFor();
  assert.match(await page.locator('.frame.rx').innerText(), /RX #3/);
  assert.match(await page.locator('.frame.rx').innerText(), /CRC 校验失败/);
  assert.match(await page.locator('.frame.tx').first().innerText(), /端点 0x02/);
  assert.doesNotMatch(await page.locator('#frames').innerText(), /校验通过|READY/);
  assert.deepEqual(cluster.get('sim-c').fields, before);
  await capture(page, 'terminal-invalid');
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await page.locator('#terminal').evaluate(el => el.scrollWidth <= el.clientWidth));
  await page.waitForFunction(() => {
    const log = document.querySelector('#frames');
    return log.scrollHeight - log.clientHeight - log.scrollTop <= 1;
  });
  await capture(page, 'terminal-invalid-mobile');
  router.reports.faults.clear();
  await page.locator('#send').click();
  await page.locator('#receipt').filter({ hasText: 'RX #5' }).waitFor();
  await page.locator('.frame.rx').last().filter({ hasText: '校验通过' }).waitFor();
  assert.equal(await page.locator('.frame').count(), 5);
  assert.equal(await page.locator('.frame.invalid').count(), 1);
  assert.notEqual(cluster.get('sim-c').fields.state.revision, before.state.revision);
});

test('mislabelled Host command link disables unsafe manual and background requests', async t => {
  const cluster = new Cluster();
  Object.assign(cluster.get('sim-e'), { terminal_reason: null, refresh: 'report', safe_probe: true });
  const pending = cluster.host.submit('sim-e', ['command', 'dma']);
  const { page, service } = await open(t, 390, 844, undefined, '', { tickMs: 0, cluster });
  await page.locator('#sim-e .node').click();
  await page.locator('#reason').filter({ hasText: 'Host 持有命令链路' }).waitFor();
  assert.equal(await page.locator('#refresh').isEnabled(), false);
  await page.locator('#open-terminal').click();
  assert.match(await page.locator('#terminal-status').innerText(), /Host 持有命令链路/);
  assert.equal(await page.locator('#acquire').isEnabled(), false);
  cluster.host.complete(pending, 'command');
  cluster.host.availability('sim-e', false);
  await page.locator('#terminal-status').filter({ hasText: '未返回通路状态' }).waitFor();
  assert.equal(await page.locator('#acquire').isEnabled(), false);
  assert.equal(service.router.adapter.history.length, 0);
  await page.locator('#terminal-target').selectOption('sim-c');
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  await page.locator('#send').click();
  await page.locator('.frame.rx').waitFor();
  assert.equal(service.router.status().confirmed_target, 'sim-c');
});

test('mobile command terminal exposes only REPORT and rejects unsafe roles', async t => {
  const { page } = await open(t, 390, 844);
  await page.locator('#open-terminal').click();
  await page.locator('#terminal-target').selectOption('sim-e');
  assert.match(await page.locator('#terminal-status').innerText(), /Host/);
  assert.equal(await page.locator('#acquire').isDisabled(), true);
  await page.locator('#terminal-target').selectOption('sim-d');
  assert.equal(await page.locator('#acquire').isDisabled(), true);
  await page.locator('#terminal-target').selectOption('sim-c');
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  assert.equal(await page.locator('#draft').isVisible(), false);
  await page.locator('#send').click();
  await page.locator('.frame.rx').waitFor();
  assert.match(await page.locator('.frame.rx').innerText(), /校验通过.*READY.*AXI 256 KiB.*DTCM 96 KiB/);
  assert.equal(await page.locator('#terminal').evaluate(el => el.scrollWidth === el.clientWidth), true);
  await capture(page, 'terminal-mobile');
  await page.locator('#release').click();
  await page.locator('#acquire').waitFor();
});

test('terminal overflow on reconnect preserves the exact gap in both the viewport and export', async t => {
  const { page, service } = await open(t);
  let messages = 0, socket, binding;
  service.server.on('request', req => { if (req.url.endsWith('/messages')) messages++; });
  service.server.on('upgrade', (_, next) => { socket = next; });
  // Background REPORT frames share this emitter. Force one before acquiring
  // the console and capture the TX only after the page owns the route.
  service.router.polls.bringForward(service.cluster.clock());
  service.router.tick();
  await page.locator('#snapshot').click();
  await page.locator('#connection.connected').waitFor();
  await page.locator('#open-terminal').click();
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  service.router.once('frame', frame => { binding = frame; });
  await page.locator('#draft').fill('initial');
  await page.locator('#send').click();
  await page.locator('.frame.rx').waitFor();
  assert.equal(await page.locator('.frame').count(), 2);
  assert.equal(binding.target_id, 'sim-a');
  assert.equal(binding.direction, 'tx');
  assert.notEqual(binding.client_message_id, 'poll');
  socket.destroy();
  for (let i = 3; i <= 114; i++) {
    assert.equal(service.router.receive(binding, Buffer.from('模拟回复 ' + i), 'event-' + i), true);
  }
  await page.locator('.frame.rx').filter({ hasText: '模拟回复 114' }).waitFor();
  assert.equal(messages, 1);
  assert.equal(await page.locator('.frame').count(), 64);
  assert.match(await page.locator('.frame').first().innerText(), /模拟回复 51/);
  const pending = page.waitForEvent('download');
  await page.locator('#export').click();
  const stream = await (await pending).createReadStream();
  const content = [];
  for await (const part of stream) content.push(part);
  const exported = JSON.parse(Buffer.concat(content).toString());
  assert.deepEqual(exported.missing, [1,50]);
  assert.deepEqual(exported.missing_ranges, [[1,50]]);
  assert.equal(exported.frames.length, 64);
  assert.equal(exported.frames[0].frame_seq, 51);
  assert.equal(exported.frames.at(-1).frame_seq, 114);
  assert.match(await page.locator('#terminal-gap').innerText(), /1–50/);
  await capture(page, 'terminal-gap');
  await page.setViewportSize({ width: 390, height: 844 });
  await capture(page, 'terminal-gap-mobile');
  assert.equal(service.router.receive(binding, Buffer.from('模拟回复 115'), 'event-115'), true);
  await page.locator('#terminal-gap').filter({ hasText: '1–51' }).waitFor();
  await page.locator('#release').click();
  await page.locator('#terminal-target').selectOption('sim-b');
  assert.equal(await page.locator('#terminal-gap').isVisible(), false);
  assert.equal(await page.locator('.frame').count(), 0);
});

test('rejoining the same terminal recovers RX and never resubmits a TX', async t => {
  const { page, service } = await open(t);
  let messages = 0, socket;
  service.server.on('request', req => { if (req.url.endsWith('/messages')) messages++; });
  service.server.on('upgrade', (_, next) => { socket = next; });
  await page.locator('#snapshot').click();
  await page.locator('#connection.connected').waitFor();
  await page.locator('#open-terminal').click();
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  await page.locator('#draft').fill('reconnect');
  await page.locator('#send').click();
  await page.locator('.frame.rx').waitFor();
  socket.destroy();
  await page.getByText(/停止收发/).waitFor();
  await page.getByText(/本页独占/).waitFor();
  assert.equal(await page.locator('.frame').count(), 2);
  assert.equal(messages, 1);
  await page.locator('#close-terminal').click();
});

test('lost terminal renewal rechecks an active lease and retires an expired owner even with the socket online', async t => {
  let now = Date.now();
  const cluster = new Cluster({ clock: () => now });
  const { page: other, base, service, newClient } = await open(t, 1440, 960, undefined, '', { tickMs: 0, cluster });
  const page = await newClient(390, 844);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
  let held, sent = 0;
  service.server.on('request', req => { if (req.url.endsWith('/messages')) sent++; });
  // Keep public route events live while delaying just the second confirmation.
  await page.routeWebSocket(/\/api\/v1\/events\?/, ws => {
    const server = ws.connectToServer();
    let initial = true;
    server.onMessage(raw => {
      if (JSON.parse(raw).event_type === 'terminal.subscribed') {
        if (!initial) { held.resolve(() => ws.send(raw)); return; }
        initial = false;
      }
      ws.send(raw);
    });
  });
  await page.clock.install();
  await page.goto(base);
  await page.locator('#connection.connected').waitFor();
  await page.click('#open-terminal');
  await page.selectOption('#terminal-target', 'sim-b');
  await page.click('#acquire');
  const status = page.locator('#terminal-status');
  await status.filter({ hasText: '本页独占' }).waitFor();
  await page.fill('#draft', 'first');
  await page.click('#send');
  await page.locator('.frame.rx').waitFor();
  await page.fill('#draft', 'not sent');
  const generation = await page.locator('#generation').textContent();
  for (const expired of [false, true]) {
    held = Promise.withResolvers();
    await page.route('**/sessions/*/renew', async route => {
      // A server-side success does not guarantee delivery of the receipt.
      await route.fetch();
      await route.abort('connectionfailed');
    }, { times: 1 });
    await page.clock.fastForward(6050);
    now += 6050;
    cluster.hostTick();
    await status.filter({ hasText: '续租回执未收到' }).waitFor();
    const confirm = await held.promise;
    assert.ok(await page.locator('#send').isDisabled());
    assert.equal(await page.locator('#generation').textContent(), '—');
    assert.equal(await page.locator('#confirmed').textContent(), '待重新核验');
    if (expired) {
      now += 20001;
      cluster.hostTick();
      service.router.tick();
      await page.locator('#acquire:enabled').waitFor();
      await other.click('#open-terminal');
      await other.click('#acquire');
      await other.getByText(/本页独占/).waitFor();
      await status.filter({ hasText: 'MCU 00 正独占' }).waitFor();
      confirm();
      await page.locator('#connection.connected').waitFor();
      assert.ok(await page.locator('#release').isHidden());
      assert.ok(await page.locator('#terminal-target').isEnabled());
      assert.ok(await page.locator('#send').isDisabled());
      assert.equal(service.router.status().confirmed_target, 'sim-a');
    } else {
      confirm();
      await status.filter({ hasText: '本页独占' }).waitFor();
      assert.ok(await page.locator('#send').isEnabled());
      assert.equal(await page.locator('#generation').textContent(), generation);
    }
    assert.equal(await page.locator('#draft').inputValue(), 'not sent');
    assert.equal(await page.locator('.frame').count(), 2);
    assert.equal(sent, 1);
  }
  assert.deepEqual(errors, Array(2).fill('Failed to load resource: net::ERR_CONNECTION_FAILED'));
});

test('offline terminal clears live route claims and cannot resume under a different owner or a replaced MCU', async t => {
  let now = Date.now();
  const cluster = new Cluster({ clock: () => now });
  const { page, base, newClient, service } = await open(t, 1440, 960, undefined, '', { tickMs: 0, cluster });
  const first = Promise.withResolvers();
  service.server.once('upgrade', (_, socket) => first.resolve(socket));
  await page.locator('#snapshot').click();
  const socket = await first.promise;
  await page.locator('#connection.connected').waitFor();
  const messages = [];
  service.server.on('request', req => { if (req.url.endsWith('/messages')) messages.push(req.url); });
  const other = await newClient(390, 844);
  await other.goto(base);
  await other.locator('#connection.connected').waitFor();
  await page.locator('#open-terminal').click();
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  await page.locator('#draft').fill('keep my draft');
  assert.equal(await page.locator('#send').isEnabled(), true);
  await page.context().setOffline(true);
  socket.destroy();
  await page.getByText(/停止收发/).waitFor();
  assert.match(await page.locator('#properties').innerText(), /断线 · 待重新核验/);
  assert.equal(await page.locator('#occupancy').innerText(), '通路状态待重连');
  assert.equal(await page.locator('#confirmed').innerText(), '待重连核验');
  assert.match(await page.locator('#uart-info').innerText(), /上次观测 GEMV/);
  assert.equal(await page.locator('#generation').innerText(), '—');
  assert.equal(await page.locator('#send').isEnabled(), false);
  assert.equal(service.router.status().confirmed_target, 'sim-a');
  await capture(page, 'terminal-disconnected');

  // The lease belongs to the server. Advance only the simulated clock.
  now += 20001;
  cluster.hostTick();
  service.router.tick();
  await other.locator('#open-terminal').click();
  await other.locator('#terminal-target').selectOption('sim-b');
  await other.locator('#acquire').click();
  await other.getByText(/本页独占/).waitFor();
  await page.context().setOffline(false);
  await page.locator('#connection.connected').waitFor();
  await page.getByText(/MCU 01 正独占/).waitFor();
  assert.equal(await page.locator('#requested').innerText(), 'MCU 00');
  assert.equal(await page.locator('#confirmed').innerText(), 'MCU 01');
  assert.equal(await page.locator('#draft').inputValue(), 'keep my draft');
  assert.equal(await page.locator('#release').isVisible(), false);
  assert.equal(await page.locator('#send').isEnabled(), false);
  assert.equal(await page.locator('#acquire').isEnabled(), false);
  await other.locator('#draft').fill('another page');
  await other.locator('#send').click();
  await other.locator('.frame.rx').waitFor();
  assert.equal(await page.locator('.frame').count(), 0);
  assert.equal(messages.length, 1);

  service.router.adapter.selected.uid = 'DEMO-UID-REPLACED';
  assert.throws(() => service.router.tick(), { code: 'QUARANTINED' });
  for (const tab of [page, other]) {
    await tab.locator('#confirmed').filter({ hasText: '未知 · 已隔离' }).waitFor();
    assert.match(await tab.locator('#properties').innerText(), /通路隔离 · 未核实/);
    assert.equal(await tab.locator('#generation').innerText(), '—');
    assert.equal(await tab.locator('#send').isEnabled(), false);
    assert.equal(await tab.locator('#acquire').isEnabled(), false);
  }
  await capture(other, 'terminal-replaced-mobile');
  assert.equal(messages.length, 1);
});

test('three observing pages share one polling cycle and merge refreshes during a terminal lease', async t => {
  const { page, base, service } = await open(t);
  const observers = await Promise.all([page.context().newPage(), page.context().newPage()]);
  await Promise.all(observers.map(async observer => {
    observer.setDefaultTimeout(5000);
    await observer.goto(base);
    await observer.locator('#connection.connected').waitFor();
    await observer.locator('#tree-sim-c').click();
  }));
  const { router, cluster } = service;
  const initial = router.adapter.history.length;
  router.polls.bringForward(cluster.clock());
  router.tick();
  assert.equal(router.adapter.history.length, initial + 1);
  await page.locator('#open-terminal').click();
  await page.locator('#terminal-target').selectOption('sim-b');
  await page.locator('#acquire').click();
  await page.getByText(/本页独占/).waitFor();
  await Promise.all(observers.map(async observer => {
    await observer.locator('#refresh').click();
    await observer.getByText(/已合并排队/).waitFor();
  }));
  assert.equal(router.status().poll.pending, 'sim-c');
  assert.equal(router.adapter.history.length, initial + 2);
  const previous = cluster.get('sim-a').fields.progress.value;
  await observers[0].waitForFunction(value => document.querySelector('#sim-a progress').value !== value, previous);
  await page.locator('#close-terminal').click();
  await observers[0].getByText(/只读轮询/).waitFor();
  assert.equal(router.adapter.history.length, initial + 3);
  assert.equal(router.status().poll.pending, null);
  assert.equal(router.status().owner, null);
});

test('job selection blocks a delayed or mismatched detail from cancelling or exporting another target', async t => {
  const { page, service: { queue } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  const submit = id => {
    const plan = queue.preview({ target_ids: [id], profile: 'command' });
    return queue.submit({ preview_id: plan.preview_id, plan_digest: plan.plan_digest,
      idempotency_key: 'switch-' + id });
  };
  const a = submit('sim-a'), b = submit('sim-b');
  const actions = [];
  page.on('request', req => { if (req.method() === 'POST') actions.push(new URL(req.url()).pathname); });
  const selector = page.locator('#job-selector');
  const stop = page.locator('#cancel-job');
  const label = page.locator('#job-summary');
  const items = page.locator('#job-items');
  const bPath = '**/api/v1/jobs/' + b.job_id;
  await page.locator('#last-job').click();
  await items.filter({ hasText: 'MCU 00' }).waitFor();
  assert.equal(await selector.inputValue(), a.job_id);

  // Leave GET B pending, then switch back to A. B must not expose any
  // operations on A, even when the older response completes last.
  // Keep one interceptor installed. Replacing a one-shot handler while
  // fulfilling its deferred request can race Chromium's Fetch.disable and
  // let the next request reach the real server without the injected fault.
  const pending = Promise.withResolvers();
  let reads = 0;
  await page.route(bPath, route => {
    reads++;
    if (reads === 1) return pending.resolve(route);
    if (reads === 2) return route.fulfill({ json: a });
    return route.continue();
  });
  await selector.selectOption(b.job_id);
  const delayed = await pending.promise;
  await label.filter({ hasText: '正在读取任务' }).waitFor();
  assert.equal(await items.innerText(), '');
  for (const action of ['#download-job','#cancel-job','#review-job','#retry-job','#admit-host']) {
    const button = page.locator(action);
    assert.equal(await button.isDisabled(), true);
    await button.evaluate(b => b.click());
  }
  assert.deepEqual(actions, []);
  await selector.selectOption(a.job_id);
  await items.filter({ hasText: 'MCU 00' }).waitFor();
  await delayed.fulfill({ json: b });
  const stale = await delayed.request().response();
  assert.equal((await stale.json()).job_id, b.job_id);
  assert.equal(await selector.inputValue(), a.job_id);

  const mismatch = page.waitForResponse(bPath);
  await selector.selectOption(b.job_id);
  assert.equal((await (await mismatch).json()).job_id, a.job_id);
  await label.filter({ hasText: '未载入' }).waitFor();
  assert.match(await page.locator('#job-warning').innerText(), /选择或清单不符/);
  assert.equal(await stop.isEnabled(), false);
  assert.equal(await page.locator('#download-job').isEnabled(), false);
  assert.equal(await items.locator('button').count(), 0);
  assert.equal(reads, 2);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#history').click();
  await items.filter({ hasText: 'MCU 01' }).waitFor();
  assert.equal(await selector.inputValue(), b.job_id);
  assert.equal(reads, 3);
  await stop.click();
  await label.filter({ hasText: '已停止' }).waitFor();
  assert.deepEqual(actions, ['/api/v1/jobs/' + b.job_id + '/cancel']);
  assert.equal(queue.get(a.job_id).status, 'queued');
  assert.equal(queue.get(b.job_id).status, 'cancelled');
});

test('desktop previews a frozen set, follows an FW3 job across reload and exports one target', async t => {
  const { page, service } = await open(t);
  await page.locator('#B01 input').check();
  await page.locator('#open-jobs').click();
  await page.locator('#preview').click();
  await page.locator('#submit-plan').waitFor();
  assert.equal(await page.locator('#plan-items .job-row').count(), 2);
  assert.match(await page.locator('#plan-items').innerText(), /扇区 0/);
  await capture(page, 'preview');
  await page.locator('#submit-plan').click();
  await page.locator('#cancel-job').waitFor();
  await page.reload();
  await page.locator('#connection.connected').waitFor();
  await page.locator('#last-job').click();
  await page.locator('#job-summary').getByText('已完成', { exact: true }).waitFor({ timeout: 15000 });
  assert.equal(service.cluster.jobs.length, 1);
  assert.equal(service.cluster.jobs[0].counts.passed, 2);
  const download = page.waitForEvent('download');
  await page.locator('#job-items button').first().click();
  const stream = await (await download).createReadStream();
  let raw = '';
  for await (const chunk of stream) raw += chunk.toString();
  const file = JSON.parse(raw);
  assert.equal(file.items.length, 1);
  assert.equal(file.items[0].steps.at(-1).evidence.command_passed, true);
  assert.equal(file.items[0].steps.at(-1).evidence.hardware_verified, false);
  await capture(page, 'jobs');
});

test('mobile shows UID failure, stops other targets, permits review and limits retries', async t => {
  const { page, service } = await open(t, 390, 844);
  await page.locator('#open-jobs').click();
  await page.locator('#pick-targets input[value="sim-b"]').check();
  await page.locator('#pick-targets input[value="sim-c"]').check();
  await page.locator('#scenario').selectOption('wrong_uid');
  await page.locator('#preview').click();
  await page.locator('#submit-plan').click();
  await page.locator('#confirm-review').waitFor({ timeout: 15000 });
  assert.match(await page.locator('#job-items').innerText(), /UID_MISMATCH/);
  assert.match(await page.locator('#job-items').innerText(), /预期 DEMO-UID-B · 观测 DEMO-UID-MISMATCH/);
  assert.equal(service.router.status().fault.actual_uid, 'DEMO-UID-MISMATCH');
  assert.equal(await page.locator('#jobs').evaluate(el => el.scrollWidth === el.clientWidth), true);
  await capture(page, 'jobs-mobile');
  await page.locator('#confirm-review').check();
  await page.locator('#review-job').click();
  await page.locator('#retry-job').waitFor();
  assert.equal(await page.locator('#job-items input').count(), 2);
  await page.locator('#job-items input[value="sim-c"]').uncheck();
  await page.locator('#retry-job').click();
  await page.locator('#preview').click();
  await page.locator('#submit-plan').waitFor();
  assert.equal(await page.locator('#plan-items .job-row').count(), 1);
  assert.match(await page.locator('#plan-items').innerText(), /MCU 01/);
});

test('alert archive pages include a linked job, source and unrecorded count on desktop and mobile', async t => {
  const { page, service: { cluster, queue } } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
  for (let i = 0; i < 11; i++) {
    cluster.observe('sim-b', 'host', { state: 'FAULT' });
    cluster.observe('sim-b', 'host', { state: 'READY' });
  }
  const plan = queue.preview({ target_ids: ['sim-a', 'sim-b'], profile: 'command', scenario: 'wrong_uid' });
  const job = queue.submit({ preview_id: plan.preview_id, plan_digest: plan.plan_digest, idempotency_key: 'archived-job' });
  for (let i = 0; i < 20; i++) queue.tick();
  queue.db.recordAlert = () => { throw new Error('failed archive storage'); };
  cluster.observe('sim-b', 'host', { state: 'FAULT' });
  await page.locator('#sim-b .node').click();
  await page.locator('#open-activity').click();
  await page.locator('#activity-tabs [data-tab=alerts]').click();
  const rows = page.locator('.activity-row');
  await page.locator('.activity-loss').filter({ hasText: '另有 1 条' }).waitFor();
  assert.equal(await rows.count(), 12);
  assert.match(await rows.first().innerText(), /UID_MISMATCH/);
  await capture(page, 'alerts');
  await page.getByRole('button', { name: '更早告警' }).click();
  await page.getByRole('button', { name: '最新告警' }).waitFor();
  assert.equal(await rows.count(), 1);
  assert.match(await rows.first().innerText(), /Host 告警/);
  await page.getByRole('button', { name: '最新告警' }).click();
  await rows.first().filter({ hasText: 'UID_MISMATCH' }).waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await page.locator('#device-history').evaluate(el => el.scrollWidth <= el.clientWidth));
  await capture(page, 'alerts-mobile');
  await rows.first().locator('.button').click();
  await page.locator('#job-summary').filter({ hasText: '已隔离' }).waitFor();
  assert.equal(await page.locator('#job-selector').inputValue(), job.job_id);
});

test('target history links archived deployment, observation receipts and terminal release without showing bytes', async t => {
  const { page, service } = await open(t, 1440, 950, undefined, '', { tickMs: 0 });
  const { cluster, router, queue } = service;
  for (let i = 0; i < 8; i++) cluster.hostTick('sim-a');
  const lease = router.acquire('sim-a', 'console');
  router.exchange(lease, lease.token, { format: 'hex', length: 4, hex: 'c0decafe', client_message_id: 'secret' });
  router.release(lease, lease.token);
  const plan = queue.preview({ target_ids: ['sim-a'], profile: 'command' });
  const job = queue.submit({ preview_id: plan.preview_id, plan_digest: plan.plan_digest, idempotency_key: 'test-target-job' });
  for (let i = 0; i < 10; i++) queue.tick();
  const cursor = cluster.cursor;
  await page.locator('#open-activity').click();
  await page.locator('.activity-row').filter({ hasText: '已通过' }).waitFor();
  await page.locator('#activity-tabs [data-tab=events]').click();
  const body = page.locator('#activity-content');
  assert.match(await body.innerText(), /步骤 .*命令自检/);
  assert.match(await body.innerText(), /主动释放/);
  assert.doesNotMatch(await body.innerText(), /c0decafe|secret/);
  await capture(page, 'activity');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#activity-tabs [data-tab=observations]').click();
  await page.locator('.activity-progress').first().waitFor();
  assert.ok(await page.locator('#device-history').evaluate(el => el.scrollWidth <= el.clientWidth));
  await capture(page, 'activity-observations-mobile');
  await page.locator('#activity-tabs [data-tab=deployments]').click();
  await page.locator('.activity-row .button').first().click();
  await page.locator('#job-summary').filter({ hasText: '已完成' }).waitFor();
  assert.equal(await page.locator('#job-selector').inputValue(), job.job_id);
  assert.equal(cluster.cursor, cursor);
});

test('H723 clocks follow the selected archive without attributing bind recovery to vendor images', async t => {
  const fallback = process.env.SIANT_WEBUI_CLOCKS ? null : clockFixture(t);
  const cubeReport = fallback?.directory ?? process.env.SIANT_WEBUI_SUITE;
  const cubeClocks = fallback?.file ?? process.env.SIANT_WEBUI_CLOCKS;
  const { page, service } = await open(t, 1440, 970, undefined, '', { cubeReport, cubeClocks, tickMs: 0 });
  await page.locator('#open-configuration').click();
  await page.locator('#cube-tab').click();
  const root = page.locator('.cube-suite');
  const choose = label => root.locator('.cube-suite-groups button').filter({ hasText: label }).click();
  const panel = root.locator('.cube-clock');
  const head = panel.locator('.cube-clock-head');
  const first = page.locator('#configuration');
  const top = () => first.evaluate(x => x.scrollTop = 0);
  const fits = () => first.evaluate(x => x.scrollWidth <= x.clientWidth &&
    [...x.querySelectorAll('.cube-clock-row code')].every(c => c.scrollWidth <= c.clientWidth));
  await head.filter({ hasText: '命令工程 RX0' }).waitFor();
  assert.match(await head.innerText(), /M7 模拟 · 未实测/);
  assert.match(await panel.innerText(), /520 MHz[\s\S]*260 MHz[\s\S]*120 MHz[\s\S]*3 周期/);
  assert.equal(await panel.locator('.warning').count(), 0);
  assert.match(await panel.innerText(), /0x07 → 0x37 → 0x33/);
  assert.doesNotMatch(await panel.innerText(), /65 MHz/);
  assert.equal(await root.locator('.rebuild').count(), 0);
  assert.equal(await fits(), true);
  await capture(page, 'cubemx-clocks');
  await choose('基础板');
  assert.match(await panel.locator('.warning').innerText(), /0x07 → 0x07 → 0x03/);
  assert.match(await root.innerText(), /空循环/);
  assert.doesNotMatch(await root.innerText(), /M7 自检通过|只验证生成和链接/);
  await root.locator('.cube-choices button').last().click();
  await choose('RAM 自检');
  assert.match(await head.innerText(), /RAM 自检 RX2/);
  assert.match(await panel.innerText(), /已修正/);
  await choose('OSPI 资源');
  assert.match(await head.innerText(), /OSPI 资源 RX2/);
  assert.match(await panel.innerText(), /65 MHz[\s\S]*未测带宽/);
  assert.match(await panel.locator('.warning').innerText(), /时序不符/);
  assert.match(await panel.locator('.cube-clock-row').last().innerText(), /临时绑定[\s\S]*已修正/);
  await top();
  await capture(page, 'cubemx-clocks-ospi');
  await page.setViewportSize({ width: 390, height: 844 });
  await top();
  assert.equal(await fits(), true);
  await capture(page, 'cubemx-clocks-mobile');
  await panel.locator('summary').click();
  assert.match(await panel.innerText(), /BRR 40 · 3,000,000 baud/);
  assert.match(await panel.innerText(), /临时 BIN/);
  assert.match(await panel.innerText(), /ST 例程的 9 项标称频率/);
  await panel.locator('summary').evaluate(x => x.scrollIntoView({ block: 'center' }));
  assert.equal(await fits(), true);
  await capture(page, 'cubemx-clocks-detail-mobile');
  await page.setViewportSize({ width: 360, height: 800 });
  assert.equal(await fits(), true);
  await choose('命令工程');
  assert.match(await head.innerText(), /命令工程 RX2/);
  assert.equal(await panel.locator('.warning').count(), 0);
  assert.equal(await panel.locator('details[open]').count(), 0);
  assert.equal(service.router.adapter.history.length, 0);
});

test('H723 suite keeps the selected DMA stream, command-only rebuild and OSPI resource limits', async t => {
  const cubeReport = process.env.SIANT_WEBUI_SUITE || suiteFixture(t).directory;
  const { page } = await open(t, 1440, 970, undefined, '', { cubeReport, cubeRunner: fixtureRunner(t).run });
  await page.locator('#open-configuration').click();
  await page.locator('#cube-tab').click();
  const root = page.locator('.cube-suite');
  const buttons = root.locator('.cube-suite-groups button');
  await root.filter({ hasText: '8 个工程' }).waitFor();
  assert.equal(await buttons.count(), 4);
  assert.equal(await root.locator('.cube-clock').count(), 0);
  assert.equal(await root.locator('.rebuild').count(), 1);
  assert.match(await root.locator('.cube-stages').innerText(), /M7 自检通过/);
  await capture(page, 'cubemx-suite');
  await buttons.filter({ hasText: '基础板' }).click();
  assert.equal(await root.locator('.rebuild').count(), 0);
  assert.match(await root.locator('.cube-stages').innerText(), /无报告/);
  assert.match(await root.innerText(), /不含 SiANT 命令运行时/);
  await root.locator('.cube-choices button').last().click();
  await buttons.filter({ hasText: 'RAM 自检' }).click();
  assert.equal(await root.locator('.rebuild').count(), 0);
  await root.locator('.cube-ram').waitFor();
  await root.locator('.cube-suite-proof summary').click();
  assert.match(await root.locator('.cube-suite-proof').innerText(), /RAM 自检 · RX2/);
  await page.setViewportSize({ width: 390, height: 844 });
  await buttons.filter({ hasText: 'OSPI 资源' }).click();
  await root.locator('.cube-ospi').filter({ hasText: 'RX2' }).waitFor();
  assert.match(await root.innerText(), /未测带宽/);
  assert.equal(await root.locator('.rebuild').count(), 0);
  assert.equal(await root.locator('.cube-choices button').last().getAttribute('aria-pressed'), 'true');
  await page.locator('#configuration').evaluate(el => el.scrollTop = 0);
  await capture(page, 'cubemx-suite-mobile');
  await root.locator('.cube-suite-proof summary').click();
  assert.match(await root.locator('.cube-suite-proof').innerText(), /OSPI 资源 · RX2/);
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await buttons.filter({ hasText: '命令工程' }).click();
  assert.equal(await root.locator('.rebuild').count(), 1);
});

test('OSPI CubeMX resources and M7 read-only evidence stay separate on desktop and mobile', async t => {
  const cubeReport = process.env.SIANT_WEBUI_OSPI || ospiFixture(t).directory;
  const { page } = await open(t, 1440, 970, undefined, '', { cubeReport });
  await page.locator('#open-configuration').click();
  await page.locator('#cube-tab').click();
  const view = page.locator('.cube-ospi');
  await view.filter({ hasText: '绑定检查通过' }).waitFor();
  assert.equal(await page.locator('.rebuild').count(), 0);
  const text = await view.innerText();
  for (const pattern of [/未确定/, /未验证/, /未测带宽/, /65 MHz/, /通道 0 · 请求 22/]) assert.match(text, pattern);
  const model = page.locator('.cube-section').filter({ hasText: 'M7 模拟绑定' });
  await model.locator('summary').click();
  const proof = await model.innerText();
  for (const pattern of [/两次独立输出一致/, /vcvt\.f64\.f32/, /7,168 B/]) assert.match(proof, pattern);
  await page.locator('#configuration').evaluate(el => el.scrollTop = 0);
  await capture(page, 'cubemx-ospi');
  await model.evaluate(el => el.scrollIntoView({ block: 'center' }));
  await capture(page, 'cubemx-ospi-proof');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('.cube-choices button').last().click();
  await view.filter({ hasText: 'RX2' }).waitFor();
  await page.locator('#configuration').evaluate(el => el.scrollTop = 0);
  await capture(page, 'cubemx-ospi-mobile');
  const pins = page.locator('.cube-section').filter({ hasText: '封装引脚' });
  await pins.locator('summary').click();
  await pins.evaluate(el => el.scrollIntoView({ block: 'start' }));
  assert.match(await pins.innerText(), /PG6/);
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await capture(page, 'cubemx-ospi-pins-mobile');
});

test('OSPI legacy evidence warns about the weaker link without a binding claim', async t => {
  const cubeReport = process.env.SIANT_WEBUI_OSPI_LEGACY || ospiFixture(t, false).directory;
  const { page } = await open(t, 1440, 970, undefined, '', { cubeReport });
  await page.locator('#open-configuration').click();
  await page.locator('#cube-tab').click();
  const view = page.locator('.cube-ospi');
  await view.filter({ hasText: '未直接绑定资源报告' }).waitFor();
  assert.doesNotMatch(await view.innerText(), /绑定检查通过|两次独立输出一致/);
  await capture(page, 'cubemx-ospi-legacy');
});

test('CubeMX RAM evidence remains read-only with F32 results and DTCM alignment', async t => {
  const cubeReport = process.env.SIANT_WEBUI_RAM || cubeBundle(t, true, true).directory;
  const { page } = await open(t, 1440, 970, undefined, '', { cubeReport });
  await page.locator('#open-configuration').click();
  await page.locator('#cube-tab').click();
  await page.locator('.cube-ram').waitFor();
  assert.equal(await page.locator('.rebuild').count(), 0);
  assert.match(await page.locator('.cube-ram').innerText(), /9（0x41100000）、10（0x41200000）/);
  const runtime = page.locator('.cube-section').filter({ hasText: '命令运行时' });
  await runtime.locator('summary').click();
  assert.match(await runtime.innerText(), /11,424 B · 已扣对齐占位/);
  assert.match(await runtime.innerText(), /Flash 4 B · DTCM 4 B/);
  await page.locator('#configuration').evaluate(el => el.scrollTop = 0);
  await capture(page, 'cubemx-ram');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('.cube-choices button').last().click();
  await page.locator('.cube-ram').filter({ hasText: '自检通过' }).waitFor();
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await capture(page, 'cubemx-ram-mobile');
});

test('CubeMX M7 model evidence remains separate from hardware verification', async t => {
  const cubeReport = process.env.SIANT_WEBUI_M7 || cubeBundle(t, true).directory;
  const { page } = await open(t, 1440, 970, undefined, '', { cubeReport });
  await page.locator('#open-configuration').click();
  await page.locator('#cube-tab').click();
  await page.locator('.cube-stages').filter({ hasText: 'M7 自检通过' }).waitFor();
  assert.match(await page.locator('.cube-stages').innerText(), /未验证/);
  const boot = page.locator('.cube-section').filter({ hasText: '模拟外设启动' });
  await boot.locator('summary').click();
  assert.match(await boot.innerText(), /Cortex-M7 已核验 · vcvt.f64.f32/);
  await page.locator('#configuration').evaluate(el => el.scrollTop = 0);
  await capture(page, 'cubemx-model-m7');
});

test('CubeMX viewer distinguishes a matching IOC, same settings and another RX image', async t => {
  const source = process.env.SIANT_WEBUI_CUBES;
  const cubeReport = source || cubeBundle(t).directory;
  const { page } = await open(t, 1440, 970, undefined, '', { cubeReport });
  await page.locator('#open-configuration').click();
  await page.locator('#board-scope summary').click();
  assert.match(await page.locator('#board-scope').innerText(), /LQFP144[\s\S]*PB11/);
  const verify = async reason => {
    await page.locator('#cube-tab').click();
    await page.locator(`.cube-origin[data-match=${reason}]`).waitFor();
  };
  await verify('settings');
  await page.locator('.cube-choices button').last().click();
  await page.locator('.cube-origin[data-match=different]').waitFor();
  assert.match(await page.locator('.cube-facts').first().innerText(), /Stream 2/);
  await page.locator('#ioc-tab').click();
  if (source) {
    const buffer = await readFile(process.env.SIANT_WEBUI_CUBE_IOC);
    await page.locator('#ioc-file').setInputFiles({ name: 'checked.ioc', mimeType: 'text/plain', buffer });
    await page.locator('#ioc-analyze').click();
  } else await page.locator('#ioc-sample').click();
  await page.locator('#config-status.valid').waitFor();
  await verify(source ? 'exact' : 'different');
  assert.match(await page.locator('.cube-stages').innerText(), /未验证/);
  const boot = page.locator('.cube-section').filter({ hasText: '模拟外设启动' });
  await boot.locator('summary').click();
  assert.match(await boot.innerText(), /87 帧.*通过/);
  if (!source || source === process.env.SIANT_WEBUI_LEGACY) {
    assert.match(await boot.innerText(), /内核未核验/);
    assert.doesNotMatch(await boot.innerText(), /Cortex-M7/);
  }
  assert.match(await boot.innerText(), /发送超时|RX 传输错误/);
  await page.locator('#configuration').evaluate(el => el.scrollTop = 0);
  if (source) await capture(page, 'cubemx-evidence');
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  if (source) await capture(page, 'cubemx-evidence-mobile');
  const options = page.locator('.cube-section').filter({ hasText: 'OCTOSPIM' });
  await options.locator('summary').click();
  assert.ok((await options.locator('.blocked').count()) > 0);
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await page.locator('#ioc-tab').click();
  assert.equal(await page.locator('#adopt-ioc').isEnabled(), true);
});

test('configuration preview exports an independently checked JSON, with changes and conflicts', async t => {
  const { page, service } = await open(t);
  await page.locator('#open-configuration').click();
  await page.locator('#config-status.valid').waitFor();
  await page.locator('#config-rx_stream').selectOption('7');
  await page.locator('#config-tx_pin').selectOption('PB10');
  assert.equal(await page.locator('#export-configuration').isVisible(), false);
  await page.locator('#check-configuration').click();
  await page.locator('#config-status.valid').waitFor();
  assert.match(await page.locator('#resources').innerText(), /Stream 7 · IRQ 47/);
  assert.match(await page.locator('#change-summary').innerText(), /2 项设置变更，9 项资源变化/);
  await capture(page, 'configuration');
  const download = page.waitForEvent('download');
  await page.locator('#export-configuration').click();
  const stream = await (await download).createReadStream();
  let raw = '';
  for await (const chunk of stream) raw += chunk.toString();
  const report = JSON.parse(raw);
  assert.equal(report.settings.rx_stream, 7);
  assert.equal(report.settings.tx_pin, 'PB10');
  assert.equal(report.deployable, false);
  assert.equal(report.hardware_verified, false);
  assert.match(report.input_sha256, /^[a-f0-9]{64}$/);
  await page.locator('#reset-configuration').click();
  await page.locator('#config-status.valid').waitFor();
  assert.equal(await page.locator('#config-rx_stream').inputValue(), '0');
  assert.equal(service.cluster.jobs.length, 0);
  assert.equal(service.router.status().owner, null);
});

test('IOC file and registered sample require native review before ZIP download', async t => {
  const { page, service } = await open(t);
  await page.locator('#open-configuration').click();
  await page.locator('#ioc-tab').click();
  assert.equal(await page.locator('#ioc-analyze').isDisabled(), true);
  await page.locator('#ioc-sample').click();
  await page.locator('#ioc-report').waitFor();
  assert.match(await page.locator('#ioc-report').innerText(), /CubeMX 生成未核验/);
  assert.equal(await page.locator('#config-rx_pin').inputValue(), 'PB11');
  assert.equal(await page.locator('#config-tx_pin').isDisabled(), true);
  assert.equal(await page.locator('#export-project').isVisible(), false);
  const sample = await readFile(new URL('../../configs/boards/h723-lab.ioc', import.meta.url));
  const choose = buffer => page.locator('#ioc-file').setInputFiles({ name: 'review.ioc', mimeType: 'text/plain', buffer });
  await choose(Buffer.concat([sample, Buffer.from('\nUSART3.BaudRate=3000000\n')]));
  await page.locator('#ioc-analyze').click();
  await page.locator('#config-error').waitFor();
  assert.match(await page.locator('#config-error').innerText(), /IOC_DUPLICATE/);
  assert.equal(await page.locator('#adopt-ioc').isVisible(), false);
  const real = process.env.SIANT_WEBUI_IOC;
  const source = real ? await readFile(real) : sample;
  await choose(source);
  assert.equal(await page.locator('#ioc-filename').innerText(), 'review.ioc');
  await page.locator('#ioc-analyze').click();
  await page.locator('#ioc-report').waitFor();
  const inputHash = await page.locator('#config-hash').innerText();
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await capture(page, real ? 'ioc-generated' : 'ioc-sample');
  await page.locator('#ioc-report details summary').nth(1).click();
  await page.locator('#ioc-report details[open] p').first().waitFor();
  assert.doesNotMatch(await page.locator('#ioc-report').innerText(), /\/home\/|\/tmp\/|[A-Z]:\\/);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await capture(page, real ? 'ioc-generated-mobile' : 'ioc-sample-mobile');
  await page.locator('#adopt-ioc').click();
  await page.locator('#config-status.valid').waitFor();
  assert.equal(await page.locator('#config-hash').innerText(), inputHash);
  assert.equal(await page.locator('#config-tx_pin').isEnabled(), true);
  const downloading = page.waitForEvent('download');
  await page.locator('#export-project').click();
  const download = await downloading;
  assert.match(download.suggestedFilename(), /^h723-lab-preview-[0-9a-f]{12}\.zip$/);
  const archive = await readFile(await download.path());
  assert.equal(archive.readUInt32LE(0), 0x04034b50);
  await page.locator('#config-rx_stream').selectOption('7');
  assert.equal(await page.locator('#export-project').isDisabled(), true);
  assert.equal(service.cluster.jobs.length, 0);
  assert.equal(service.router.status().owner, null);
});

test('mobile configuration shows a conflicting DMA stream and corrects a low baud timeout', async t => {
  const { page } = await open(t, 390, 844);
  await page.locator('#open-configuration').click();
  await page.locator('#config-status.valid').waitFor();
  await page.locator('#config-rx_stream').selectOption('1');
  await page.locator('#check-configuration').click();
  await page.locator('#config-status.invalid').waitFor();
  assert.match(await page.locator('#config-error').innerText(), /STREAM_CONFLICT/);
  assert.match(await page.locator('#config-error').innerText(), /dma.rx、dma.tx/);
  assert.equal(await page.locator('#configuration').evaluate(el => el.scrollWidth === el.clientWidth), true);
  await capture(page, 'configuration-mobile');
  await page.locator('#config-rx_stream').selectOption('2');
  await page.locator('#config-baud').selectOption('115200');
  await page.locator('#check-configuration').click();
  await page.locator('#config-status.invalid').waitFor();
  assert.match(await page.locator('#config-error').innerText(), /最少 48 ms/);
  await page.locator('#config-timeout_ms').selectOption('50');
  await page.locator('#check-configuration').click();
  await page.locator('#config-status.valid').waitFor();
  assert.equal(await page.locator('#export-configuration').isEnabled(), true);
});
