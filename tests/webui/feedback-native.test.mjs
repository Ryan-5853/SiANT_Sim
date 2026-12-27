import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { verifyNativeLong } from '../../apps/manager/native-f32.mjs';
import { fixture, firstKey, otherKey, indexFor, sha } from './feedback-fixture.mjs';
import { open, capture } from './browser-harness.mjs';

// Build only synthetic counters and witnesses in memory. Production accepts
// no alternate digest, report URL or user-provided measurement.
function synthetic() {
  const { cases, full } = fixture();
  const item = cases.get(firstKey);
  item.short.generated_ids = item.long.generated_ids.slice(0, 3);
  item.short.vocab = 49152;
  for (const s of item.short.schedules) for (const path of s.paths) {
    Object.assign(path, { frames: 20, report_sha256: sha('report'), transport_sha256: sha('transport') });
  }
  const control = [504,3575,282,4649,314,7042,30];
  for (let i = 0; i < 5; i++) item.long.steps[i].input_id = control[i];
  const ids = item.long.steps.map(r => r.input_id);
  const widths = { h: 576, heads: 576, k: 192, logits: 49152, q: 576, q_rope: 576, v: 192, x: 576 };
  function series(tokens, total, cached = false) {
    const steps = tokens.map((input_id, position) => {
      const { top1, top2, top1_f32le, top2_f32le } = item.long.steps[position];
      const rank = { top1, top2, top1_f32le, top2_f32le, gap: 1 };
      const outside = position ? 0 : total;
      const omit = cached && position < 4;
      const native = outside ? 1 : 0;
      const point = { position, native, field: 'h', layer: 0, layer_producer_batch: 0, index: 0,
        ordered: 0, allowed: 0.0001, absolute_error: native, ratio: native * 10000 };
      const counts = Object.fromEntries(Object.keys(widths).map(name => [name, name === 'h' ? outside : 0]));
      if (omit) delete counts.logits;
      return { position, input_id, elements: omit ? 97920 : 147072, outside, differing_binary32: outside,
        native: omit ? null : rank, ordered: rank, native_sha256: sha('sim native ' + position),
        ordered_sha256: sha('sim ordered ' + position), first: outside ? point : null,
        worst: point, max_abs: point, outside_by_field: counts };
    });
    const n = steps.length, scored = n - (cached ? 4 : 0);
    const fields = {};
    for (const [field, width] of Object.entries(widths)) {
      fields[field] = { elements: width * (field === 'logits' ? scored : n * 30), outside: field === 'h' ? total : 0 };
    }
    const best = { position: 4, ...steps[4].ordered };
    return { steps, fields, input_ids: tokens, numeric_valid: false, outside: total, positions_outside: 1,
      elements: 97920 * n + scored * 49152, logits_outside: 0, first: steps[0].first, worst: steps[0].worst,
      max_abs: steps[0].max_abs, outside_by_layer: [total, ...Array(29).fill(0)],
      native_sha256: sha('sim native'), ordered_sha256: sha('sim ordered'), selection_logits_sha256: sha('scores'),
      scored_positions: scored, top1_equal: scored, selection_matches: n - 4, selections: n - 4,
      min_native_gap: best, min_ordered_gap: best, blocks: [0,128,256,384].map(start => ({
        start, end: start + 127, elements: 128 * 147072 - (cached && !start ? 4 * 49152 : 0),
        outside: start ? 0 : total, positions_outside: start ? 0 : 1, logits_outside: 0,
      })) };
  }
  const source = { validation_sha256: sha('validation'), reference_sha256: sha('reference') };
  const doc = {
    schema: 'siant-d5-native-long-1', revision: '93efa2f097d58c2a74874c7e644dbc9b0cee75a2',
    reference: 'ordered-binary32', cpu_threads: 1, dtype: 'float32', attention: 'eager', field_widths: widths,
    diagnostic_only: true, measured_hardware: false, numeric_valid: false, atol: 0.0001, rtol: 0.001,
    torch: '2.8.0+cpu', transformers: '4.52.4', image_sha256: item.image_sha256, weights_sha256: sha('test'),
    firmware_sha256: item.long.checkpoints_sha256, input_ids: ids, generated_ids: item.long.generated_ids,
    validation: { '53155b3/greedy/canonical-f32/full': {
      positions: 512, raw_sha256: source.validation_sha256, reference_sha256: source.reference_sha256,
    } },
    archive_sha256: Object.fromEntries(item.long.schedules.map(r => [
      'dc076eb/long/canonical-f32-' + r.schedule + '.json', r.report_sha256,
    ])),
    uncached_shape: { inputs: [512], logits: 512, use_cache: false },
    cached_shape: { prefill: 5, single_steps: 507, logits: 508, missing_logits: [0,1,2,3], use_cache: true },
    control_1: { ...series(control, 23), cpu_threads: 1 }, control_2: { ...series(control, 20), cpu_threads: 2 },
    cached: series(ids, 3, true), uncached: series(ids, 7), common_outside_by_position: [2, ...Array(511).fill(0)],
  };
  function verify(report = doc, pin) {
    const bytes = Buffer.from(JSON.stringify(report));
    return verifyNativeLong(bytes, pin === undefined ? sha(bytes) : pin, item, source, full);
  }
  return { cases, full, doc, verify };
}

test('native F32 validates both shapes, omissions, controls, scores, counters and failing coordinates', () => {
  const { doc, verify } = synthetic();
  const { index, group } = verify();
  assert.equal(sha(JSON.stringify(group)), index.sha256);
  assert.equal(group.cached.by_position.top1[3], null);
  assert.equal(group.cached.by_position.logits_outside[3], null);
  assert.equal(group.cached.by_position.top1[4], 5);
  assert.equal(group.uncached.by_position.top1[511], 512);
  assert.equal(group.numeric_valid, false);
  assert.equal(group.uncached.selection_matches, 508);
  assert.throws(() => verify(doc, null), /SHA-256/);
  assert.throws(() => verify(doc, sha('stale')), /SHA-256/);
  const clean = JSON.stringify(doc);
  for (const edit of [
    d => d.measured_hardware = true, d => d.diagnostic_only = false, d => d.numeric_valid = true,
    d => d.hardware_verified = true, d => d.deployable = true, d => d.timed = true,
    d => d.rtol = 0.01, d => d.cpu_threads = 2, d => d.firmware_sha256 = sha('unrelated'),
    d => d.validation['53155b3/greedy/canonical-f32/full'].raw_sha256 = sha('unrelated'),
    d => d.archive_sha256['dc076eb/long/canonical-f32-paired.json'] = sha('unrelated'),
    d => d.control_2.cpu_threads = 1, d => d.control_1.input_ids[5] = 260, d => d.uncached_shape.logits = 508,
    d => d.cached_shape.missing_logits.pop(), d => d.cached.steps[3].native = d.uncached.steps[3].native,
    d => d.cached.steps[4].native = null, d => d.cached.steps[0].outside_by_field.logits = 0,
    d => d.uncached.steps[511].input_id++, d => d.cached.steps[511].ordered.top1_f32le = '00000040',
    d => d.cached.steps[510].native.top1++, d => d.cached.steps[5].ordered_sha256 = sha('other'),
    d => d.uncached.selection_matches--, d => d.cached.numeric_valid = true,
    d => d.uncached.steps[256].differing_binary32 = -1, d => d.cached.steps[127].outside_by_field.x = true,
    d => d.cached.steps[128].first = d.cached.steps[0].first, d => d.cached.steps[0].worst.ratio++,
    d => d.common_outside_by_position[0] = 4, d => d.uncached.fields.h.outside++,
    d => d.uncached.blocks[2].start--, d => d.cached.steps.pop(),
  ]) {
    const altered = JSON.parse(clean);
    edit(altered);
    assert.throws(() => verify(altered), /原生 F32/, edit.toString());
  }
});

test('native F32 browser keeps cached scores missing, clears stale failures and scopes the supplement to long F32',
  { timeout: 30000 }, async t => {
    const { page } = await open(t, 390, 844, undefined, '', { tickMs: 0 });
    const { cases, full, verify } = synthetic();
    const { index, group } = verify();
    let pending, corrupt = false, present = true, requests = 0;
    await page.route('**/api/v1/feedback**', route => {
      const [key, section] = new URL(route.request().url()).pathname.split('/').slice(4);
      if (!key) return route.fulfill({ json: { ...indexFor(cases, full), native_long: present ? index : undefined } });
      if (!section) return route.fulfill({ json: cases.get(key) });
      assert.equal(key, firstKey);
      assert.equal(section, 'native');
      requests++;
      if (pending) return pending.resolve(route);
      return route.fulfill({ json: corrupt ? { ...group, numeric_valid: true } : group });
    });
    const panel = page.locator('#feedback-native');
    const ready = () => page.locator('#connection.connected').waitFor();
    const model = page.locator('#feedback-case');
    const slider = page.locator('#feedback-reader input[type=range]');
    await page.click('#open-side');
    await page.click('#open-feedback');
    await panel.waitFor();
    await ready();
    assert.match(await panel.innerText(), /位置 511[\s\S]*全程逐值未通过/);
    await slider.press('Home');
    const jump = page.locator('.fb-native-jump');
    await jump.press('Enter');
    assert.ok(await panel.evaluate(n => document.activeElement === n));
    assert.match(await panel.innerText(), /无 logits[\s\S]*未输出/);
    await panel.locator('summary').press('Enter');
    assert.match(await panel.innerText(), /未返回 logits/);
    await page.locator('#feedback-reader input[type=number]').fill('4');
    assert.doesNotMatch(await panel.innerText(), /无 logits|未返回 logits/);
    assert.deepEqual(await panel.locator('tbody tr').first().locator('td').allTextContents(), ['5 一致','5 一致']);
    await page.locator('#feedback-modes [data-mode=short]').click();
    assert.equal(await panel.count(), 0);
    await page.locator('#feedback-modes [data-mode=long]').click();
    assert.equal(await panel.count(), 1);
    assert.equal(requests, 1);
    pending = Promise.withResolvers();
    await page.locator('#read-feedback').click();
    const old = await pending.promise;
    pending = null;
    await model.selectOption(otherKey);
    await ready();
    await old.fulfill({ json: group });
    await (await old.request().response()).finished();
    assert.equal(await panel.count(), 0);
    corrupt = true;
    await model.selectOption(firstKey);
    await page.getByText('补充记录未核验').waitFor();
    assert.equal(await panel.locator('table').count(), 0);
    assert.match(await panel.innerText(), /对照未核验/);
    present = false;
    await page.locator('#read-feedback').click();
    await ready();
    assert.equal(await panel.count(), 0);
    assert.equal(await jump.count(), 0);
  });

const feedback = process.env.SIANT_WEBUI_FEEDBACK;
if (feedback && existsSync(join(feedback, 'd5-native-512/comparison.json'))) {
  test('published native F32 report shows two distinct single-thread calls, prompt boundaries and failure scope',
    { timeout: 30000 }, async t => {
      const { page, base } = await open(t, 1440, 960, undefined, '#/feedback', { feedback });
      const response = await fetch(base + '/api/v1/feedback/canonical-f32/native');
      assert.equal(response.status, 200);
      const text = await response.text();
      assert.ok(Buffer.byteLength(text) < 64 * 1024);
      assert.doesNotMatch(text, /\/home\/|\.json|\.py|archive_sha256|layer_producer_batch|validation/);
      const d = JSON.parse(text);
      assert.equal(d.numeric_valid, false);
      assert.deepEqual([d.uncached, d.cached].map(g => [
        g.outside, g.elements, g.positions_outside, g.logits_outside, g.top1_equal, g.selection_matches,
      ]), [[255,75300864,50,16,512,508], [250,75104256,51,2,508,508]]);
      assert.equal(d.common_outside_by_position.reduce((a, b) => a + b), 174);
      const panel = page.locator('#feedback-native');
      const number = page.locator('#feedback-reader input[type=number]');
      const view = width => page.setViewportSize({ width, height: width === 1440 ? 960 : 844 });
      assert.match(await panel.innerText(), /位置 511[\s\S]*全程逐值未通过[\s\S]*508 \/ 508/);
      await page.locator('#feedback-reader').evaluate(n => n.scrollIntoView({ block: 'start' }));
      await capture(page, 'native-512-desktop');
      for (const i of [0,1,2,3,4,37,50,127,128,255,256,383,384,510,511]) {
        await number.fill(String(i));
        const rows = panel.locator('tbody tr');
        assert.equal(await rows.nth(0).locator('td').last().innerText(),
          i < 4 ? '无 logits' : d.cached.by_position.top1[i] + ' 一致');
        assert.equal(await rows.nth(2).locator('td').last().innerText(),
          i < 4 ? '未输出' : String(d.cached.by_position.logits_outside[i]));
        assert.equal(await rows.nth(1).locator('td').first().innerText(),
          d.uncached.by_position.outside[i] + ' / 147,072');
      }
      await panel.locator('.fb-links button').first().click();
      assert.equal(await number.inputValue(), '37');
      assert.ok(await panel.locator('details[open]').isVisible());
      assert.match(await panel.innerText(), /x\[164\][\s\S]*h\[199\][\s\S]*241[\s\S]*174/);
      await capture(page, 'native-512-witness');
      await panel.locator('summary').press('Enter');
      for (const width of [390,320]) {
        await view(width);
        await number.fill(width === 390 ? '0' : '37');
        await page.locator('.fb-native-jump').press('Enter');
        assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth));
        await capture(page, 'native-512-' + width);
      }
      await page.locator('#feedback-case').selectOption('canonical-w4a8');
      await page.locator('#connection.connected').waitFor();
      assert.equal(await panel.count(), 0);
    });
}
