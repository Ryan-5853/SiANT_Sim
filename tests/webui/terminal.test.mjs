import { test } from 'node:test';
import assert from 'node:assert/strict';
import { missingFrames, Terminal } from '../../apps/webui/terminal.mjs';

test('terminal history preserves prefix, interior and trailing gaps independently of duplicate deliveries', () => {
  const retained = [3,4,7,8,10].map(frame_seq => ({ frame_seq }));
  assert.deepEqual(missingFrames([], 0), []);
  assert.deepEqual(missingFrames([], 11), [[1,11]]);
  assert.deepEqual(missingFrames(retained, 12), [[1,2],[5,6],[9,9],[11,12]]);
  const log = Object.create(Terminal.prototype);
  const binding = { session_id: 'tab-1', generation: '4', target_id: 'sim-c', service_id: 'service' };
  Object.assign(log, { instance: binding.service_id, session: binding, id: binding.target_id, events: [], last: 0 });
  const send = (frame_seq, override) => log.accept({ ...binding, frame_seq, ...override });
  send(1);
  send(2);
  for (const stale of [{ service_id: 'other' }, { target_id: 'sim-b' }, { session_id: 'tab-2' },
    { generation: '5' }, { frame_seq: NaN }, { frame_seq: '3' }]) send(3, stale);
  assert.equal(log.last, 2);
  for (let seq = 51; seq <= 114; seq++) { send(seq); send(seq); }
  assert.equal(log.events.length, 64);
  assert.deepEqual(missingFrames(log.events, log.last), [[1,50]]);
  send(21);
  assert.equal(log.last, 114);
  send(115);
  assert.deepEqual(missingFrames(log.events, log.last), [[1,51]]);
});
