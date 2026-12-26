import test from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdirSync, unlinkSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';
import { Journal } from '../../apps/manager/jobs/journal.mjs';

function fault(cluster, id = 'sim-b') {
  cluster.observe(id, 'host', { state: 'FAULT', fault: 'private diagnostic' });
  cluster.observe(id, 'host', { state: 'FAULT' });
  cluster.observe(id, 'host', { state: 'READY' });
}

test('persistent alert pages survive service and event ring rotation, exclude diagnostics and isolate cursors', async t => {
  const folder = new URL('./test-results/', import.meta.url);
  mkdirSync(folder, { recursive: true });
  const file = fileURLToPath(new URL(randomUUID() + '.sqlite', folder));
  let svc = createManager({ tickMs: 0, journal: new Journal(file) });
  let base = await svc.start(0) + '/api/v1/targets/';
  t.after(async () => { await svc.stop(); unlinkSync(file); });
  const { cluster, router, queue } = svc;
  const serviceId = cluster.serviceId;
  let announced = 0;
  cluster.on('event', event => {
    if (event.event_type !== 'alert.raised') return;
    const saved = queue.alerts(event.target_id).records[0];
    assert.equal(saved.cursor, event.cursor);
    assert.equal(event.payload.archived, true);
    announced++;
  });
  fault(cluster, 'sim-a');
  queue.db.db.exec("UPDATE sqlite_sequence SET seq=9007199254740992 WHERE name='mock_alerts'");
  for (let i = 0; i < 40; ++i) fault(cluster);
  assert.equal(cluster.recent('sim-b').events.length, 32);
  assert.equal(announced, 41);
  router.reports.faults.set('sim-c', 'timeout');
  for (let i = 0; i < 5; ++i) router.refresh('sim-c');
  const report = queue.alerts('sim-c').records;
  assert.equal(report.length, 1);
  assert.equal(report[0].source, 'report');
  assert.equal(report[0].consecutive_failures, 3);
  assert.equal(report[0].cause, 'NO_RESPONSE');
  const session = router.acquire('sim-b', 'console');
  router.exchange(session, session.token, {
    format: 'hex', length: 4, hex: 'c0decafe', client_message_id: 'private-client',
  });
  router.adapter.fault = 'disconnect';
  assert.throws(() => router.release(session, session.token), { code: 'QUARANTINED' });
  assert.equal(announced, 43);
  const cursor = cluster.cursor;
  const read = async (id, position) => {
    const response = await fetch(base + id + '/alerts' + (position ? '/' + position : ''));
    assert.equal(response.status, 200);
    return response.json();
  };
  const first = await read('sim-b');
  assert.equal(first.records[0].code, 'RELEASE_UNKNOWN');
  assert.equal(first.records[0].generation, session.generation);
  assert.equal(first.records[0].alert_id, '9007199254741034');
  assert.equal(first.records.length, 12);
  assert.ok(BigInt(first.next) > BigInt(Number.MAX_SAFE_INTEGER));
  for (const detail of ['private-client','private diagnostic','c0decafe',session.token,session.session_id]) {
    assert.equal(JSON.stringify(first).includes(detail), false);
  }
  for (const invalid of ['sim-a/alerts/' + first.next, 'sim-b/alerts/9223372036854775808',
    'sim-b/alerts/0001', 'real/alerts']) assert.equal((await fetch(base + invalid)).status, 404);
  assert.equal((await fetch(base + 'sim-b/alerts?path=anything')).status, 400);
  assert.equal(cluster.cursor, cursor);
  await svc.stop();
  svc = createManager({ tickMs: 0, journal: new Journal(file) });
  base = await svc.start(0) + '/api/v1/targets/';
  assert.notEqual(svc.cluster.serviceId, serviceId);
  assert.equal(svc.router.status().fault.code, 'RESTART_UNKNOWN');
  assert.equal(svc.cluster.recent('sim-b').events.length, 0);
  const after = await read('sim-b');
  assert.deepEqual(after.records, first.records);
  assert.equal(after.service_id, svc.cluster.serviceId);
  fault(svc.cluster);
  const collected = [...first.records];
  for (let next = first.next; next;) {
    const page = await read('sim-b', next);
    assert.ok(page.records.length <= 12);
    collected.push(...page.records);
    next = page.next;
  }
  assert.equal(collected.length, 41);
  assert.equal(new Set(collected.map(row => row.alert_id)).size, 41);
  assert.equal(collected.at(-1).alert_id, '9007199254740993');
  assert.ok(collected.every(row => row.service_id === serviceId));
  assert.equal((await read('sim-b')).records[0].service_id, after.service_id);
  assert.equal((await read('sim-a')).records.length, 1);
});

test('alert storage errors cannot suppress a quarantine, disclose internals or report a false archive', async t => {
  const journal = new Journal();
  const svc = createManager({ tickMs: 0, journal });
  const base = await svc.start(0) + '/api/v1/targets/';
  t.after(() => svc.stop());
  const { cluster, router, queue } = svc;
  journal.recordAlert = () => { throw new Error('/private/location'); };
  fault(cluster);
  const session = router.acquire('sim-b', 'console');
  router.adapter.fault = 'disconnect';
  assert.throws(() => router.release(session, session.token), { code: 'QUARANTINED' });
  assert.throws(() => router.acquire('sim-a', 'console'), { code: 'QUARANTINED' });
  const recent = cluster.recent('sim-b').events.filter(e => e.event_type === 'alert.raised');
  assert.deepEqual(recent.map(e => e.payload.archived), [false, false]);
  assert.equal(queue.alerts('sim-b').unsaved, 2);
  assert.equal(queue.alerts('sim-a').unsaved, 0);
  assert.equal(queue.alerts('sim-b').records.length, 0);
  assert.equal(JSON.stringify(recent).includes('private/location'), false);
  journal.alerts = journal.recordAlert;
  const degraded = await fetch(base + 'sim-b/alerts');
  assert.equal(degraded.status, 503);
  assert.doesNotMatch(await degraded.text(), /private\/location/);
});
