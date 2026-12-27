import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { verifyDoubleDiagnostic } from '../../apps/manager/double-diagnostic.mjs';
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
    torch: '2.8.0+cpu', numpy: '1.26.4', transformers: '4.52.4', image_sha256: item.image_sha256, weights_sha256: sha('test'),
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


// Synthetic diagnostic built from the F32 fixture. All report digests are
// injected here, never through the CLI, environment or HTTP service.
function companion() {
  const source = synthetic();
  const meta = source.doc;
  const { index, group } = source.verify();
  const report = {
    schema: 'siant-double-diagnostic-v1', original_sha256: group.report_sha256,
    diagnostic_only: true, measured_hardware: false, original_numeric_valid: false, cpu_threads: 1,
    atol: meta.atol, rtol: meta.rtol, input_history: 'fixed_original_greedy',
    reference: 'unconverted_bf16_to_torch_double', crosscheck: 'converted_f32_to_numpy_double',
    agreement: 'same_outside_masks_distance_signs_and_bound_conclusions', firmware_sha256: meta.firmware_sha256,
    images: { weights: meta.weights_sha256, converted: meta.image_sha256,
      config: '1d556eab73b69c7f11f64c557a2f9c6f440bd4c6b89bb2584a6b498c92603843' },
    libraries: { numpy: meta.numpy, torch: meta.torch, transformers: meta.transformers },
    controls: { elements: 75300864, max_absolute: 0, worst_position: 0,
      numpy_sha256: sha('synthetic numpy'), torch_sha256: sha('synthetic torch') }, ranks: {},
  };
  const point = (position, index) => ({ field: 'h', index, layer: 0, position, offset: 2112 + index });
  for (const name of ['ordered','cached','uncached']) {
    const rows = Array.from({ length: 508 }, (_, i) => {
      const error = i === 6 ? 0.125 : 0.0625;
      return { position: i + 4, winner: i + 5, runner_up: 0, third: 2000, scores: [1,0,-0.5],
        top1_match: true, top2_match: true, max_index: 1200, max_error: error, max_values: [0,-error],
        lead: 1, second_lead: 0.5, slack: 1 - 2 * error, pair_slack: 0.5 - 2 * error };
    });
    report.ranks[name] = rows;
    const disagreements = Array.from({ length: meta[name]?.outside ?? 0 }, (_, i) =>
      ({ ...point(0, i), native: 1, ordered: 0, torch: 0, numpy: 0 }));
    const exceptions = disagreements.map((_, i) => ({ ...point(0, i), value: 1, torch: 0, numpy: 0 }));
    exceptions.push({ ...point(10, 7), value: 0, torch: 0.01, numpy: 0.01 });
    const outside = exceptions.length;
    report[name] = { selections: 508, equal_top1: 508, equal_top2: 508, certified_pairs: 508, certified_winners: 508,
      exceptions, outside, tightest: rows[6], weakest_pair: rows[6], max_logit_position: rows[6],
      max_logits: 0.125, compared: name === 'cached' ? 75104256 : 75300864,
      positions_outside: outside > 1 ? 2 : 1,
      outside_by_field: { h: outside, heads: 0, k: 0, logits: 0, q: 0, q_rope: 0, v: 0, x: 0 } };
    if (name !== 'ordered') Object.assign(report[name], {
      disagreements, original_exceptions: { outside: disagreements.length, ordered_closer: disagreements.length,
        native_closer: 0, equal_distance: 0 },
    });
  }
  function verify(doc = report, pin) {
    const bytes = Buffer.from(JSON.stringify(doc));
    return verifyDoubleDiagnostic(bytes, meta, group.report_sha256, pin === undefined ? sha(bytes) : pin);
  }
  return { ...source, index, group, report, verify };
}

test('double companion binds its two references and all selection margins to the failed native report', () => {
  const { report, verify } = companion();
  const view = verify();
  assert.equal(view.original_numeric_valid, false);
  assert.equal(view.ordered.min_position, 10);
  assert.equal(view.uncached.slack[6], 0.75);
  assert.equal(view.cached.by_position[0], 3);
  assert.throws(() => verify(report, null), /SHA-256/);
  assert.throws(() => verify(report, sha('stale')), /SHA-256/);
  const valid = JSON.stringify(report);
  for (const edit of [
    d => d.original_sha256 = sha('other native'), d => d.images.weights = sha('other'),
    d => d.firmware_sha256 = sha('other'), d => d.original_numeric_valid = true,
    d => d.measured_hardware = true, d => d.cpu_threads = 2, d => d.diagnostic_only = false,
    d => d.controls.max_absolute = 0.0001, d => d.uncached.compared--,
    d => d.cached.outside--, d => d.cached.disagreements[0].position++,
    d => d.uncached.disagreements[1] = d.uncached.disagreements[0],
    d => d.ordered.exceptions[0].offset++, d => d.uncached.exceptions[1] = d.uncached.exceptions[0],
    d => d.cached.exceptions[0] = { ...d.cached.exceptions[0], field: 'logits', offset: 97920, layer: null },
    d => d.ordered.exceptions[0].numpy += 0.1, d => d.ordered.exceptions[0].value = 0.01,
    d => d.ranks.ordered.shift(), d => d.ranks.cached[0].position--, d => d.ranks.uncached[507].winner++,
    d => d.ranks.ordered[123].runner_up++, d => d.ranks.cached[126].scores[1] = 0.0001,
    d => d.ranks.cached[256].max_values[1] = 0, d => d.ranks.uncached[380].max_index = 0,
    d => d.ranks.ordered[506].pair_slack++, d => d.ranks.ordered[507].slack++,
    d => d.ordered.certified_winners--, d => d.ordered.tightest = d.ordered.weakest_pair = d.ranks.ordered[0],
  ]) {
    const changed = JSON.parse(valid);
    edit(changed);
    assert.throws(() => verify(changed), /双精度诊断/, edit.toString());
  }
});

test('double details stay optional, follow the prompt boundary and never replace the F32 failure',
  { timeout: 32000 }, async t => {
    const { page } = await open(t, 320, 844, undefined, '', { tickMs: 0 });
    const { cases, full, index, group, verify } = companion();
    const report = verify();
    let include = true, corrupt = false;
    await page.route('**/api/v1/feedback**', route => {
      const [key, section] = new URL(route.request().url()).pathname.split('/').slice(4);
      const data = include ? { ...group, double: report, double_sha256: report.report_sha256 } : group;
      const scope = { ...index, double_sha256: data.double_sha256, sha256: sha(JSON.stringify(data)) };
      if (!key) return route.fulfill({ json: { ...indexFor(cases, full), native_long: scope } });
      if (!section) return route.fulfill({ json: cases.get(key) });
      return route.fulfill({ json: corrupt ? group : data });
    });
    await page.click('#open-side');
    await page.click('#open-feedback');
    const panel = page.locator('#feedback-double');
    const number = page.locator('#feedback-reader input[type=number]');
    await panel.locator('summary').press('Enter');
    await number.fill('3');
    assert.match(await panel.innerText(), /位置 3[\s\S]*本步尚未选词/);
    assert.deepEqual(await panel.locator('tbody tr').nth(2).locator('td').allTextContents(), ['—','—','—']);
    await number.fill('4');
    assert.deepEqual(await panel.locator('tbody tr').nth(2).locator('td').allTextContents(),
      ['0.875000','0.875000','0.875000']);
    await panel.getByRole('button', { name: /最小首选余量/ }).press('Enter');
    assert.equal(await number.inputValue(), '10');
    assert.match(await panel.innerText(), /0\.750000/);
    assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth && n.contains(document.activeElement)));
    assert.match(await page.locator('#feedback-native').innerText(), /全程逐值未通过/);
    corrupt = true;
    await page.click('#read-feedback');
    await page.getByText('补充记录未核验').waitFor();
    assert.equal(await panel.count(), 0);
    include = corrupt = false;
    await page.click('#read-feedback');
    await page.locator('#connection.connected').waitFor();
    assert.equal(await panel.count(), 0);
    assert.match(await page.locator('#feedback-native').innerText(), /全程逐值未通过/);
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
      await panel.getByText('本步误差、比较范围与来源').press('Enter');
      for (const width of [390,320]) {
        await view(width);
        await number.fill(width === 390 ? '0' : '37');
        await page.locator('.fb-native-jump').press('Enter');
        assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth));
        await capture(page, 'native-512-' + width);
      }
      const diagnostic = page.locator('#feedback-double');
      if (existsSync(join(feedback, 'd5-double-512/double.json'))) {
        assert.deepEqual(['ordered','uncached','cached'].map(k => d.double[k].outside), [242,8,1]);
        assert.equal(d.double.original_sha256, d.report_sha256);
        await diagnostic.locator('summary').press('Enter');
        await number.fill('3');
        assert.match(await diagnostic.innerText(), /本步尚未选词/);
        await number.fill('37');
        assert.deepEqual(await diagnostic.locator('tbody tr').nth(1).locator('td').allTextContents(), ['55','4','0']);
        await diagnostic.getByRole('button', { name: /最小首选余量/ }).press('Enter');
        assert.equal(await number.inputValue(), '10');
        assert.deepEqual(await diagnostic.locator('tbody tr').nth(2).locator('td').allTextContents(),
          ['0.051658','0.051679','0.051691']);
        await diagnostic.locator('summary').press('Enter');
        await number.fill('511');
        await diagnostic.locator('summary').press('Enter');
        for (const width of [1440,390,320]) {
          await view(width);
          await panel.evaluate(n => n.scrollIntoView({ block: 'start' }));
          assert.ok(await panel.evaluate(n => n.scrollWidth <= n.clientWidth));
          await capture(page, 'native-double-' + width);
        }
      } else {
        assert.equal(await diagnostic.count(), 0);
      }
      await page.locator('#feedback-case').selectOption('canonical-w4a8');
      await page.locator('#connection.connected').waitFor();
      assert.equal(await panel.count(), 0);
    });
}
