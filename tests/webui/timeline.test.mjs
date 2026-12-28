import test from 'node:test';
import assert from 'node:assert/strict';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { fixture } from './report-fixture.mjs';
import { rounds } from './timeline-fixture.mjs';

test('round selector serves independent integer-nanosecond tracks and a compact last-round index', async t => {
  const service = createManager({ tickMs: 0, simulation: rounds(t).directory });
  const base = await service.start(0) + '/api/v1/simulation';
  t.after(() => service.stop());
  const index = await (await fetch(base)).json();
  assert.equal(index.rounds.length, 3);
  assert.equal(index.repetition, 3);
  assert.deepEqual(index.timeline, { kind: 'trace', interval_count: 16, track_count: 12 });
  assert.equal((await (await fetch(base + '/timeline')).json()).repetition, 3);
  for (const i of [1, 2, 3]) {
    const url = base + '/rounds/' + i;
    const r = await (await fetch(url)).json();
    const timeline = await (await fetch(url + '/timeline')).json();
    assert.equal(r.service_id, index.service_id);
    assert.equal(timeline.service_id, index.service_id);
    assert.equal(r.repetition, i);
    assert.equal(timeline.sim_time_ns, i * 100000000);
    const first = timeline.tracks[0];
    assert.equal(first.resource, 'cpu');
    assert.equal(first.events[0].start_ns, 1);
    assert.equal(first.busy_ns, 20000000);
    assert.doesNotMatch(JSON.stringify(timeline), /private|request_hex|raw|token/);
  }
  for (const key of ['0', '4', '01', '1/trace.json']) {
    assert.equal((await fetch(base + '/rounds/' + key)).status, 404);
  }
});

test('timeline rejects mixed rounds, invalid IDs, overlapping lanes and wall-time substitutions', t => {
  for (const change of [
    r => { r.result.repetitions[0].repetition = 9; },
    r => { r.result.sim_time_ns++; },
    r => { r.traceEvents[0].args.node = 99; },
    r => { r.traceEvents[0].args.resource = '/etc/file'; },
    r => { r.traceEvents[0].args.repetition = 4; },
    r => { r.traceEvents[0].ts = 25; },
    r => { r.traceEvents.push(r.traceEvents[0]); },
    r => { r.traceEvents.shift(); },
    r => { r.traceEvents[0].args.end_ns = 500000000; },
  ]) {
    const run = rounds(t);
    change(run);
    assert.throws(() => openSimulation(run.save()), /仿真结果无效/);
  }
});

test('command and control endpoint spans do not imply an instruction-level resource trace', t => {
  const { result, write } = fixture(t);
  result.batches = [
    { batch: 1, endpoint: 128, status: 'OK', start_ns: 0, end_ns: 5000 },
    { batch: 2, endpoint: 0, status: 'CANCELLED', start_ns: 500, end_ns: 2300 },
  ];
  const { extras } = openSimulation(write());
  const timeline = extras.get('timeline');
  assert.equal(timeline.kind, 'endpoints');
  assert.deepEqual(timeline.tracks.map(lane => lane.resource), ['control_endpoint', 'mcu_endpoint']);
  assert.equal(timeline.tracks[1].events[0].name, 'CANCELLED');
  result.batches[0].end_ns = result.sim_time_ns + 1;
  assert.throws(() => openSimulation(write()), /timeline.interval/);
});
