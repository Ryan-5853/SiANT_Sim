import test from 'node:test';
import assert from 'node:assert/strict';
import { fixture, firstKey, otherKey, indexFor, sha } from './feedback-fixture.mjs';
import { verifyHalReview } from '../../apps/manager/hal-review.mjs';
import { open, capture } from './browser-harness.mjs';

test('synthetic HAL review binds archive, routes, per-step bytes, frame scope and independent restore ranges', () => {
  const { cases, full, doc, verify } = fixture();
  const { index, groups } = verify();
  assert.equal(index.records[firstKey].count, 41);
  assert.equal(index.records[otherKey].count, 0);
  const record = groups.get(firstKey);
  assert.equal(index.records[firstKey].sha256, sha(JSON.stringify(record)));
  assert.equal(record.hardware_verified, false);
  assert.equal(record.timed, false);
  assert.equal(record.deployable, false);
  const raw = Buffer.from(JSON.stringify(doc));
  for (const pin of [null, sha('unreviewed')]) {
    assert.throws(() => verifyHalReview(raw, pin, cases, full), /SHA-256/);
  }
  for (const bad of [{ hardware_verified: true }, { deployable: true }, { timed: true },
    { revision: 'old' }, { complete: false }, { full_sha256: sha('other') },
    { runs: [] }, { runs: [...doc.runs, doc.runs[0]] }]) {
    assert.throws(() => verify({ ...doc, ...bad }), /HAL/);
  }
  for (const bad of [{ key: 'tiny-zero-f32' }, { key: otherKey }, { schedule: 'serial' }, { rx: 1 },
    { elf_sha256: sha('test ELF 2') }, { restore_sha256: null }, { restore_frames: 0 },
    { first: -1 }, { last: 512 }, { last: 126 }, { last: 143 }, { kind: 'continuous' },
    { steps_sha256: sha('different positions') }, { workload_batches: 21 }, { mcu_frames: 0 }]) {
    assert.throws(() => verify({ ...doc, runs: [{ ...doc.runs[2], ...bad }] }), /HAL/);
  }
  assert.throws(() => verify({ ...doc, runs: [{ ...doc.runs[0], last: 7 }] }), /位置与运行方式/);
  assert.throws(() => verify({ ...doc, runs: [{ ...doc.runs[1], restore_sha256: null }] }), /位置与运行方式/);
});

test('HAL MMIO is optional per legacy route, uniform within each run type and bound to the model digest', () => {
  const { doc, verify, add } = fixture();
  const legacy = verify();
  assert.ok(legacy.groups.get(firstKey).runs.every(r => !Object.hasOwn(r, 'mmio')));
  add(0, 0, 0, 'pipeline', 'segment', otherKey);
  for (const row of doc.runs) {
    if (row.key === otherKey) row.mmio = 'hooks';
    else if (row.kind === 'continuous') row.mmio = 'audit';
    else if (row.schedule === 'paired') row.mmio = 'hooks';
    else if (row.rx === 0) row.mmio = 'pages';
  }
  const { groups, index } = verify();
  const record = groups.get(firstKey);
  assert.deepEqual(record.runs.map(r => r.mmio), doc.runs.filter(r => r.key === firstKey).map(r => r.mmio));
  assert.equal(index.records[firstKey].sha256, sha(JSON.stringify(record)));
  assert.equal(groups.get(otherKey).runs[0].mmio, 'hooks');
  const tagged = structuredClone(record);
  tagged.runs[0].mmio = 'hooks';
  assert.notEqual(index.records[firstKey].sha256, sha(JSON.stringify(tagged)));
  const [a, b] = doc.runs.slice(1, 3);
  for (const mmio of ['other', 'PAGES', null, false, ['pages'], 'hooks', 'audit', undefined]) {
    const changed = { ...b, mmio };
    for (const runs of [[a, changed], [changed, a]]) {
      assert.throws(() => verify({ ...doc, runs }), /MMIO/);
    }
  }
  assert.throws(() => verify({ ...doc, runs: [{ ...a, mmio: 'unknown' }] }), /MMIO/);
});

// All three responses are synthetic and intercepted inside this one test.
// Production has no endpoint to inject or select a review pin.
test('synthetic HAL view distinguishes adjacent segments, missing coverage and delayed responses',
  { timeout: 30000 }, async t => {
    const { page } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
    const { cases, full, verify } = fixture();
    const extra = verify();
    const index = indexFor(cases, full, extra);
    let pending = Promise.withResolvers(), corrupt = false;
    await page.route('**/api/v1/feedback**', route => {
      const [key, section] = new URL(route.request().url()).pathname.split('/').slice(4);
      if (!key) return route.fulfill({ json: index });
      if (!section) return route.fulfill({ json: cases.get(key) });
      if (pending) return pending.resolve(route);
      const data = structuredClone(extra.groups.get(key));
      if (corrupt) data.runs[0].last = 7;
      return route.fulfill({ json: data });
    });
    async function deliver() {
      const route = await pending.promise;
      pending = null;
      const key = new URL(route.request().url()).pathname.split('/').at(-2);
      await route.fulfill({ json: extra.groups.get(key) });
      await (await route.request().response()).finished();
    }
    const panel = page.locator('#feedback-hal');
    const lanes = panel.locator('.fb-hal-lane');
    const position = page.locator('#feedback-reader input[type=number]');
    const model = page.locator('#feedback-case');
    const loaded = () => page.locator('#connection.connected').waitFor();
    await page.click('#open-feedback');
    await panel.waitFor();
    await position.fill('127');
    await deliver();
    await loaded();
    assert.match(await panel.innerText(), /位置 127 · 3\/4 路有记录/);
    assert.deepEqual(await lanes.first().locator('.fb-hal-pairs b').allInnerTexts(),
      ['同一段','分属两段','仅 384','同一段']);
    assert.match(await lanes.first().innerText(), /去重 24 个位置/);
    assert.match(await lanes.nth(1).innerText(), /无整程连跑记录[\s\S]*去重 512 个位置/);
    assert.match(await lanes.last().innerText(), /当前位置无记录/);
    await lanes.first().locator('summary').click();
    await lanes.first().locator('select').selectOption({ label: '127–128 · 恢复段' });
    assert.match(await lanes.first().innerText(), /恢复帧 900/);
    assert.match(await lanes.first().innerText(), /外设访问 MMIO · 未记录/);
    await lanes.first().locator('summary').click();
    await lanes.first().locator('.fb-hal-pairs button').last().click();
    assert.equal(await position.inputValue(), '510');
    await page.getByRole('button', { name: '下一位置' }).click();
    assert.match(await page.locator('.fb-point').innerText(), /不再回送/);
    await panel.evaluate(node => {
      const note = document.createElement('p');
      note.className = 'fb-caution';
      note.textContent = '合成测试数据 · 仅供版面和交互复核，本图不代表实验结果。';
      node.prepend(note);
    });
    for (const width of [1440,390,320]) {
      await page.setViewportSize({ width, height: width === 1440 ? 960 : 844 });
      await panel.evaluate(n => n.scrollIntoView({ block: 'start' }));
      assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth));
      await capture(page, 'feedback-synthetic-hal-' + width);
    }
    // Transition to another model before the previous HAL-only read returns.
    await model.selectOption(otherKey);
    await loaded();
    pending = Promise.withResolvers();
    await model.selectOption(firstKey);
    const delayed = await pending.promise;
    pending = null;
    await model.selectOption(otherKey);
    await loaded();
    await delayed.fulfill({ json: extra.groups.get(firstKey) });
    await (await delayed.request().response()).finished();
    assert.match(await panel.innerText(), /0\/4 路有记录/);
    assert.equal(await panel.locator('select').count(), 0);
    corrupt = true;
    await model.selectOption(firstKey);
    await panel.locator('.fb-caution').waitFor();
    assert.equal(await lanes.count(), 0);
    pending = Promise.withResolvers();
    await model.selectOption(otherKey);
    await pending.promise;
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));
    await deliver();
    await page.getByText('补充记录未核验').waitFor();
    assert.equal(await lanes.count(), 0);
    assert.equal(await position.inputValue(), '511');
  });

test('synthetic full HAL coverage filters overlapping records and never reuses a verdict on reread',
  { timeout: 30000 }, async t => {
    const { page } = await open(t, 390, 844, undefined, '', { tickMs: 0 });
    const { cases, full, verify, doc, add } = fixture();
    const key = 'canonical-w4a8';
    doc.runs = [];
    for (const name of cases.keys()) {
      for (const schedule of ['pipeline','paired']) for (const rx of [0,2]) {
        for (const [lo, hi] of [[0,0],[127,128],[255,256],[383,384],[510,511]]) {
          add(lo, hi, rx, schedule, 'segment', name);
        }
        if (schedule === 'paired' && ((name === key && rx === 2) || ([firstKey, otherKey].includes(name) && rx === 0))) {
          for (let i = 0; i < 512; i += 16) add(i, i + 15, rx, schedule, 'segment', name);
          if (name === key) add(0, 511, rx, schedule, 'continuous', name);
        }
      }
    }
    assert.equal(doc.runs.length, 217);
    for (const row of doc.runs) {
      row.mmio = row.kind === 'continuous' ? 'hooks' : row.rx === 2 ? 'pages' : 'audit';
    }
    doc.runs.reverse();
    let extra = verify(), hold;
    const original = extra.groups.get(key);
    const smaller = verify({ ...doc, runs: doc.runs.filter(r =>
      r.key === key && r.first >= 16 && r.last <= 63) });
    await page.route('**/api/v1/feedback**', route => {
      const [id, section] = new URL(route.request().url()).pathname.split('/').slice(4);
      if (!id) return route.fulfill({ json: indexFor(cases, full, extra) });
      if (!section) return route.fulfill({ json: cases.get(id) });
      if (hold) return hold.resolve(route);
      return route.fulfill({ json: extra.groups.get(id) });
    });
    const ready = () => page.locator('#connection.connected').waitFor();
    const position = page.locator('#feedback-reader input[type=number]');
    const panel = page.locator('#feedback-hal'), lane = panel.locator('.fb-hal-lane').last();
    const summary = lane.locator('summary'), select = lane.locator('select');
    const filter = lane.locator('input[type=checkbox]');
    const model = page.locator('#feedback-case'), reread = page.locator('#read-feedback');
    const options = () => select.locator('option').allTextContents();
    const focus = locator => locator.evaluate(node => node === document.activeElement);
    await page.locator('#open-side').press('Enter');
    await page.locator('#open-feedback').press('Enter');
    await model.waitFor();
    await ready();
    await model.selectOption(key);
    await ready();
    assert.match(await lane.innerText(), /连跑与独立段[\s\S]*去重 512 个位置/);
    assert.deepEqual(await lane.locator('.fb-hal-pairs b').allInnerTexts(),
      ['同段及分段','同段及分段','同段及分段','同一段']);
    await summary.press('Enter');
    await page.keyboard.press('Tab');
    assert.ok(await focus(filter));
    assert.deepEqual(await options(), ['0–511 · 整程连跑','496–511 · 恢复段','510–511 · 恢复段']);
    assert.equal(await select.inputValue(), '510–511 · 恢复段');
    assert.match(await page.locator('.fb-point').innerText(), /不再回送/);
    assert.match(await lane.innerText(), /pages（外设页模拟）/);
    await page.keyboard.press('Tab');
    assert.ok(await focus(select));
    await page.keyboard.press('Home');
    assert.equal(await select.inputValue(), '0–511 · 整程连跑');
    assert.match(await lane.innerText(), /hooks（常规访问钩子）/);
    await page.keyboard.press('End');
    assert.match(await lane.innerText(), /pages（外设页模拟）/);
    await page.keyboard.press('Shift+Tab');
    await page.keyboard.press('Space');
    assert.equal((await options()).length, 38);
    await page.keyboard.press('Tab');
    assert.ok(await focus(select));
    await page.keyboard.press('Home');
    assert.match(await lane.innerText(), /这条记录不含位置 511/);
    await page.keyboard.press('Shift+Tab');
    await page.keyboard.press('Space');
    assert.equal(await select.inputValue(), '510–511 · 恢复段');
    const slider = page.locator('#feedback-reader input[type=range]');
    await position.fill('126');
    assert.equal(await select.inputValue(), '112–127 · 恢复段');
    await lane.locator('.fb-hal-pairs button').first().press('Enter');
    assert.ok(await focus(slider));
    assert.equal(await position.inputValue(), '127');
    assert.equal(await select.inputValue(), '127–128 · 恢复段');
    await page.keyboard.press('ArrowRight');
    assert.equal(await position.inputValue(), '128');
    assert.deepEqual(await options(), ['0–511 · 整程连跑','127–128 · 恢复段','128–143 · 恢复段']);
    const audit = panel.locator('.fb-hal-lane').nth(2);
    await audit.locator('summary').press('Enter');
    assert.match(await audit.innerText(), /audit（访问钩子并记录外设轨迹）/);
    await page.setViewportSize({ width: 320, height: 812 });
    await audit.evaluate(node => {
      const note = document.createElement('p');
      note.className = 'fb-caution';
      note.textContent = '合成界面测试 · 本图不代表实验结果';
      node.prepend(note);
      node.scrollIntoView({ block: 'start' });
      window.scrollBy(0, -68); // Keep the synthetic-data notice below the fixed page header.
    });
    await capture(page, 'feedback-synthetic-hal-mmio-320');
    assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth));
    await reread.press('Enter');
    await ready();
    assert.equal(await model.inputValue(), key);
    assert.equal(await position.inputValue(), '128');
    assert.equal(await lane.locator('details[open]').count(), 0);

    hold = Promise.withResolvers();
    await reread.press('Enter');
    const late = await hold.promise;
    assert.equal(await lane.count(), 0);
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));
    await page.getByText('补充记录未核验').waitFor();
    hold = null;
    extra = smaller;
    await reread.press('Enter');
    await ready();
    await late.fulfill({ json: original });
    await (await late.request().response()).finished();
    assert.match(await panel.innerText(), /位置 128 · 0\/4 路有记录/);
    await summary.press('Space');
    assert.equal(await lane.locator('code').count(), 0);
    assert.match(await lane.innerText(), /位置 128 无记录/);
    assert.doesNotMatch(await lane.innerText(), /MMIO/);
    await position.fill('32');
    assert.deepEqual(await options(), ['32–47 · 恢复段']);
    const record = smaller.groups.get(key).runs.find(row => row.first === 32);
    assert.equal(await lane.locator('code').last().innerText(), record.report_sha256);
    extra = null;
    await reread.press('Enter');
    await ready();
    assert.equal(await panel.count(), 0);
    assert.equal(await model.inputValue(), key);
    assert.equal(await position.inputValue(), '32');
  });
