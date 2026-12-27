import assert from 'node:assert/strict';
import test from 'node:test';
import { open, capture } from './browser-harness.mjs';

const feedback = process.env.SIANT_WEBUI_FEEDBACK;

test('feedback view explains missing input and switches back to the mock inventory', { timeout: 30000 }, async t => {
  const { page } = await open(t);
  await page.click('#open-feedback');
  await page.getByText('尚未载入生成归档').waitFor();
  assert.ok(await page.locator('#open-boot').isHidden());
  assert.equal(await page.locator('#source').innerText(), '归档 · 只读');
  assert.ok(await page.locator('#cluster-view').isHidden());
  assert.ok(await page.locator('#simulation-view').isHidden());
  await page.click('#open-simulation');
  await page.getByText('尚未载入仿真结果').waitFor();
  await page.click('#overview');
  await page.locator('#dashboard').waitFor();
  assert.equal(await page.locator('#source').innerText(), '模拟数据');
});

if (feedback) test('feedback browser compares real 512-step and M7 data without crossing scopes', { timeout: 48000 }, async t => {
  const { page } = await open(t, 1440, 960, undefined, '#/feedback', { feedback });
  const position = page.locator('.fb-position');
  const stats = page.locator('#feedback-stats');
  const model = page.locator('#feedback-case');
  const number = page.locator('#feedback-reader input[type=number]');
  const range = page.locator('#feedback-reader input[type=range]');
  const choose = mode => page.click('#feedback-modes [data-mode=' + mode + ']');
  const at = async key => {
    await model.selectOption(key);
    await page.locator('#connection.connected').waitFor();
    await position.waitFor();
  };
  async function width(w) {
    await page.setViewportSize({ width: w, height: w < 600 ? 844 : 960 });
    await page.evaluate(() => window.scrollTo(0, 0));
  }
  async function shot(name) {
    const clipped = await page.locator('#feedback-view').evaluate(root => [...root.querySelectorAll(
      '.panel, .fb-columns > div, .fb-card table, .fb-jumps, .fb-controls, .fb-flow, #feedback-modes'
    )].filter(e => e.clientWidth && e.scrollWidth - e.clientWidth > 2).map(e => e.className || e.id));
    assert.deepEqual(clipped, [], name);
    assert.doesNotMatch(await page.locator('#feedback-view').innerText(), /NaN|undefined|\[object Object\]/);
    await capture(page, 'feedback-' + name);
  }

  assert.equal(await model.locator('option').count(), 12);
  assert.equal(await position.innerText(), '位置 511 · 第 508 个输出');
  assert.match(await page.locator('.fb-flow').innerText(), /314[\s\S]*260/);
  assert.match(await page.locator('.fb-point').innerText(), /不再回送/);
  assert.match(await stats.innerText(), /13,126,656[\s\S]*9,552,384/);
  assert.ok(await page.getByRole('button', { name: '下一位置' }).isDisabled());
  await shot('long');
  await page.click('.fb-point summary');
  assert.match(await page.locator('.fb-point').innerText(), /f5075b0056be/);
  await range.press('Home');
  assert.equal(await number.inputValue(), '0');
  assert.match(await page.locator('.fb-point').innerText(), /首选仅供核对/);
  await range.press('End');
  await page.getByRole('button', { name: '上一位置' }).click();
  assert.equal(await number.inputValue(), '510');
  await number.fill('999');
  await number.press('Enter');
  assert.equal(await number.inputValue(), '511');
  await number.fill('127');
  assert.match(await stats.innerText(), /24,963/);
  await range.press('ArrowRight');
  assert.match(await stats.innerText(), /25,413/);
  await number.focus();
  await page.getByRole('button', { name: '查看 M7 注意力' }).click();
  assert.equal(await position.innerText(), '位置 128 · 129 个键');
  assert.deepEqual(await page.locator('.fb-tiles b').allInnerTexts(), ['128 行', '1 行']);
  assert.equal(await number.count(), 0);
  assert.equal(await page.locator('#feedback-layer option').count(), 30);
  await page.selectOption('#feedback-layer', '29');
  assert.match(await page.locator('.fb-point code').innerText(), /^[0-9a-f]{64}$/);
  assert.match(await stats.innerText(), /8,100[\s\S]*3,510/);
  await shot('attention');
  await width(390);
  await shot('attention-mobile');
  await page.click('.fb-compare');
  assert.ok(await stats.evaluate(e => document.activeElement === e));
  await shot('comparison-mobile');
  await page.getByRole('button', { name: '对照宿主 C' }).click();
  assert.equal(await number.inputValue(), '128');
  await range.press('End');
  await width(390);
  await shot('long-mobile');
  await width(820);
  await shot('long-tablet');
  await width(320);
  await page.click('.fb-point summary');
  for (const detail of await page.locator('#feedback-origin summary').all()) await detail.click();
  await shot('hashes-narrow');
  await choose('short');
  assert.equal(await position.innerText(), '位置 4 · 第 1 个输出');
  await page.click('.fb-jumps button:last-child');
  assert.equal(await position.innerText(), '位置 6 · 第 3 个输出');
  await page.getByRole('button', { name: '对照宿主 C' }).click();
  assert.equal(await number.inputValue(), '6');
  assert.match(await page.locator('.fb-point').innerText(), /位置 7 的输入/);
  await choose('short');
  const route = page.locator('#feedback-origin details').nth(1);
  await route.locator('summary').click();
  assert.equal(await route.locator('select').first().locator('option').count(), 5);
  await route.locator('select').first().selectOption('hal-rx2');
  assert.match(await route.innerText(), /81,054/);
  await page.locator('#feedback-origin details').first().locator('summary').click();
  await width(320);
  await shot('short-narrow');
  await width(1440);
  await shot('short');
  for (const key of await model.locator('option').evaluateAll(options => options.map(o => o.value))) {
    await at(key);
    if (key.startsWith('tiny')) {
      assert.equal(await page.locator('#feedback-modes button:disabled').count(), 2);
      assert.equal(await page.locator('.fb-point code').count(), 2);
      if (key.startsWith('tiny-zero')) assert.match(await page.locator('.fb-point').innerText(), /EOS 结束标记/);
    } else assert.ok(await page.locator('#feedback-modes [data-mode=attention]').isEnabled());
  }
  // An outdated or incomplete response cannot retain the preceding
  // model's visual confirmation, even if its key happens to be correct.
  const path = '**/api/v1/feedback/canonical-f32';
  for (const alter of [item => { delete item.hardware_verified; }, item => { item.archive = 'older'; },
    item => { item.attention.samples.pop(); }]) {
    await page.route(path, async route => {
      const response = await route.fetch();
      const item = await response.json();
      alter(item);
      await route.fulfill({ response, json: item });
    }, { times: 1 });
    await model.selectOption('canonical-f32');
    await page.getByText('读取失败').waitFor();
    assert.equal(await page.locator('.fb-agree').count(), 0);
    await at('tiny-dense-f32');
  }
  await at('tiny-zero-f32');
  await width(390);
  await shot('tiny-mobile');
  await page.click('#open-side');
  await page.click('#overview');
  await page.locator('#dashboard').waitFor();
  assert.equal(await page.locator('#source').innerText(), '模拟数据');
});
