// Explicit release acceptance. Do not register this as an ordinary fixture
// test: all four release inputs and the reviewed production pin are required.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { parseEvidenceArgs, verifyEvidence } from '../../apps/manager/verify-evidence.mjs';
import { inDirectory, inChild, readBytes } from '../../apps/manager/report-files.mjs';
import { createManager } from '../../apps/manager/server.mjs';

const sha = data => createHash('sha256').update(data).digest('hex');
const fmt = n => n.toLocaleString('en-US');
const widths = [1440, 320];
const viewport = width => ({ width, height: width === 1440 ? 960 : 844 });
const fullRoutes = ['canonical-f32/paired/2', 'canonical-w4a8/paired/2', 'canonical-w8a8/paired/0'];
const linkTo = (page, run, proof) => ['#', page, run.tag, proof.manifest_sha256, proof.review_sha256].join('/');

async function checkApi(base, settings, proof) {
  const read = async path => {
    const res = await fetch(base + '/api/v1/' + path, { redirect: 'error', signal: AbortSignal.timeout(10000) });
    assert.equal(res.status, 200, path);
    return res.json();
  };
  // Recheck the exact bytes used as independent UI expectations. Never
  // let a successful earlier verification stand in for this service instance.
  const manifest = inDirectory(settings.hostArchive, dir => readBytes(dir, 'manifest.json', 128 * 1024));
  const review = inDirectory(settings.feedback, root => inChild(root, 'd9387a0', dir =>
    readBytes(dir, 'review.json', 8 * 1024 * 1024)));
  assert.equal(sha(manifest), proof.manifest_sha256);
  assert.equal(sha(review), proof.review_sha256);
  const { sessions } = JSON.parse(manifest), { runs } = JSON.parse(review);
  const snapshot = await read('snapshot'), index = await read('feedback');
  const host = snapshot.host_archive;
  assert.equal(snapshot.mode, 'mock');
  assert.ok(host.expected_matched);
  assert.equal(host.manifest_sha256, proof.manifest_sha256);
  assert.equal(host.hal_review_sha256, proof.review_sha256);
  assert.deepEqual(index.host_archive, host);
  assert.equal(index.attention_format, proof.attention_format);
  assert.equal(index.hal_review.review_sha256, proof.review_sha256);
  assert.equal(index.sha256.full, proof.full_sha256);
  assert.deepEqual(snapshot.host_sessions.map(row => row.tag).sort(), Object.keys(sessions).sort());
  for (const row of snapshot.host_sessions) {
    const expected = sessions[row.tag];
    for (const key of ['mode','precision','schedule','rx','origin_sha256','report_sha256','image_sha256']) {
      assert.equal(row[key], expected[key], row.tag + ' ' + key);
    }
    assert.equal(row.receipt.sha256, expected.review_sha256);
    assert.equal(row.receipt.verified_binary32, expected.verified_binary32);
    assert.equal(row.state, 'closed');
    assert.equal(row.review, 'linked');
    assert.ok(row.simulated && !row.hardware_verified && !row.deployable && !row.timed);
  }
  const groups = [];
  for (const { key, has_long } of index.cases) if (has_long) {
    const data = await read('feedback/' + key + '/segments');
    assert.equal(data.key, key);
    assert.equal(data.review_sha256, proof.review_sha256);
    assert.equal(data.full_sha256, proof.full_sha256);
    assert.ok(data.simulated && !data.hardware_verified && !data.deployable && !data.timed);
    assert.deepEqual(index.hal_review.records[key], { count: data.runs.length, sha256: sha(JSON.stringify(data)) });
    assert.deepEqual(data.runs.map(row => ({ key, image_sha256: data.image_sha256, ...row })),
      runs.filter(row => row.key === key), key + ' HAL');
    const linked = proof.continuous.find(r => r.key === key);
    assert.deepEqual(data.host_archive, linked ? host : undefined);
    if (linked) {
      const session = snapshot.host_sessions.find(row => row.tag === linked.tag);
      const item = await read('feedback/' + key);
      assert.equal(item.long.steps[511].sha256, session.progress.sha256);
      assert.equal(item.long.generated_ids[507], session.progress.top1);
    }
    groups.push(data);
  }
  return { snapshot, groups };
}

async function layout(page, selector) {
  const clipped = await page.locator(selector).evaluateAll(nodes =>
    nodes.filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.id || n.className));
  assert.deepEqual(clipped, [], selector + ' overflow');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
}

async function loaded(page, key) {
  const panel = page.locator('#feedback-view:visible #feedback-hal');
  await panel.locator(':scope > p').filter({ hasText: key }).waitFor();
  await page.locator('#connection.connected').filter({ hasText: '读取成功' }).waitFor();
  assert.equal(await page.inputValue('#feedback-case'), key);
  assert.match(await panel.innerText(), /软件模型，未验实板/);
  assert.match(await page.locator('.fb-point').innerText(), /不再回送/);
  assert.ok(await page.getByRole('button', { name: '下一位置' }).isDisabled());
  return panel;
}

function option(row) {
  const range = row.first === row.last ? String(row.first) : row.first + '–' + row.last;
  return range + ' · ' + (row.kind === 'continuous' ? '整程连跑' : row.first ? '恢复段' : '起始段');
}

// Read the selected record, including what the user sees when a record
// excludes position 511. Only a linked continuous session has a Host link.
async function record(details, row, linked, proof) {
  const shown = await details.evaluate(el => ({
    range: el.querySelector('select').value,
    counts: Array.from(el.querySelectorAll('.fb-hal-summary span'), n => n.innerText),
    hashes: Array.from(el.querySelectorAll('code'), n => n.innerText),
    outside: el.querySelector('.fb-caution').innerText,
    mmio: el.querySelector('.fb-footnote').innerText,
    link: el.querySelector('.hs-link')?.getAttribute('href'),
  }));
  assert.equal(shown.range, option(row));
  assert.deepEqual(shown.counts, ['生成批次 ' + fmt(row.workload_batches),
    'MCU 生成帧 ' + fmt(row.mcu_frames), '恢复帧 ' + fmt(row.restore_frames)]);
  assert.deepEqual(shown.hashes, [row.steps_sha256, row.elf_sha256,
    ...(row.restore_sha256 ? [row.restore_sha256] : []), row.report_sha256,
    ...(linked ? [proof.review_sha256, proof.manifest_sha256] : [])]);
  assert.equal(shown.outside, row.last === 511 ? '' : '这条记录不含位置 511。');
  assert.ok(shown.mmio.includes('MMIO · ' + row.mmio + '（'));
  assert.equal(shown.link, linked ? linkTo('host', linked, proof) : undefined);
}

// The view checks can also be exercised on in-memory test pages. The CLI
// below always starts its own pinned manager and never substitutes responses.
export async function hostView(page, snapshot, groups, proof) {
  const picker = page.locator('#host-view:visible #host-select');
  const ready = () => page.locator('#host-view:visible .hs-badge[data-state="closed"]').waitFor();
  await ready();
  assert.match(await page.innerText('#host-scope'), /八路闭合归档 · 软件模拟 · 未接实板/);
  assert.equal(await picker.locator('option').count(), 8);
  let sessions = 0, round_trips = 0;
  for (const row of snapshot.host_sessions) {
    await picker.selectOption(row.tag);
    await ready();
    const link = proof.continuous.find(run => run.tag === row.tag);
    const source = page.locator('.hs-source');
    assert.match(await source.innerText(), /清单与指定摘要一致/);
    assert.ok((await source.innerText()).includes(row.tag));
    assert.deepEqual(await page.locator('.hs-chart progress').evaluateAll(nodes => nodes.map(n => n.value)), [512,512]);
    assert.deepEqual(await page.locator('.hs-metrics dd').allInnerTexts(),
      ['位置 511', fmt(row.progress.batches), '508 / 508', '512 步']);
    const details = source.locator('details');
    if (!await details.evaluate(d => d.open)) await details.locator('summary').press('Enter');
    assert.deepEqual(await source.locator('code').allInnerTexts(), [proof.manifest_sha256, row.origin_sha256,
      row.image_sha256, row.progress.sha256, row.saved.checkpoints_sha256, row.report_sha256, row.receipt.sha256,
      ...(link ? [proof.review_sha256] : [])]);
    assert.equal(await source.locator('.hs-link').count(), Number(!!link));
    sessions++;
    if (!link) continue;
    assert.equal(row.receipt.sha256, link.receipt_sha256);
    assert.equal(await source.locator('.hs-link').getAttribute('href'), linkTo('feedback', link, proof));
    // Exercise each link at both widths. Enter one route on desktop and
    // the other on a phone-sized viewport.
    const sizes = round_trips ? widths : [...widths].reverse();
    for (const width of sizes) {
      await page.setViewportSize(viewport(width));
      await layout(page, '#host-content, .hs-source, .hs-progress');
    }
    await source.locator('.hs-link').click();
    const panel = await loaded(page, link.key);
    const lane = panel.locator('.fb-hal-lane[aria-label="配对 · RX' + link.rx + '"]');
    const whole = groups.find(g => g.key === link.key).runs.find(r => r.kind === 'continuous');
    assert.equal(whole.report_sha256, link.report_sha256);
    for (const width of sizes) {
      await page.setViewportSize(viewport(width));
      await record(lane.locator('details[open]'), whole, link, proof);
      assert.match(await lane.innerText(), /512 个位置与 508 次选词一致/);
      await layout(page, '#feedback-hal, .fb-hal-lane');
    }
    await lane.locator('.hs-link').click();
    await ready();
    assert.equal(await picker.inputValue(), row.tag);
    assert.equal(await source.locator('.hs-archive code').innerText(), proof.manifest_sha256);
    round_trips++;
    await page.setViewportSize(viewport(widths[0]));
  }
  assert.equal(sessions, 8);
  assert.equal(round_trips, 2);
  return { sessions, round_trips };
}

const contains = (row, n) => row.first <= n && n <= row.last;
const channels = [['pipeline', 0, '流水'], ['pipeline', 2, '流水'], ['paired', 0, '配对'], ['paired', 2, '配对']];

export async function gridView(page, groups, proof) {
  const model = page.locator('#feedback-view:visible #feedback-case');
  await model.waitFor();
  let records = 0, routes = 0, unique = 0, overlap = 0;
  const covered = [];
  for (const { key, runs } of groups) {
    if (await model.inputValue() !== key) await model.selectOption(key);
    const panel = await loaded(page, key);
    const input = page.locator('#feedback-reader input[type=number]');
    assert.equal(await input.inputValue(), '511');
    assert.equal(await panel.locator('.fb-hal-lane').count(), 4);
    const channelsHere = [];
    for (const [schedule, rx, label] of channels) {
      const id = [key, schedule, rx].join('/');
      const rows = runs.filter(r => r.schedule === schedule && r.rx === rx)
        .sort((a,b) => a.first - b.first || a.last - b.last);
      channelsHere.push(rows);
      const parts = rows.filter(r => r.kind === 'segment'), full = fullRoutes.includes(id);
      const whole = rows.find(r => r.kind === 'continuous');
      const link = proof.continuous.find(r => r.key === key && r.schedule === schedule && r.rx === rx);
      const positions = parts.flatMap(r => Array.from({ length: r.last - r.first + 1 }, (_, i) => r.first + i));
      const distinct = new Set(positions).size;
      assert.equal(parts.length, full ? 37 : 5, id);
      assert.equal(distinct, full ? 512 : 9, id);
      if (distinct === 512) covered.push(id);
      unique += distinct;
      overlap += positions.length - distinct;
      routes++;
      const lane = panel.locator('.fb-hal-lane[aria-label="' + label + ' · RX' + rx + '"]');
      assert.equal(await lane.locator('.fb-source').innerText(), whole ? '连跑与独立段' : '独立段');
      assert.deepEqual(await lane.locator(':scope > .fb-hal-summary span').allInnerTexts(),
        [whole ? '从 0 连跑至 511' : '无整程连跑记录', '独立段 ' + parts.length + ' 条', '去重 ' + distinct + ' 个位置',
          ...(link ? ['整程对应 Host · ' + link.tag] : [])], id);
      assert.deepEqual(await lane.locator('.fb-hal-pairs b').allInnerTexts(),
        [...Array(3).fill(full ? '同段及分段' : '同一段'), '同一段'], id);
      const details = lane.locator('details'), select = details.locator('select');
      const filter = details.getByRole('checkbox');
      await details.locator('summary').press('Enter');
      assert.ok(await filter.isChecked());
      assert.equal(await select.inputValue(), '510–511 · 恢复段');
      assert.deepEqual(await select.locator('option').allTextContents(), rows.filter(r => contains(r, 511)).map(option));
      await filter.uncheck();
      assert.deepEqual(await select.locator('option').allTextContents(), rows.map(option));
      for (const row of rows) {
        await select.selectOption({ label: option(row) });
        await record(details, row, row.kind === 'continuous' ? link : undefined, proof);
        records++;
      }
      await filter.check();
    }
    for (const width of widths) {
      await page.setViewportSize(viewport(width));
      await layout(page, '#feedback-hal, .fb-hal-lane, .fb-hal-lane details');
      assert.equal(await input.inputValue(), '511');
      assert.match(await page.locator('.fb-point').innerText(), /不再回送/);
    }
    // At 509 only the full routes have records. Boundaries have overlapping
    // segments, but a continuous run does not turn them into another route.
    for (const n of [509, 0, 127, 128, 255, 256, 383, 384, 510, 511]) {
      await input.fill(String(n));
      const here = channelsHere.map(rows => rows.filter(r => contains(r, n)).map(option));
      const point = panel.locator(':scope > .fb-line > .fb-source');
      assert.equal(await point.innerText(), '位置 ' + n + ' · ' + here.filter(list => list.length).length + '/4 路有记录');
      assert.deepEqual(await panel.locator('.fb-hal-lane select').evaluateAll(nodes =>
        nodes.map(node => Array.from(node.options, item => item.text))), here, key + '@' + n);
      const badges = channelsHere.map(rows => {
        const segment = rows.some(r => r.kind === 'segment' && contains(r, n));
        const continuous = rows.some(r => r.kind === 'continuous');
        if (continuous) return segment ? '连跑与独立段' : '连跑';
        return segment ? '独立段' : '当前位置无记录';
      });
      assert.deepEqual(await panel.locator('.fb-hal-lane .fb-source').allInnerTexts(), badges, key + '@' + n);
    }
    await page.setViewportSize(viewport(widths[0]));
  }
  assert.deepEqual(covered.sort(), fullRoutes);
  assert.deepEqual([groups.length, records, routes, unique, overlap], [6, proof.records, 24, 1725, 27]);
  return { models: groups.length, records, routes, full_segment_routes: covered.length,
    unique_segment_positions: unique, overlap_positions: overlap };
}

async function verifyDelivery(settings) {
  const proof = verifyEvidence(settings);
  const { chromium } = createRequire(new URL('../../apps/manager/package.json', import.meta.url))('playwright');
  const { feedback, hostArchive, hostArchiveSha256 } = settings;
  const manager = createManager({ feedback, hostArchive, hostArchiveSha256, tickMs: 0 }); // in-memory journal
  let browser;
  try {
    const base = await manager.start(0);
    assert.equal(new URL(base).hostname, '127.0.0.1');
    const { snapshot, groups } = await checkApi(base, settings, proof);
    browser = await chromium.launch({ timeout: 15000 });
    const context = await browser.newContext({ viewport: viewport(widths[0]), locale: 'zh-CN', serviceWorkers: 'block' });
    const errors = [];
    await context.route('**/*', route => {
      const request = route.request();
      if (new URL(request.url()).origin === base && request.method() === 'GET') return route.continue();
      errors.push('非本机只读请求');
      return route.abort();
    });
    await context.routeWebSocket(url => url.origin !== base.replace('http:', 'ws:'), socket => {
      errors.push('非本机事件连接');
      return socket.close();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
    await page.goto(base + '/#/host');
    const host = await hostView(page, snapshot, groups, proof);
    await page.click('#open-feedback');
    const grid = await gridView(page, groups, proof);
    assert.deepEqual(errors, []);
    assert.equal(manager.queue.db.db.prepare('SELECT total_changes() AS n').get().n, 0);
    assert.equal(manager.cluster.jobs.length, 0);
    assert.equal(manager.router.adapter.history.length, 0);
    return { ...proof, browser: { engine: 'chromium', widths, ...host, ...grid } };
  } finally {
    try { await browser?.close(); }
    finally { await manager.stop(); }
    assert.ok(!manager.server.listening && !manager.queue.db.db.isOpen);
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  try {
    console.log(JSON.stringify(await verifyDelivery(parseEvidenceArgs())));
  } catch (error) {
    console.error('交付界面核对失败，' + error.message.replace(/\s+/g, ' ').slice(0, 480));
    process.exitCode = 1;
  }
}
