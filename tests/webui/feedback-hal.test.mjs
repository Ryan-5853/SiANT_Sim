import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { verifyHalReview } from '../../apps/manager/hal-review.mjs';
import { open, capture } from './browser-harness.mjs';

// Generated in memory, never placed under runs or accepted by the CLI.
// Small counters and predictable IDs are deliberately unlike real evidence.
const sha = value => createHash('sha256').update(value).digest('hex');
const firstKey = 'canonical-f32', otherKey = 'canonical-w8a8';
const flags = { hardware_verified: false, deployable: false, timed: false };
const base = { archive: '0aaad35', ...flags };

function fixture() {
  const cases = new Map(), full = sha('synthetic Full');
  const steps = Array.from({ length: 512 }, (_, position) => ({
    position, sha256: sha('synthetic ' + position), logits_sha256: sha('scores ' + position),
    input_id: position, top1: position + 1, top2: 0, top1_f32le: '0000803f', top2_f32le: '00000000',
  }));
  const schedules = ['pipeline','paired'].map((schedule, n) => ({
    schedule, paths: [0,2].map(rx => ({ id: 'hal-rx' + rx, elf_sha256: sha('test ELF ' + rx) })),
    batches: Array(512).fill(10 - n), workload_batches: 512 * (10 - n), mcu_frames: 512 * 5 + 8,
    nodes: [], dma_segments: 16, dma_commits: 8, load_bytes: 64, store_bytes: 32, received: 96,
    report_sha256: sha('fixture'), replay_sha256: sha('requests'), replies_sha256: sha('responses'),
  }));
  for (const key of [firstKey, otherKey]) cases.set(key, {
    ...base, key, image_sha256: sha('fixture ' + key), precision: key.split('-')[1],
    short: { positions: 7, steps: steps.slice(0, 7), schedules },
    long: { steps, schedules, positions: 512, generated_ids: steps.slice(4).map(s => s.top1), vocab: 1024,
      checkpoints_sha256: sha('synthetic state'), resident: { batches: 4096, reused_bytes: 1024 } },
    attention: { samples: [0,6,127,128,255,256,383,384,511].map(position => ({ position })) },
  });
  const doc = {
    schema: 'siant-hal-segments-review-v1', revision: 'd9387a005d8565e5448cb9ccab3fb05f0cec44b8',
    ...flags, complete: true, full_sha256: full, runs: [],
  };
  function add(first, last, rx = 0, schedule = 'pipeline', kind = 'segment') {
    const hashes = steps.slice(first, last + 1).map(step => step.sha256).join('');
    doc.runs.push({ kind, first, last, key: firstKey, rx, schedule, image_sha256: cases.get(firstKey).image_sha256,
      elf_sha256: sha('test ELF ' + rx), report_sha256: sha('test report ' + doc.runs.length),
      restore_sha256: kind === 'segment' ? sha('metadata ' + first) : null,
      restore_frames: 900 * Math.ceil(first / 128), steps_sha256: sha(Buffer.from(hashes, 'hex')),
      workload_batches: (last - first + 1) * (schedule === 'pipeline' ? 10 : 9),
      mcu_frames: (last - first + 1) * 5 });
  }
  add(0, 511, 0, 'pipeline', 'continuous');
  for (const [from, to] of [[0,15],[127,128],[255,255],[256,257],[384,384],[510,511],[511,511]]) add(from, to);
  for (let i = 0; i < 512; i += 16) add(i, i + 15, 2);
  add(127, 128, 0, 'paired');
  function verify(data = doc) {
    const bytes = Buffer.from(JSON.stringify(data));
    return verifyHalReview(bytes, sha(bytes), cases, full);
  }
  return { cases, full, doc, verify };
}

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

// All three responses are synthetic and intercepted inside this one test.
// Production has no endpoint to inject or select a review pin.
test('synthetic HAL view distinguishes adjacent segments, missing coverage and delayed responses',
  { timeout: 30000 }, async t => {
    const { page } = await open(t, 1440, 960, undefined, '', { tickMs: 0 });
    const { cases, full, verify } = fixture();
    const extra = verify();
    const keys = [firstKey, otherKey, 'canonical-w4a8', 'balanced-w8a8', 'balanced-w4a8', 'fitted-w4a8',
      ...['tiny-zero','tiny-dense'].flatMap(type => ['f32','w8a8','w4a8'].map(p => type + '-' + p))];
    const index = {
      ...base, available: true, hal_review: extra.index, sha256: { full, long: sha('fixture') },
      cases: keys.map(key => ({ key, precision: key.split('-').at(-1), short_positions: 7, has_long: true })),
      totals: { tiny: { routes: 0 }, smollm2: { routes: 0 }, long: { positions: 512 },
        attention: { routes: 0, checked_f32: 0 } },
    };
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
