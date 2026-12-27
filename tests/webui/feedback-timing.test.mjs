import test from 'node:test';
import assert from 'node:assert/strict';
import { sensitivityFixture } from './feedback-sensitivity-fixture.mjs';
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

test('board sensitivity binds the W4 paired 52 MB/s stream, all six cases, sources and intervals', t => {
  const { group, verify, write, files, hash } = sensitivityFixture(t, syntheticTiming);
  const verified = verify();
  assert.equal(verified.cases[1].name, 'command');
  assert.equal(verified.cases[2].parameters.data_Bps, 41600000);
  assert.deepEqual(verified.cases[0].blocks_ns, [123e9,128e9,128e9,128e9]);
  assert.equal(verified.totals.mcu_frames, 5 * 512);
  assert.equal(verified.totals.frames, 9 * 512);
  assert.ok(JSON.stringify(verified).length < 8192);
  assert.throws(() => verify(null), /summary.json SHA-256/);
  assert.throws(() => verify(undefined, null), /Timing/);
  for (const edit of [
    r => r.key = 'canonical-f32', r => r.timing_summary_sha256 = sha('unrelated'),
    r => r.runs[3].data_Bps = 64000000, r => r.runs[3].schedule = 'pipeline',
    r => r.runs[3].request_sha256 = sha('other frame'), r => r.runs[3].elapsed_ns[511]++,
  ]) {
    const changed = structuredClone(group);
    edit(changed);
    assert.throws(() => verify(undefined, changed), /单因素/);
  }
  for (const name of Object.keys(files)) {
    write(name, { synthetic: 'unbound' });
    assert.throws(() => verify(), /SHA-256/);
    write(name, files[name]);
  }
  // Rehash the mutated source as well: consistency cannot rest on the pin alone.
  for (const [name, edit] of [
    ['summary', r => r.numeric = true], ['summary', r => r.measured_hardware = true],
    ['summary', r => r.matched_pages--], ['summary', r => r.frames_per_case++],
    ['summary', r => r.cases.command.intervals.block_0.first = 0],
    ['summary', r => r.cases.baseline.edges_ns[511]++],
    ['summary', r => r.latency_rankings.steady.reverse()],
    ['experiment', r => r.norm_policy = 'resident'],
    ['experiment', r => r.parameters.payload.data_Bps = 39000000],
    ['experiment', r => r.parameters.setup.baud = 2400000],
    ['baseline', r => r.steps[511].request_bytes++],
    ['command', r => r.steps[128].reply_sha256 = sha('other reply')],
    ['ddr', r => r.steps[255].host_read_ns = 614700],
    ['gemv', r => r.steps[383].gemv_cycles++],
    ['payload', r => r.pages[31].request_sha256 = sha('other page')],
    ['setup', r => r.steps[510].start_ns++],
    ['setup', r => r.steps[511].dma_busy_ns++],
    ['baseline', r => r.steps[0].numeric = true],
  ]) {
    const changed = structuredClone(files[name]);
    edit(changed);
    const summary = name === 'summary' ? changed : structuredClone(files.summary);
    if (name === 'experiment') summary.experiment_sha256 = hash(changed);
    else if (name !== 'summary') summary.sha256[name] = hash(changed);
    write(name, changed);
    write('summary', summary);
    assert.throws(() => verify(hash(summary)), /单因素/);
    write(name, files[name]);
    write('summary', files.summary);
  }
});

test('board planning is keyboard accessible only on the verified W4 paired stream and retires on reread',
  { timeout: 30000 }, async t => {
    const { page } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
    const { verify, cases, full, key, group, groups, index, hash } = sensitivityFixture(t, syntheticTiming);
    const panel = page.locator('#feedback-sensitivity');
    const list = indexFor(cases, full);
    const report = verify();
    const { archive, schema, summary_sha256 } = report;
    let include = true, broken = false;
    const assembled = () => {
      const row = structuredClone(group);
      if (include) row.sensitivity = { ...report, measured_hardware: broken };
      return row;
    };
    await page.route('**/api/v1/feedback**', route => {
      const [id, endpoint] = new URL(route.request().url()).pathname.split('/').slice(4);
      if (!id) {
        const stream_timing = structuredClone(index);
        if (include) stream_timing.sensitivity = { archive, key, schema, summary_sha256 };
        stream_timing.records[key].sha256 = hash(assembled());
        return route.fulfill({ json: { ...list, stream_timing } });
      }
      if (!endpoint) return route.fulfill({ json: cases.get(id) });
      return route.fulfill({ json: id === key ? assembled() : groups.get(id) });
    });
    const ready = () => page.locator('#connection.connected').waitFor();
    const model = page.locator('#feedback-case');
    const reread = page.locator('#read-feedback');
    await page.click('#open-feedback');
    await model.waitFor();
    await ready();
    assert.equal(await panel.count(), 0);
    await model.selectOption(key);
    await ready();
    const heading = panel.locator(':scope > summary');
    await heading.press('Enter');
    assert.match(await panel.innerText(), /仅基础 W4A8 · 配对 · 52 MB\/s/);
    assert.match(await panel.innerText(), /服务时间增加 25%.*下降 20%.*未实测/);
    const selector = panel.locator('select');
    assert.equal(await selector.inputValue(), 'command');
    assert.deepEqual(await panel.locator('tr.chosen td').allInnerTexts(), ['5.600','0.893','+12.00%']);
    await page.keyboard.press('Tab');
    assert.ok(await selector.evaluate(s => document.activeElement === s));
    await page.keyboard.press('ArrowDown');
    assert.equal(await selector.inputValue(), 'payload');
    assert.match(await panel.innerText(), /固定开销和换向/);
    assert.deepEqual(await panel.locator('table').last().locator('tbody th').allInnerTexts(),
      ['5–127','128–255','256–383','384–511']);
    await page.keyboard.press('End');
    assert.match(await panel.innerText(), /0.50 ms/);
    await page.keyboard.press('Home');
    await panel.locator('.fb-hash summary').press('Enter');
    assert.match(await panel.innerText(), /4,608 个逻辑批次/);
    assert.equal(await panel.locator('code').nth(1).innerText(), report.cases[1].sha256);
    await panel.locator('.fb-hash summary').press('Enter');
    await panel.evaluate(section => {
      const banner = document.createElement('p');
      banner.className = 'fb-caution';
      banner.textContent = '合成界面测试 · 以下均为测试数字';
      section.querySelector('summary').after(banner);
    });
    for (const width of [1440,390,320]) {
      await page.setViewportSize({ width, height: width === 1440 ? 960 : 844 });
      await panel.evaluate(el => el.scrollIntoView({ block: 'start' }));
      assert.ok((await heading.boundingBox()).y >= 52);
      assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth));
      await capture(page, 'feedback-synthetic-sensitivity-' + width);
    }
    await page.locator('#feedback-modes [data-mode=short]').click();
    assert.equal(await panel.count(), 0);
    await page.locator('#feedback-modes [data-mode=long]').click();
    await panel.waitFor();
    await model.selectOption(otherKey);
    await ready();
    assert.equal(await panel.count(), 0);
    await model.selectOption(key);
    await ready();
    broken = true;
    await reread.press('Enter');
    await page.getByText('补充记录未核验').waitFor();
    assert.equal(await panel.count(), 0);
    include = false;
    await reread.press('Enter');
    await ready();
    assert.equal(await panel.count(), 0);
    assert.equal(await page.locator('#feedback-timing tbody tr').count(), 4);
  });
