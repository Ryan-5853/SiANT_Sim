import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { createManager } from '../../apps/manager/server.mjs';

const WebSocket = createRequire(new URL('../../apps/manager/package.json', import.meta.url))('ws');

async function setup(t) {
  const manager = createManager({ tickMs: 0 });
  const base = await manager.start(0);
  t.after(() => manager.stop());
  assert.equal(manager.server.address().address, '127.0.0.1');
  const request = async (path, data, origin = base) => {
    const opts = data === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: origin }, body: JSON.stringify(data),
    };
    return fetch(base + '/api/v1' + path, opts);
  };
  return { ...manager, base, request };
}

test('loopback snapshot, target detail, guarded refresh, no deployment or filesystem routes', async t => {
  const { request, base } = await setup(t);
  const snapshot = await (await request('/snapshot')).json();
  assert.equal(snapshot.targets.length, 5);
  assert.equal(snapshot.targets[0].fields.state.unit, null);
  assert.deepEqual(await (await request('/targets/sim-a')).json(), snapshot.targets[0]);
  assert.equal((await request('/targets/node0')).status, 404);
  assert.equal((await request('/deployments', {})).status, 404);
  assert.equal((await fetch(base + '/apps/manager/package.json')).status, 404);
  const input = { mode: 'mock', inventory_revision: snapshot.inventory_revision };
  const path = '/targets/sim-a/refresh';
  assert.equal((await request(path, input, 'http://example.invalid')).status, 403);
  assert.equal((await request(path, { ...input, mode: 'real' })).status, 409);
  assert.equal((await request(path, { ...input, inventory_revision: 'old' })).status, 409);
  assert.equal((await request(path, { ...input, extra: '0'.repeat(8193) })).status, 413);
  assert.equal((await request(path, input)).status, 200);
  assert.equal((await request('/targets/sim-d/refresh', input)).status, 409);
});

test('WebSocket resumes from a snapshot, preserves event revisions and signals gaps', async t => {
  const { base, cluster } = await setup(t);
  const start = cluster.snapshot();
  cluster.hostTick('sim-a');
  cluster.hostTick('sim-a');
  const events = (service_id, cursor, origin = base) => new Promise((resolve, reject) => {
    const url = base.replace('http:', 'ws:') + '/api/v1/events?' + new URLSearchParams({ service_id, cursor });
    const ws = new WebSocket(url, { origin });
    const messages = [];
    ws.on('message', bytes => {
      const event = JSON.parse(bytes);
      messages.push(event);
      if (['ready', 'gap'].includes(event.event_type)) ws.close();
    });
    ws.on('error', reject);
    ws.on('close', () => resolve(messages));
  });
  const replies = await events(start.service_id, start.cursor);
  assert.deepEqual(replies.map(e => e.event_type), ['device.observed', 'device.observed', 'ready']);
  assert.deepEqual(replies.map(e => e.cursor), ['1', '2', '2']);
  assert.equal(replies[0].payload.fields.progress.value, 19);
  assert.equal(replies[1].payload.fields.progress.value, 22);
  assert.equal((await events(start.service_id, '3'))[0].event_type, 'gap');
  assert.equal((await events('different', '0'))[0].event_type, 'gap');
  await assert.rejects(events(start.service_id, '1', 'http://example.invalid'));
});
