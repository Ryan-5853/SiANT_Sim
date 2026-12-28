import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, readFileSync, renameSync, rmSync, symlinkSync, utimesSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { once } from 'node:events';
import { setTimeout as delay } from 'node:timers/promises';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { SteadyHost, staleMs } from '../../apps/manager/steady-host.mjs';
import { applyEvent } from '../../apps/webui/state.mjs';
import { archive, session } from './steady-fixture.mjs';
import { capture, open } from './browser-harness.mjs';

const selected = (state, tag) => state.host_sessions.find(r => r.tag === tag);
const edit = (file, fn) => {
  const value = JSON.parse(readFileSync(file, 'utf8'));
  fn(value);
  writeFileSync(file, JSON.stringify(value) + '\n');
};

function follow(root) {
  let time = Date.now();
  const cluster = new Cluster({ clock: () => time });
  const host = new SteadyHost(root, cluster);
  const observe = tag => {
    host.poll();
    return selected(cluster, tag);
  };
  return { host, cluster, observe, tick: ms => { time = ms; } };
}

test('steady stream keeps half lines, stale observations and source loss separate from MockHost', t => {
  const root = archive(t);
  const { log } = session(root, 'steady8x', { positions: 4 });
  const { observe, cluster, tick } = follow(root);
  const original = cluster.snapshot();
  assert.equal(original.targets.length, 5);
  const tag = 'steady8x';
  const first = selected(original, tag);
  assert.equal(first.source, 'steady_host');
  assert.equal(first.physical_protocol, null);
  assert.equal(first.progress.generated, 0);
  assert.equal(first.state, 'observed');
  assert.equal(first.saved, null);
  assert.equal(first.peer, 'unavailable');
  assert.equal(selected(original, 'steady4x').state, 'absent');
  const next = JSON.stringify({ event: 'position', position: 4, top1: 2401, batches: 9, sha256: 'e'.repeat(64) });
  appendFileSync(log+'.log', next);
  let row = observe(tag);
  assert.equal(row.log, 'partial');
  assert.equal(row.progress.positions, 4);
  assert.equal(row.progress.modified_ms, first.progress.modified_ms);
  tick(first.progress.modified_ms + staleMs);
  assert.equal(observe(tag).state, 'stale');
  appendFileSync(log+'.log', '\n');
  tick(Date.now()+10);
  row = observe(tag);
  assert.equal(row.state, 'observed');
  assert.equal(row.progress.generated, 1);
  assert.equal(row.progress.batches, 41);
  assert.equal(row.saved, null);
  renameSync(join(root,'logs'), join(root,'paused'));
  row = observe(tag);
  assert.equal(row.state, 'unavailable');
  assert.equal(row.progress, null);
  renameSync(join(root,'paused'), join(root,'logs'));
  assert.equal(observe(tag).progress.positions, 5);
  const cursor = cluster.cursor;
  for (let i = 0; i < 150; i++) observe(tag);
  assert.equal(cluster.cursor, cursor);
  const events = cluster.replay(original.service_id, original.cursor);
  for (const entry of events) {
    assert.equal(entry.event_type, 'host.observed');
    assert.equal(entry.target_id, null);
    assert.equal(applyEvent(original, entry), 'updated');
    assert.equal(applyEvent(original, entry), 'duplicate');
  }
  const after = cluster.snapshot();
  assert.deepEqual(original.host_sessions, after.host_sessions);
  for (const key of ['targets','routers','jobs']) assert.deepEqual(original[key], after[key]);
  for (const change of [{ tag: 'sim-a' },{ hardware_verified: true },{ deployable: true },
    { external_access: true },{ timed: true },{ simulated: false },{ precision: 'f32' },
    { source: 'device' },{ physical_protocol: 'uart' }]) {
    assert.equal(applyEvent(original, { ...events[0], cursor: String(cursor + 1n),
      payload: { ...events[0].payload, ...change } }), 'gap');
  }
  assert.equal(original.cursor, String(cursor));
});

test('a new position published during polling is aged at receipt, without a spurious clock fault', t => {
  const root = archive(t);
  const { log } = session(root, 'steady8x', { positions: 4 });
  const { cluster, observe } = follow(root);
  const start = Date.now(), end = start + 800;
  const event = { event: 'position', position: 4, top1: 38, batches: 8, sha256: '9'.repeat(64) };
  let first = true;
  cluster.clock = () => {
    if (!first) return end;
    first = false;
    appendFileSync(log+'.log', JSON.stringify(event)+'\n');
    utimesSync(log+'.log', new Date(start), new Date(start+300));
    return start;
  };
  const received = observe('steady8x');
  assert.equal(received.progress.positions, 5);
  assert.equal(received.state, 'observed');
  assert.equal(observe('steady8x').revision, received.revision);
  cluster.clock = () => start;
  assert.equal(observe('steady8x').state, 'clock');
});

test('only a consistent run, complete report and successful exit represent closure', t => {
  const root = archive(t);
  const peer = session(root, 'steady4c', { positions: 512, close: true });
  const tag = 'steady4x';
  const live = session(root, tag, { positions: 512, close: true, peer });
  const { observe, cluster } = follow(root);
  const row = observe(tag);
  assert.equal(row.closure, 'closed');
  assert.equal(row.peer, 'aligned');
  assert.equal(row.review, 'linked');
  assert.equal(row.receipt.verified_binary32, 75300864);
  assert.equal(row.progress.generated, 508);
  assert.equal(row.saved.nodes[3].frames, 512);
  assert.equal(row.saved.nodes[0].store_bytes, 512*367104);
  assert.equal(JSON.stringify(cluster.snapshot()).includes('never-export-this'), false);
  for (const suffix of ['.end', '.exit']) {
    renameSync(live.log+suffix, live.log+'.hold');
    const pending = observe(tag);
    assert.equal(pending.closure, suffix === '.exit' ? 'pending' : 'invalid');
    assert.equal(pending.receipt, null);
    assert.equal(pending.saved.positions, 512);
    renameSync(live.log+'.hold', live.log+suffix);
    assert.equal(observe(tag).closure, 'closed');
  }
  const lastPath = join(live.path,'through-511','report.json');
  const lastPart = readFileSync(lastPath);
  edit(lastPath, r => { r.next_metadata_sha256 = 'b'.repeat(64); });
  assert.equal(observe(tag).snapshot, 'invalid');
  writeFileSync(lastPath, lastPart);
  assert.equal(observe(tag).snapshot, 'recorded');
  writeFileSync(live.log+'.exit','2\n');
  assert.equal(observe(tag).state, 'interrupted');
  assert.equal(observe(tag).closure, 'aborted');
  writeFileSync(live.log+'.exit','0\n');
  assert.equal(observe(tag).receipt.positions, 512);
  edit(live.review, r => { r.hardware_verified = true; });
  const badReview = observe(tag);
  assert.equal(badReview.closure, 'closed');
  assert.equal(badReview.review, 'invalid');
  assert.equal(badReview.receipt, null);
  edit(join(live.path,'report.json'), r => { r.snapshots[0].report_sha256 = 'a'.repeat(64); });
  assert.equal(observe(tag).closure, 'invalid');
  assert.equal(observe(tag).saved.positions, 512);
  edit(join(live.path,'through-015','report.json'), r => { r.traffic.decode.by_endpoint[2].frames++; });
  const badSegment = observe(tag);
  assert.equal(badSegment.progress.positions, 512);
  assert.equal(badSegment.snapshot, 'invalid');
  assert.equal(badSegment.saved, null);
  assert.equal(badSegment.receipt, null);
  assert.equal(observe('steady4c').closure, 'closed');
});

test('HAL pairing requires matching precision, RX, contents and the exact independent C receipt', t => {
  const root = archive(t);
  const peer = session(root, 'steady8p', { positions: 512, close: true });
  const tag = 'steady8x';
  const run = session(root, tag, { positions: 19, peer });
  const { observe } = follow(root);
  const row = observe(tag);
  assert.equal(row.rx, 0);
  assert.equal(row.progress.positions, 19);
  assert.equal(row.receipt.positions, 16);
  assert.equal(row.receipt.session_complete, false);
  assert.equal(row.peer, 'aligned');
  const raw = readFileSync(run.log+'.log','utf8');
  writeFileSync(run.log+'.log', raw.replace('"top1":719','"top1":819'));
  assert.equal(observe(tag).peer, 'different');
  assert.equal(observe(tag).receipt, null);
  writeFileSync(run.log+'.log', raw);
  const review = readFileSync(run.review);
  for (const patch of [
    { mmio: 'hooks' }, { peer_origin_sha256: '9'.repeat(64) }, { backend: 'rx2' }, { timed: true },
    { session_complete: true }, { verified_binary32: 123 }, { full_index_sha256: '8'.repeat(64) },
  ]) {
    edit(run.review, value => Object.assign(value, patch));
    assert.equal(observe(tag).review, 'invalid', JSON.stringify(patch));
    assert.equal(observe(tag).receipt, null);
    writeFileSync(run.review, review);
  }
  assert.equal(observe(tag).review, 'linked');
  rmSync(peer.review);
  assert.equal(observe(tag).review, 'no_peer');
  assert.equal(observe(tag).peer, 'aligned');
  assert.equal(observe(tag).receipt, null);
  const part = join(run.path,'through-015','report.json');
  const clean = readFileSync(part);
  for (const mutate of [
    r => { r.cumulative.observations.hal19.nodes[3].uart_rx_stream = 2; },
    r => { r.cumulative.observations.arm_frames++; },
    r => { r.cumulative.mmio[1].accesses++; },
    r => { r.traffic.startup.by_endpoint[0].frames--; },
    r => { r.steps[2].top1_f32le = '0000807f'; }, // infinity
    r => { r.next_metadata_sha256 = null; },
  ]) {
    edit(part, mutate);
    assert.equal(observe(tag).snapshot, 'invalid');
    writeFileSync(part, clean);
  }
  edit(join(run.path,'origin.json'), r => { r.config.rx = 2; });
  assert.equal(observe(tag).progress, null);
});

test('steady source rejects rewritten or indirect inputs without exposing paths or retaining old counters', t => {
  const root = archive(t);
  const tag = 'steady4x', { path,log } = session(root, tag);
  const { observe } = follow(root);
  const original = readFileSync(log+'.log','utf8');
  assert.equal(observe(tag).saved.nodes.length, 4);
  const first = original.split('\n')[0];
  for (const invalid of [
    first+'\n'+original, original.replace('position":0','position":1'),
    original.replace('position":0','position":0,"position":0'),
    original.replace('samples":{"test":128','samples":{"test":1'),
    original.replace('top1":701','top1":49152'), original.replace('batches":8','batches":-1'),
    'x'.repeat(193*1024), Buffer.from([0xff]), '{bad}\n',
  ]) {
    writeFileSync(log+'.log', invalid);
    const row = observe(tag);
    assert.equal(row.log, 'invalid');
    assert.equal(row.progress, null);
    assert.equal(row.saved, null);
  }
  writeFileSync(log+'.log', original);
  assert.equal(observe(tag).saved.positions, 16);
  const dir = join(path,'through-015');
  renameSync(dir, dir+'-hold');
  assert.equal(observe(tag).snapshot, 'missing');
  symlinkSync(dir+'-hold', dir);
  assert.equal(observe(tag).snapshot, 'invalid');
  assert.equal(observe(tag).saved, null);
  assert.throws(() => new SteadyHost(dir, new Cluster()));
  rmSync(log+'.log');
  symlinkSync(join(path,'origin.json'),log+'.log');
  const failed = observe(tag);
  assert.equal(failed.progress, null);
  assert.equal(JSON.stringify(failed).includes(root), false);
});

test('session monitoring is opt-in, has no path API and stops when the loopback manager closes', { timeout: 5000 }, async t => {
  const root = archive(t);
  assert.equal(new Cluster().snapshot().host_sessions, undefined);
  const service = createManager({ tickMs: 0, hostSession: root, hostPollMs: 30 });
  const base = await service.start(0);
  try {
    const get = path => fetch(new URL('/api/v1/'+path,base));
    assert.equal((await get('snapshot?path=cases')).status, 400);
    assert.equal((await get('host-session')).status, 404);
    const snapshot = await (await get('snapshot')).json();
    assert.equal(snapshot.host_sessions.every(row => row.state === 'absent'), true);
    assert.equal(JSON.stringify(snapshot).includes(root), false);
    const event = new Promise(resolve => service.cluster.once('event', resolve));
    session(root, 'steadyfl', { positions: 5 });
    const update = await event;
    assert.equal(update.event_type, 'host.observed');
    assert.equal(update.payload.tag, 'steadyfl');
  } finally { await service.stop(); }
  const cursor = service.cluster.cursor;
  session(root, 'steadyfp');
  await delay(140);
  assert.equal(service.cluster.cursor, cursor);
  assert.equal(selected(service.cluster, 'steadyfp').state, 'absent');
});

const contains = (page, selector, hasText) => page.locator(selector).filter({ hasText }).waitFor();

test('Host view replays changes across a lost connection, removes stale layers and stays keyboard accessible',
  { timeout: 30000 }, async t => {
    const root = archive(t);
    const rx = session(root, 'steady4x', { positions: 4 });
    session(root, 'steady4l');
    const { page,service } = await open(t,1440,960,undefined,'#/host',
      { tickMs: 0, hostSession: root, hostPollMs: 70 });
    let current;
    service.server.once('upgrade', (_, socket) => { current = socket; });
    let snapshots = 0;
    page.on('request', r => { if (r.url().endsWith('/api/v1/snapshot')) snapshots++; });
    await page.reload();
    await page.locator('#connection.connected').waitFor();
    await contains(page,'.hs-chart .position','4 / 512');
    assert.equal(await page.locator('#host-select option').count(), 2);
    assert.equal(await page.locator('#cluster-view').isVisible(), false);
    assert.equal(await page.locator('#host-content button').count(), 0);
    const menu = page.locator('#host-select');
    await menu.focus();
    await page.keyboard.press('ArrowDown');
    await contains(page,'.hs-progress h2','宿主 C');
    await contains(page,'.hs-nodes','位置 0–15');
    await page.keyboard.press('ArrowUp');
    await contains(page,'.hs-progress h2','M7');
    await contains(page,'.hs-nodes','暂无快照');
    const summary = page.locator('.hs-source summary');
    await summary.focus();
    await page.keyboard.press('Enter');
    await contains(page,'.hs-source code',rx.origin_sha256);
    await page.context().setOffline(true);
    current.destroy();
    await page.locator('#host-offline').waitFor();
    await contains(page,'.hs-badge','离线保留');
    const observed = once(service.cluster, 'event');
    session(root, 'steady4x', { positions: 19 });
    const [message] = await observed;
    assert.equal(message.payload.progress.positions, 19);
    assert.equal(await page.locator('#host-offline').isVisible(), true);
    await page.context().setOffline(false);
    await page.locator('#connection.connected').waitFor();
    await contains(page,'.hs-chart .position','19 / 512');
    await contains(page,'.hs-chart .snapshot','16 / 512');
    assert.equal(snapshots, 1);
    assert.equal(await page.locator('.hs-source details').evaluate(el => el.open), true);
    assert.equal(await summary.evaluate(el => el === document.activeElement), true);
    await page.setViewportSize({ width: 320, height: 690 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    edit(join(rx.path,'through-015','report.json'), r => { r.cumulative.observations.store_bytes++; });
    await contains(page,'.hs-warn','已撤下节点数据');
    await contains(page,'.hs-chart .snapshot','— / 512');
    await contains(page,'.hs-chart .position','19 / 512');
    assert.equal(await page.locator('.hs-table dd').evaluateAll(dd => dd.every(d => d.textContent === '—')), true);
    await page.locator('#open-side').click();
    await page.locator('#overview').click();
    await page.locator('#cluster-view').waitFor();
    await page.goBack();
    await contains(page,'.hs-warn','已撤下节点数据');
    assert.equal(await page.locator('#host-select').inputValue(), 'steady4x');
  });

test('a manager with no local sessions keeps its existing inventory and a clear standalone empty view',
  { timeout: 20000 }, async t => {
    const { page } = await open(t,390,844,undefined,'#/host',{ tickMs: 0 });
    await contains(page,'.hs-empty','--host-session');
    assert.equal(await page.locator('#host-select').isVisible(), false);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.locator('#open-side').click();
    await page.locator('#overview').click();
    await page.locator('#cluster-view').waitFor();
    assert.equal(await page.locator('#host-view').isVisible(), false);
  });

const actual = process.env.SIANT_WEBUI_HOST_SESSION;
if (actual) test('compare local steady-runtime reports and logs through the manager and a real browser',
  { timeout: 30000 }, async t => {
    const { page,service } = await open(t,1440,960,undefined,'#/host',{ hostSession: actual, tickMs: 0 });
    const rows = service.cluster.snapshot().host_sessions;
    assert.equal(rows.filter(row => row.mode === 'c').length, 6);
    for (const row of rows) {
      if (row.tag === 'steady8x' && row.state === 'absent') continue;
      const data = readFileSync(join(actual,'logs',row.tag+'.log'),'utf8').split('\n');
      const position = JSON.parse(data.filter(line => line.startsWith('{"event":"position"'))[row.progress.position]);
      assert.equal(position.position + 1, row.progress.positions);
      assert.equal(position.sha256, row.progress.sha256);
      assert.equal(position.top1, row.progress.top1);
      assert.equal(row.hardware_verified, false);
      if (row.mode === 'c') {
        assert.equal(row.state, 'closed', row.tag);
        assert.equal(row.review, 'linked', row.tag);
        assert.equal(row.receipt.positions, 512);
      } else assert.equal(row.peer, 'aligned', row.tag);
      if (row.saved) {
        const mark = String(row.saved.positions-1).padStart(3,'0');
        const report = JSON.parse(readFileSync(join(actual,'cases',row.tag,'through-'+mark,'report.json')));
        for (const item of row.saved.nodes) {
          assert.equal(item.frames, report.cumulative.sequences[item.node]);
          assert.equal(item.control, report.cumulative.sequences[128+item.node]);
        }
      }
    }
    const choose = tag => page.locator('#host-select').selectOption(tag);
    await choose('steady4c');
    await contains(page,'.hs-source','完整关闭');
    await contains(page,'.hs-metrics','75,300,864');
    await capture(page,'steady-host-c');
    await choose('steady4x');
    await contains(page,'.hs-progress h2','RX2');
    await contains(page,'.hs-source','未复读原始回读字节');
    await capture(page,'steady-host-1440');
    await page.setViewportSize({ width: 390, height: 844 });
    await capture(page,'steady-host-390');
    assert.ok(await page.locator('.hs-chart progress').first().evaluate(p => p.offsetWidth > 120));
    if (selected({host_sessions:rows},'steady8x').state !== 'absent') {
      await choose('steady8x');
      await contains(page,'.hs-progress h2','RX0');
      await contains(page,'.hs-source','W8A8');
      await capture(page,'steady-host-rx0');
    }
  });
