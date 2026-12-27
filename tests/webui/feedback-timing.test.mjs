import test from 'node:test';
import assert from 'node:assert/strict';
import { verifyStreamTiming } from '../../apps/manager/stream-timing.mjs';
import { open, capture } from './browser-harness.mjs';
import { fixture, firstKey, otherKey, indexFor, sha } from './feedback-fixture.mjs';

// Small, predictable test times. These are never used as measured results.
function syntheticTiming({ cases, full }) {
  const doc = {
    schema: 'siant-stream-timing-view-v1', revision: 'f5277be95690e25094640a3f3a456d3558ae6075',
    full_sha256: full, timing_summary_sha256: sha('synthetic timing'), positions: 512,
    mode: 'timing', numeric: false, hardware_verified: false, deployable: false, norm_policy: 'stream', runs: [],
  };
  for (const key of [firstKey, otherKey, 'canonical-w4a8']) {
    const model = cases.get(key);
    for (const data_Bps of [64000000,52000000]) for (const run of model.long.schedules) {
      const base = (1 + doc.runs.length) * 100000000;
      const id = key + run.schedule;
      doc.runs.push({
        key, data_Bps, schedule: run.schedule, image_sha256: model.image_sha256,
        request_sha256: sha(id + 'req'), reply_sha256: sha(id + 'reply'),
        result_sha256: sha(id + data_Bps), comparison_sha256: sha(id + 'both'),
        input_ids: model.long.steps.map(step => step.input_id), batches: [...run.batches],
        elapsed_ns: model.long.steps.map((_, i) => base + 1000000 * i),
      });
    }
  }
  function verify(report = doc) {
    const bytes = Buffer.from(JSON.stringify(report));
    return verifyStreamTiming(bytes, sha(bytes), cases, full);
  }
  return { doc, verify };
}

test('stream timing requires all twelve scoped rows and every recorded ID, batch and frame digest', () => {
  const source = fixture(), { doc, verify } = syntheticTiming(source);
  const unordered = { ...doc, runs: [...doc.runs].reverse() };
  const { index, groups } = verify(unordered);
  assert.equal(groups.size, 3);
  assert.equal(groups.has('balanced-w8a8'), false);
  const group = groups.get(firstKey);
  assert.deepEqual(index.records[firstKey], { count: 4, sha256: sha(JSON.stringify(group)) });
  assert.deepEqual(group.runs.map(row => [row.data_Bps, row.schedule]), [
    [64000000,'pipeline'], [64000000,'paired'], [52000000,'pipeline'], [52000000,'paired'],
  ]);
  assert.equal(group.numeric, false);
  assert.equal(group.hardware_verified, false);
  assert.equal(group.deployable, false);
  const [first] = group.runs;
  assert.equal(first.ttft_ns, 510000000);
  assert.equal(first.steady_intervals, 507);
  assert.equal(first.steady_tokens_per_second, 1e9 / 358000000);
  assert.equal(first.sim_time_ns, 512 * 355500000);
  assert.equal(first.elapsed_ns[511], 611000000);
  assert.equal(first.input_ids, undefined);
  const bytes = Buffer.from(JSON.stringify(doc));
  for (const pin of [null, sha('not approved')]) {
    assert.throws(() => verifyStreamTiming(bytes, pin, source.cases, source.full), /SHA-256/);
  }
  for (const edit of [
    { revision: 'stale' }, { mode: 'full' }, { positions: 511 }, { hardware_verified: true },
    { deployable: true }, { numeric: true }, { norm_policy: 'resident' }, { full_sha256: sha('stale') },
    { timing_summary_sha256: null }, { runs: doc.runs.slice(1) }, { runs: [...doc.runs,doc.runs[0]] },
  ]) assert.throws(() => verify({ ...doc, ...edit }), /Timing/);
  for (const field of ['request_sha256','reply_sha256']) {
    const alias = structuredClone(doc);
    for (const i of [0, 2]) alias.runs[i][field] = alias.runs[1][field];
    assert.throws(() => verify(alias), /跨调度帧/);
  }
  for (const mutate of [
    r => r.key = 'balanced-w8a8', r => r.schedule = 'paired', r => r.data_Bps = 52000000,
    r => r.image_sha256 = sha('wrong image'), r => r.request_sha256 = sha('new request'),
    r => r.reply_sha256 = sha('new reply'), r => r.comparison_sha256 = sha('wrong audit'),
    r => r.result_sha256 = doc.runs[2].result_sha256, r => r.input_ids[511]++, r => r.batches[128]--,
    r => r.input_ids.pop(), r => r.batches.pop(), r => r.elapsed_ns.pop(), r => r.elapsed_ns[4] = 0,
    r => r.elapsed_ns[5] = -1, r => r.elapsed_ns[0] = 0.2, r => r.elapsed_ns[511] = Number.MAX_SAFE_INTEGER,
  ]) {
    const row = structuredClone(doc.runs[0]);
    mutate(row);
    assert.throws(() => verify({ ...doc, runs: [row, ...doc.runs.slice(1)] }), /Timing/);
  }
});

test('synthetic timing follows the selected position, survives independent HAL failures and rejects stale rows',
  { timeout: 30000 }, async t => {
    const { page } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
    const source = fixture(), { cases, full } = source;
    const hal = source.verify(), timing = syntheticTiming(source).verify();
    const list = indexFor(cases, full);
    let includeTiming = true, includeHal = false, corrupt, pending;
    await page.route('**/api/v1/feedback**', route => {
      const [id, section] = new URL(route.request().url()).pathname.split('/').slice(4);
      if (!id) return route.fulfill({ json: {
        ...list, hal_review: includeHal ? hal.index : undefined,
        stream_timing: includeTiming ? timing.index : undefined,
      } });
      if (!section) return route.fulfill({ json: cases.get(id) });
      if (section === 'timing' && pending) return pending.resolve(route);
      const group = structuredClone((section === 'timing' ? timing : hal).groups.get(id));
      if (corrupt === section) group.hardware_verified = true;
      return route.fulfill({ json: group });
    });
    const panel = page.locator('#feedback-timing'), other = page.locator('#feedback-hal');
    const ready = () => page.locator('#connection.connected').waitFor();
    const failure = () => page.getByText('补充记录未核验').waitFor();
    const model = page.locator('#feedback-case'), reread = page.locator('#read-feedback');
    const slider = page.locator('#feedback-reader input[type=range]');
    const step = panel.locator('tbody tr').first().locator('td').first();
    await page.click('#open-feedback');
    await model.waitFor();
    await ready();
    assert.equal(await other.count(), 0);
    assert.match(await panel.innerText(), /位置 511[\s\S]*合成参数[\s\S]*未实测/);
    assert.deepEqual(await panel.locator('tbody tr').first().locator('td').allInnerTexts(),
      ['0.611','0.510','2.793']);
    await panel.locator('summary').press('Enter');
    const timingSource = panel.locator('select');
    await timingSource.press('End');
    assert.match(await panel.innerText(), /911,000,000 ns/);
    await slider.press('Home');
    assert.equal(await step.innerText(), '0.100');
    assert.match(await panel.innerText(), /400,000,000 ns/);
    await page.locator('#feedback-reader input[type=number]').fill('128');
    assert.equal(await step.innerText(), '0.228');
    assert.match(await panel.innerText(), /528,000,000 ns/);
    assert.equal(await panel.locator('code').first().innerText(), timing.groups.get(firstKey).runs[3].result_sha256);
    await panel.locator('summary').press('Enter');
    await panel.evaluate(node => {
      const note = document.createElement('p');
      note.textContent = '合成界面测试 · 表中数字仅用于测试';
      note.className = 'fb-caution';
      node.prepend(note);
    });
    for (const width of [1440,390,320]) {
      await page.setViewportSize({ width, height: width === 1440 ? 960 : 844 });
      await page.locator('#feedback-reader').evaluate(n => n.scrollIntoView({ block: 'start' }));
      assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth));
      await capture(page, 'feedback-synthetic-timing-' + width);
    }
    includeHal = true;
    corrupt = 'timing';
    await reread.press('Enter');
    await failure();
    assert.equal(await panel.locator('table').count(), 0);
    assert.equal(await other.locator('.fb-hal-lane').count(), 4);
    corrupt = 'segments';
    await reread.press('Enter');
    await failure();
    assert.equal(await other.locator('.fb-hal-lane').count(), 0);
    assert.equal(await step.innerText(), '0.228');
    corrupt = null;
    // Coordinates chosen while the supplement loads take priority over its default last step.
    pending = Promise.withResolvers();
    await model.selectOption(otherKey);
    const selected = await pending.promise;
    pending = null;
    await page.locator('#feedback-reader input[type=number]').fill('127');
    await selected.fulfill({ json: timing.groups.get(otherKey) });
    await ready();
    assert.equal(await step.innerText(), '0.627');
    await model.selectOption(firstKey);
    await ready();
    assert.equal(await step.innerText(), '0.611');
    pending = Promise.withResolvers();
    await model.selectOption(otherKey);
    const delayed = await pending.promise;
    pending = null;
    await model.selectOption('balanced-w4a8');
    await ready();
    await delayed.fulfill({ json: timing.groups.get(otherKey) });
    await (await delayed.request().response()).finished();
    assert.equal(await panel.count(), 0);
    assert.equal(await other.locator('.fb-hal-lane').count(), 4);
    pending = Promise.withResolvers();
    await model.selectOption(firstKey);
    const offline = await pending.promise;
    pending = null;
    await other.locator('.fb-hal-lane').last().waitFor();
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));
    await failure();
    await offline.fulfill({ json: timing.groups.get(firstKey) });
    await (await offline.request().response()).finished();
    assert.equal(await panel.locator('table').count(), 0);
    assert.equal(await other.locator('.fb-hal-lane').count(), 4);
    includeTiming = false;
    await reread.press('Enter');
    await ready();
    assert.equal(await panel.count(), 0);
    assert.equal(await other.locator('.fb-hal-lane').count(), 4);
  });
