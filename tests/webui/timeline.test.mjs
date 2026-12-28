import test from 'node:test';
import assert from 'node:assert/strict';
import { openSimulation } from '../../apps/manager/simulation.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { fixture } from './report-fixture.mjs';
import { rounds, startupTimeout } from './timeline-fixture.mjs';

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

test('probe timeouts keep observed durations and never invent a committed model position', t => {
  for (const kind of ['p3', 'tiny', 'decoder']) {
    const f = startupTimeout(t, kind);
    const { index, extras } = openSimulation(f.directory);
    assert.equal(index.status, 'TIMEOUT');
    assert.equal(index.startup.stage, 'probe');
    assert.equal(index.startup.batch, 0);
    assert.equal(index.numeric_checked, false);
    assert.equal(extras.has('validation/0'), false);
    if (kind !== 'p3') assert.deepEqual(index.positions, []);
    if (kind === 'decoder') {
      assert.equal(index.startup.seq, 0);
      assert.equal(extras.has('timeline'), false);
      assert.deepEqual(index.startup.truncated, []);
    } else {
      const events = extras.get('timeline').tracks.flatMap(lane => lane.events);
      assert.deepEqual(index.startup.truncated, ['uart_rx']);
      assert.ok(events.every(e => e.batch === 0 && e.stage === 'probe' && e.position == null));
      const cut = events.filter(e => e.incomplete);
      assert.equal(cut.length, 1);
      assert.equal(cut[0].end_ns, 200000);
      assert.equal(cut[0].scheduled_end_ns, undefined);
    }
    assert.doesNotMatch(JSON.stringify([index,...extras.values()]), /private|request_hex/);
  }
  const legacy = startupTimeout(t);
  legacy.traceEvents.length = 0;
  assert.equal(openSimulation(legacy.save()).index.timeline, undefined);
});

test('startup retry timeout runs from the actual retransmission grant, including a busy wire', t => {
  const f = startupTimeout(t);
  Object.assign(f.manifest.experiment, { timeout_ns: 1, max_retries: 1 });
  Object.assign(f.result, { sim_time_ns: 173335, request_frames: 2, request_bytes: 104, instructions: 0,
    response_frames: 0, response_bytes: 0 });
  Object.assign(f.result.nodes[0], { cpu_busy_ns: 1, uart_busy_ns: 173335, end_ns: 173335 });
  const [request, cpu] = f.traceEvents;
  const retry = structuredClone(request);
  retry.ts = 173.334;
  Object.assign(retry.args, { attempt: 2, start_ns: 173334 });
  for (const e of [retry, cpu]) {
    e.dur = .001;
    Object.assign(e.args, { end_ns: 173335, incomplete: true });
  }
  f.traceEvents[2] = retry;
  const { index } = openSimulation(f.save());
  assert.deepEqual(index.startup.truncated, ['cpu', 'uart_tx']);
  f.manifest.experiment.timeout_ns = 2;
  assert.throws(() => openSimulation(f.save()), /trace.deadline/);
  f.manifest.experiment.timeout_ns = 1;
  retry.args.attempt = 1;
  assert.throws(() => openSimulation(f.save()), /trace.requests/);
});

test('only a failed startup may carry batch zero without a decoder position', t => {
  for (const edit of [
    f => f.result.instructions = 0, f => f.result.nodes[0].uart_busy_ns++,
    f => f.result.status = 'OK', f => f.result.numeric_checked = true, f => f.result.failed_batch = 1,
    f => f.result.stage = 'reset', f => f.manifest.experiment.timeout_ns++, f => f.manifest.experiment.max_retries++,
    f => f.traceEvents[0].args.batch = 1, f => f.traceEvents[1].args.position = 0,
    f => f.traceEvents[1].args.stage = 'decode', f => f.traceEvents[1].args.incomplete = true,
    f => f.traceEvents[1].args.seq = 1, f => f.traceEvents[1].args.epoch = 1, f => f.traceEvents[1].args.attempt = 2,
    f => f.traceEvents[2].args.incomplete = 'true', f => f.traceEvents[2].args.scheduled_end_ns = 200000,
    f => { const e = f.traceEvents[2]; e.args.end_ns++; e.dur = (e.args.end_ns - e.args.start_ns) / 1000; },
  ]) {
    const f = startupTimeout(t);
    edit(f);
    assert.throws(() => openSimulation(f.save()), /startup|trace/);
  }
  for (const kind of ['p3', 'decoder']) {
    for (const edit of [{ batch: 1 }, { seq: 1 }, { epoch: 1 }, { end_ns: 200001 }, { status: 'OK' }]) {
      const f = startupTimeout(t, kind);
      Object.assign(f.tx, edit);
      assert.throws(() => openSimulation(f.save()), /startup/);
    }
  }
});

const startup = process.env.SIANT_WEBUI_STARTUP;
if (startup) test('offline P1–P5 probe failures preserve UART, CPU and control cutoffs', () => {
  for (const [name, end, resource, cpu, instructions] of [
    ['p1-fill', 200000, null, null, 1], ['p2-gemv', 200000, null, null, 1],
    ['p3-w8a8', 200000, 'uart_rx', 100, 1], ['tiny-dense', 200000, 'uart_rx', 100, 1],
    ['tiny-dense-tx', 1, 'uart_tx', 0, 0], ['tiny-dense-cpu', 173400, 'cpu', 66, 0],
    ['tiny-dense-control', 400000, 'control', 0, 0], ['p5-smollm2-w8a8', 200000, null, 100, 1],
  ]) {
    const { index, extras } = openSimulation(startup + '/' + name);
    assert.equal(index.status, 'TIMEOUT');
    assert.equal(index.sim_time_ns, end);
    assert.equal(index.instructions, instructions);
    assert.equal(index.cpu_busy_ns, cpu);
    assert.equal(index.numeric_checked, false);
    assert.deepEqual(index.startup.truncated, resource == null ? [] : [resource]);
    if (resource) {
      const lane = extras.get('timeline').tracks.find(l => l.resource === resource);
      assert.equal(lane.events.at(-1).end_ns, end);
      assert.equal(lane.events.at(-1).incomplete, true);
    }
  }
});
