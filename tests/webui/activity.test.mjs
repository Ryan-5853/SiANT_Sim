import test from 'node:test';
import assert from 'node:assert/strict';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { applyEvent } from '../../apps/webui/state.mjs';

test('terminal end events, expiry and quarantine have no credential, message ID or raw data', async t => {
  let time = 100000;
  const cluster = new Cluster({ clock: () => time });
  const svc = createManager({ tickMs: 0, cluster });
  const base = await svc.start(0) + '/api/v1/targets/';
  t.after(() => svc.stop());
  const snapshot = cluster.snapshot();
  const router = svc.router;
  const session = router.acquire('sim-b', 'console');
  const sensitive = ['do-not-store', 'ffeeddcc', session.token, session.session_id];
  router.exchange(session, session.token, {
    client_message_id: sensitive[0], hex: sensitive[1], length: 4, format: 'hex',
  });
  router.release(session, session.token);
  const another = router.acquire('sim-b', 'console');
  time += another.lease_ms;
  router.tick();
  assert.throws(() => router.acquire('sim-b', 'console'), { code: 'STALE_OBSERVATION' });
  cluster.hostTick('sim-b');
  const next = router.acquire('sim-b', 'console');
  router.adapter.fault = 'disconnect';
  assert.throws(() => router.release(next, next.token), { code: 'QUARANTINED' });
  const cursor = cluster.cursor, events = cluster.replay(snapshot.service_id, snapshot.cursor);
  for (const event of events) assert.equal(applyEvent(snapshot, event), 'updated');
  const log = await (await fetch(base + 'sim-b/history')).json();
  const ends = log.events.filter(e => e.event_type === 'session.ended');
  assert.deepEqual(ends.map(e => e.payload.reason), ['isolated','expired','released']);
  assert.equal(log.events[0].event_type, 'alert.raised');
  assert.equal(log.events[0].payload.code, 'RELEASE_UNKNOWN');
  assert.equal(log.routes.find(e => e.reason === 'expired').generation, another.generation);
  for (const secret of sensitive) assert.equal(JSON.stringify([events,log]).includes(secret), false);
  assert.deepEqual((await (await fetch(base + 'sim-a/history')).json()).events, []);
  assert.equal((await fetch(base + 'real/history')).status, 404);
  assert.equal((await fetch(base + 'sim-a/history?path=anything')).status, 404);
  assert.equal((await fetch(base + 'sim-a/history/not-a-job')).status, 404);
  assert.equal(cluster.cursor, cursor);
  assert.equal(snapshot.cursor, String(cursor));
});

test('observation timeline keeps real receipts, skips fieldless updates and bounds the activity history', () => {
  let time = 200000;
  const cluster = new Cluster({ clock: () => time });
  const count = cluster.recent('sim-a').observations.length;
  cluster.observe('sim-a', 'diagnostic', {});
  assert.equal(cluster.recent('sim-a').observations.length, count);
  cluster.observe('sim-a', 'host', { state: 'FAULT' });
  cluster.observe('sim-a', 'host', { state: 'FAULT' });
  assert.equal(cluster.recent('sim-a').events.length, 1);
  for (let i = 0; i < 40; i++) {
    time += 400;
    cluster.observe('sim-a', 'host', { state: 'READY' });
    cluster.observe('sim-a', 'host', { state: 'FAULT' });
  }
  const log = cluster.recent('sim-a');
  assert.equal(log.observations.length, 24);
  assert.equal(log.observations[0].received_at_ms, time);
  assert.equal(log.events.length, 32);
  assert.equal(log.events[0].payload.code, 'DEVICE_FAULT');
  log.events.pop();
  assert.equal(cluster.recent('sim-a').events.length, 32);
  assert.equal(cluster.recent('sim-d').observations[0].received_at_ms, 104000);
});
