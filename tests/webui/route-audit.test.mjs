import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';
import { Journal } from '../../apps/manager/jobs/journal.mjs';
import { Cluster } from '../../apps/manager/cluster.mjs';

function database(t) {
  const root = fileURLToPath(new URL('./test-results/', import.meta.url));
  mkdirSync(root, { recursive: true });
  const dir = mkdtempSync(root + 'route-');
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir + '/mock.sqlite';
}

const path = '/api/v1/routers/mock-01';
const data = state => ({
  service_id: state.service_id, mode: state.mode, inventory_revision: state.inventory_revision,
  revision: state.router.revision, generation: state.router.generation, target_id: state.router.fault?.target_id,
  confirmed: true,
});

test('a separate manager exiting during a terminal leaves a durable isolation and no old lease', async t => {
  const file = database(t);
  const broken = spawnSync(process.execPath, ['--input-type=module', '-e', `
    import { createManager } from './apps/manager/server.mjs';
    import { Journal } from './apps/manager/jobs/journal.mjs';
    const manager = createManager({ journal: new Journal(process.argv[1]), tickMs: 0 });
    const active = manager.router.acquire('sim-b', 'console');
    manager.router.exchange(active, active.token, {
      client_message_id: 'private-frame', format: 'hex', length: 4, hex: 'fefe0001',
    });
    console.log(JSON.stringify({ ...active, service_id: manager.cluster.serviceId }));
    // Deliberately bypass manager.stop() after the hold is durable.
    process.exit(17);
  `, file], { cwd: new URL('../../', import.meta.url), encoding: 'utf8', timeout: 8000 });
  assert.equal(broken.status, 17, broken.stderr);
  const old = JSON.parse(broken.stdout);
  const service = createManager({ journal: new Journal(file), tickMs: 0 });
  const base = await service.start(0);
  const { router } = service;
  const get = async () => (await fetch(base + path + '/audit')).json();
  const recover = (body, extra = '') => fetch(base + path + '/recover' + extra, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Origin: base }, body: JSON.stringify(body),
  });
  try {
    const state = await get();
    assert.notEqual(state.service_id, old.service_id);
    assert.equal(state.router.fault.code, 'RESTART_UNKNOWN');
    assert.equal(state.router.confirmed_target, null);
    assert.equal(state.router.fault.purpose, 'terminal');
    assert.equal(state.router.poll.paused, true);
    assert.equal(state.router.generation, old.generation);
    assert.deepEqual(state.entries.map(e => e.phase), ['held', 'selecting']);
    for (const value of [old.token, old.session_id, 'private-frame', 'fefe0001', 'route_key', 'demo/willow']) {
      assert.ok(!JSON.stringify(state).includes(value));
    }
    assert.throws(() => router.acquire('sim-a', 'console'), { code: 'QUARANTINED' });
    assert.throws(() => router.refresh('sim-c'), { code: 'QUARANTINED' });
    assert.throws(() => router.renew(old, old.token), { code: 'STALE_SESSION' });
    assert.equal(router.receive(old, Buffer.from('late'), 'stale'), false);
    const body = data(state);
    for (const change of [{ target_id: 'sim-a' }, { service_id: old.service_id }, { generation: 1 },
      { revision: '-1' }, { confirmed: false }, { inventory_revision: 'unknown' }]) {
      assert.equal((await recover({ ...body, ...change })).status, 409);
    }
    assert.equal((await recover({ ...body, route_key: 'invalid' })).status, 400);
    assert.equal((await recover(body, '?q=1')).status, 400);
    assert.equal((await fetch(base + path + '/audit?target=sim-b')).status, 400);
    router.adapter.fault = 'offline';
    assert.equal((await recover(body)).status, 409);
    router.adapter.fault = null;
    assert.equal((await recover(body)).status, 409); // observation has changed
    const updated = data(await get());
    const response = await recover(updated);
    assert.equal(response.status, 200);
    const clear = await response.json();
    assert.equal(clear.router.fault, null);
    assert.equal(clear.entries[0].phase, 'recovered');
    assert.equal(router.adapter.history.length, 0); // no implicit reselection
    assert.equal((await recover(updated)).status, 409);
    const current = router.acquire('sim-a', 'console');
    assert.ok(BigInt(current.generation) > BigInt(old.generation));
    assert.throws(() => router.release(old, old.token), { code: 'STALE_SESSION' });
    assert.equal(router.status().confirmed_target, 'sim-a');
  } finally { await service.stop(); }
  const reopened = createManager({ journal: new Journal(file), tickMs: 0 });
  try {
    assert.equal(reopened.router.status().fault, null);
    assert.equal(reopened.router.audit().entries[0].phase, 'released');
  } finally { await reopened.stop(); }
});

test('selector deadline, stale readback, disappearing adapter and external changes isolate before writes', async () => {
  for (const failure of ['late', 'unavailable', 'stale', 'future', 'external', 'channel', 'false_disconnect']) {
    let now = 10000;
    const service = createManager({ cluster: new Cluster({ clock: () => now }), tickMs: 0 });
    const { router } = service;
    const mock = router.adapter;
    try {
      if (failure === 'late') {
        const select = mock.select.bind(mock);
        mock.select = (...args) => { const result = select(...args); now += 1001; return result; };
      }
      if (failure === 'stale' || failure === 'future') {
        const inspect = mock.inspect.bind(mock);
        mock.inspect = () => ({ ...inspect(), observed_at_ms: failure === 'stale' ? now - 1001 : now + 1 });
      }
      assert.throws(() => {
        const lease = router.acquire('sim-b', 'console');
        if (failure === 'unavailable') mock.fault = 'offline';
        if (failure === 'external') mock.selected.target_id = 'sim-c';
        if (failure === 'channel') mock.selected.channel = 'mock_update';
        if (failure === 'false_disconnect') {
          mock.disconnect = () => ({ known: true, selected: null });
          router.release(lease, lease.token);
        }
        router.tick();
      }, { code: 'QUARANTINED' });
      assert.equal(router.status().confirmed_target, null);
      assert.throws(() => router.acquire('sim-c', 'siant'), { code: 'QUARANTINED' });
      assert.equal(router.audit().entries[0].phase, 'isolated');
    } finally { await service.stop(); }
  }
});

test('route audit preserves the pre-change inventory revision and expected UID after a mapping fault', async t => {
  const service = createManager({ tickMs: 0 });
  t.after(() => service.stop());
  const { router, cluster } = service;
  const a = router.acquire('sim-a', 'console');
  const before = cluster.revision;
  cluster.revision = 'demo-v2';
  Object.assign(cluster.get('sim-a'), { expected_uid: 'DEMO-UID-Z', mapping_revision: cluster.revision });
  router.adapter.selected.uid = 'DEMO-UID-Z';
  assert.throws(() => router.renew(a, a.token), { code: 'QUARANTINED' });
  const entry = router.audit().entries[0];
  assert.equal(entry.phase, 'isolated');
  assert.equal(entry.mapping_revision, before);
  assert.equal(entry.expected_uid, 'DEMO-UID-A');
  assert.equal(entry.actual_uid, 'DEMO-UID-Z');
  assert.equal(router.audit().inventory_revision, 'demo-v2');
  router.recover();
  assert.equal(router.audit().entries[0].expected_uid, 'DEMO-UID-A');
});

test('bounded route metadata never evicts the active checkpoint', async () => {
  const service = createManager({ tickMs: 0 });
  const { router, queue } = service;
  try {
    for (let i = 0; i < 68; i++) {
      const lease = router.acquire('sim-b', 'console');
      router.release(lease, lease.token);
    }
    assert.equal(router.audit().entries.length, 32);
    assert.equal(queue.db.routes(512).length, 256);
    assert.equal(queue.db.routes(1)[0].generation, '68');
  } finally { await service.stop(); }
});
