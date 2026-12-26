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

test('loopback snapshot, target detail, guarded refresh, no physical deployment or filesystem routes', async t => {
  const { request, base } = await setup(t);
  const snapshot = await (await request('/snapshot')).json();
  assert.equal(snapshot.targets.length, 5);
  assert.equal(snapshot.targets[0].fields.state.unit, null);
  assert.deepEqual(await (await request('/targets/sim-a')).json(), snapshot.targets[0]);
  assert.equal((await request('/targets/node0')).status, 404);
  assert.equal((await request('/deployments', {})).status, 409);
  assert.equal((await request('/deployments', { mode: 'mock', inventory_revision: snapshot.inventory_revision,
    path: '/not-allowed' })).status, 400);
  assert.equal((await request('/deployments/preview', { mode: 'hardware', inventory_revision: snapshot.inventory_revision })).status, 409);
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

test('unknown, duplicated and role-changing parameters are rejected without acquiring or writing', async t => {
  const { request, base, cluster, router } = await setup(t);
  const common = { mode: 'mock', inventory_revision: cluster.revision };
  const target = { ...common, target_id: 'sim-b', role: 'console', queue: false };
  const start = cluster.snapshot();
  for (const extra of [{ path: 'arbitrary' }, { command: 'other' }, { adapter: 'real' }, { token: 'inline' }]) {
    assert.equal((await request('/sessions', { ...target, ...extra })).status, 400);
    assert.equal((await request('/targets/sim-b/refresh', { ...common, ...extra })).status, 400);
  }
  assert.equal((await request('/snapshot?file=other')).status, 400);
  assert.equal((await request('/sessions?token=anything', target)).status, 400);
  const raw = JSON.stringify(target).slice(0,-1);
  for (const invalid of [raw + ',"target_id":"sim-a"}', raw + ',"t\\u0061rget_id":"sim-a"}',
    raw + ',"length":1e309}', raw + ',"args":' + '['.repeat(33) + ']'.repeat(33) + '}']) {
    const res = await fetch(base + '/api/v1/sessions', { method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: base }, body: invalid });
    assert.equal(res.status, 400);
    assert.equal((await res.json()).code, 'BAD_JSON');
  }
  assert.equal(cluster.snapshot().cursor, start.cursor);
  assert.equal(router.adapter.history.length, 0);
  const session = router.acquire('sim-b', 'console');
  const url = base + '/api/v1/sessions/' + session.session_id + '/messages';
  const data = { ...target, generation: session.generation, session_id: session.session_id,
    client_message_id: 'fixed', hex: '61', format: 'hex', length: 1 };
  for (const [input, expected] of [[{ token: session.token }, 400], [{ role: 'siant' }, 409], [{ queue: true }, 409]]) {
    const res = await fetch(url, { method: 'POST', body: JSON.stringify({ ...data, ...input }),
      headers: { 'Content-Type': 'application/json', Origin: base, Authorization: 'Bearer ' + session.token } });
    assert.equal(res.status, expected);
  }
  assert.equal(router.subscribe(session, session.token, 0).frames.length, 0);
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

test('two simultaneous API clients cannot share a writer, mutate bindings or read a private stream', async t => {
  const { request, base, cluster } = await setup(t);
  const initial = { mode: 'mock', inventory_revision: cluster.revision, role: 'console', queue: false };
  const outcomes = await Promise.all(['sim-a', 'sim-b'].map(target_id => request('/sessions', { ...initial, target_id })));
  assert.deepEqual(outcomes.map(r => r.status).sort(), [201, 409]);
  const current = await outcomes.find(r => r.status === 201).json();
  const binding = { session_id: current.session_id, generation: current.generation, target_id: current.target_id };
  const sessionPath = '/api/v1/sessions/' + current.session_id;
  const operation = (action, token, fields = {}) => fetch(base + sessionPath + action, {
    method: action ? 'POST' : 'DELETE',
    headers: { 'Content-Type': 'application/json', Origin: base, Authorization: 'Bearer ' + token },
    body: JSON.stringify({ ...initial, ...binding, ...fields }),
  });
  const message = { length: 1, format: 'hex', hex: '7f', client_message_id: 'one' };
  assert.equal((await operation('/messages', 'unknown', message)).status, 403);
  assert.equal((await operation('/messages', current.token, { ...message, session_id: 'old' })).status, 409);
  assert.equal((await operation('/messages', current.token, { ...message, generation: '0' })).status, 409);
  assert.equal((await operation('/messages', current.token, { ...message, target_id: 'sim-d' })).status, 409);
  assert.equal((await operation('', 'unknown')).status, 403);
  assert.equal((await operation('/renew', current.token)).status, 200);
  assert.equal((await operation('/messages', current.token, message)).status, 200);
  assert.equal((await (await operation('/messages', current.token, message)).json()).duplicate, true);

  const subscribe = token => new Promise((resolve, reject) => {
    const url = base.replace('http:', 'ws:') + '/api/v1/events?' +
      new URLSearchParams({ service_id: cluster.serviceId, cursor: String(cluster.cursor) });
    const ws = new WebSocket(url, { origin: base });
    ws.on('error', reject);
    ws.on('message', raw => {
      const data = JSON.parse(raw);
      if (data.event_type === 'ready') {
        ws.send(JSON.stringify({ ...binding, action: 'subscribe', token, after: 0 }));
      } else {
        ws.close();
        resolve(data);
      }
    });
  });
  const unauthorized = await subscribe('unknown');
  assert.deepEqual(unauthorized, { event_type: 'terminal.denied' });
  const privateLog = await subscribe(current.token);
  assert.deepEqual(privateLog.frames.map(f => f.direction), ['tx', 'rx']);
  assert.equal((await operation('', current.token)).status, 200);
  assert.equal((await operation('/messages', current.token, message)).status, 409);
  assert.equal((await operation('', current.token)).status, 409);
});
