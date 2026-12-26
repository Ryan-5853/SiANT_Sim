import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { once } from 'node:events';
import { Cluster } from '../../apps/manager/cluster.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { sendEvent } from '../../apps/manager/events.mjs';
import { applyEvent, stateOf } from '../../apps/webui/state.mjs';

const WebSocket = createRequire(new URL('../../apps/manager/package.json', import.meta.url))('ws');
async function open(t, options = {}) {
  const service = createManager({ tickMs: 0, heartbeatMs: 120, ...options });
  const origin = await service.start(0);
  t.after(() => service.stop());
  const connect = ({ cursor = String(service.cluster.cursor), extra = '', ...socket } = {}) => {
    const search = new URLSearchParams({ service_id: service.cluster.serviceId, cursor });
    const ws = new WebSocket(origin.replace('http:', 'ws:') + '/api/v1/events?' + search + extra, { origin, ...socket });
    ws.on('message', value => {
      const event = JSON.parse(value);
      ws.emit(event.event_type, event);
    });
    return ws;
  };
  return { service, connect };
}

test('idle heartbeats align clocks without renewing a terminal or refreshing stale observations', { timeout: 5000 }, async t => {
  let clock = 50000;
  const cluster = new Cluster({ clock: () => clock });
  const { connect, service } = await open(t, { cluster });
  const session = service.router.acquire('sim-b', 'console');
  const snapshot = cluster.snapshot();
  const ws = connect();
  const [ready] = await once(ws, 'ready');
  assert.equal(applyEvent(snapshot, ready), 'ready');
  clock += session.lease_ms + 1;
  const [heartbeat] = await once(ws, 'heartbeat');
  assert.equal(heartbeat.cursor, snapshot.cursor);
  assert.equal(heartbeat.server_time_ms, clock);
  assert.equal(applyEvent(snapshot, heartbeat), 'heartbeat');
  assert.equal(stateOf(snapshot.targets[0], clock), 'STALE');
  assert.deepEqual(snapshot.targets, cluster.snapshot().targets);
  for (const change of [{ cursor: '-1' }, { cursor: 0 }, { cursor: '2'.repeat(50) }, { cursor: '99999' },
    { service_id: 'alien' }, { server_time_ms: null }]) {
    assert.equal(applyEvent(snapshot, { ...heartbeat, ...change }), 'gap');
  }
  assert.throws(() => service.router.renew(session, session.token), { code: 'STALE_SESSION' });
});

test('missing and mismatched transport pong retire only the affected observer', { timeout: 5000 }, async t => {
  const { connect, service } = await open(t);
  const active = connect(), silent = connect({ autoPong: false }), wrong = connect({ autoPong: false });
  wrong.on('ping', () => wrong.pong('old'));
  const closed = Promise.all([once(silent, 'close'), once(wrong, 'close')]);
  await once(active, 'ready');
  assert.deepEqual((await closed).map(([code]) => code), [1006, 1006]);
  const delivered = once(active, 'device.observed');
  service.cluster.hostTick('sim-a');
  assert.equal((await delivered)[0].target_id, 'sim-a');
  assert.equal(active.readyState, active.OPEN);
});

test('history loss identifies exactly the evicted range and unknown upgrade keys are refused', { timeout: 5000 }, async t => {
  const cluster = new Cluster({ historySize: 2 });
  cluster.cursor = 9007199254740992n;
  const { connect } = await open(t, { cluster });
  const before = String(cluster.cursor);
  for (let i = 0; i < 5; i++) cluster.hostTick('sim-a');
  const [gap] = await once(connect({ cursor: before }), 'gap');
  assert.equal(gap.reason, 'history_lost');
  assert.deepEqual(gap.missing, ['9007199254740993', '9007199254740995']);
  assert.equal(gap.cursor, '9007199254740997');
  for (const [cursor, reason] of [['bad', 'invalid_cursor'], ['9007199254740998', 'cursor_ahead']]) {
    const [reply] = await once(connect({ cursor }), 'gap');
    assert.equal(reply.reason, reason);
    assert.equal(reply.missing, undefined);
  }
  assert.equal(cluster.gap('restarted', before).reason, 'service_changed');
  for (const extra of ['&cursor=1', '&token=not-accepted', '&path=mock']) {
    await assert.rejects(once(connect({ extra }), 'open'));
  }
});

test('one byte budget bounds replay, broadcasts and private terminal frames including multibyte text', () => {
  const sent = [], closed = [];
  const ws = {
    OPEN: 1, readyState: 1, bufferedAmount: 256 * 1024 - 3,
    send(data) { sent.push(data); },
    close(code) { closed.push(code); this.readyState = 2; },
  };
  assert.equal(sendEvent(ws, '好'), true);
  assert.equal(sendEvent(ws, '您好'), false);
  assert.equal(sendEvent(ws, 'x'), false);
  assert.deepEqual(sent, ['好']);
  assert.deepEqual(closed, [1013]);
});
