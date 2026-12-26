import test from 'node:test';
import assert from 'node:assert/strict';
import { loadSimulation, openSimulation } from '../../apps/manager/simulation.mjs';
import { metricsFixture } from './metrics-fixture.mjs';
import { fixture } from './report-fixture.mjs';

function valid(report) {
  const total = row => Object.values(row.primary_ns).reduce((a,b) => a + b, 0);
  assert.equal(total(report), report.node_count * report.sim_time_ns);
  assert.equal(report.nodes.length, report.node_count);
  for (const n of report.nodes) assert.equal(total(n), report.sim_time_ns);
  assert.equal(report.longest_window_ns, Math.max(...report.nodes.map(n => n.longest_window_ns)));
}

test('primary durations sum to node-time and never replace concurrent busy counters', t => {
  const old = loadSimulation(fixture(t).directory);
  assert.equal(old.primary_ns, null);
  assert.equal(old.host_dispatches, null);
  const f = metricsFixture(t);
  const report = loadSimulation(f.directory);
  valid(report);
  assert.equal(report.primary_ns.frame_serial, 256000000);
  assert.notEqual(report.nodes[0].primary_ns.dma, report.nodes[0].dma_busy_ns);
  assert.equal(report.nodes[0].axi_valid_bytes, 2000);
  assert.equal(report.nodes[0].dtcm_valid_bytes, 2200);
  assert.equal(report.effective_macs_per_second, 167772160);
  const path = process.env.SIANT_WEBUI_METRICS;
  if (path) for (const name of ['p3-w8a8','tiny-dense','paired']) {
    valid(loadSimulation(path + '/' + name));
  }
});

test('Host dispatch is a global trace lane and truncated requests are counted separately', t => {
  const f = metricsFixture(t);
  const sim = openSimulation(f.directory);
  const lane = sim.extras.get('timeline').tracks.find(t => t.resource === 'host_dispatch');
  assert.equal(lane.node, null);
  assert.equal(lane.events.length, 4);
  assert.equal(lane.busy_ns, 1600);
  const path = process.env.SIANT_WEBUI_HOST;
  if (path) {
    for (const name of ['p3','p3-stop','tiny','paired','decoder-stop']) {
      const report = loadSimulation(path + '/' + name);
      valid(report);
      assert.ok(report.host_dispatches > 0);
      if (name === 'p3') {
        assert.equal(report.host_dispatch_busy_ns, 219200);
        assert.equal(report.host_dispatch_wait_ns, 104800);
      }
      if (name === 'p3-stop') {
        assert.equal(report.host_dispatches, 30);
        assert.equal(report.request_frames, 29);
        assert.equal(report.host_dispatch_busy_ns, report.sim_time_ns);
      }
      if (name === 'decoder-stop') {
        assert.equal(report.status, 'TIMEOUT');
        assert.equal(report.executed_numeric, false);
        assert.equal(report.past, 0);
      }
    }
  }
});

test('primary timings, effective rate and Host charge reject mismatched scalar or trace evidence', t => {
  for (const change of [
    r => r.primary_ns.cpu++, r => delete r.nodes[1].primary_ns.wait,
    r => { r.primary_ns.idle++; r.primary_ns.barrier--; },
    r => { r.nodes[0].primary_ns.cpu--; r.nodes[0].primary_ns.idle++; },
    r => r.primary_ns.extra = 0, r => r.effective_macs_per_second++,
    r => r.longest_window_ns++, r => r.nodes[0].axi_valid_bytes = -1,
    r => r.host_dispatch_busy_ns++, r => r.host_dispatches++, r => r.host_dispatch_utilization = 1,
    (_, f) => f.manifest.hardware.host.dispatch_ns = 1000000001,
    (_, f) => f.traceEvents.at(-1).args.attempt = 1,
    (_, f) => f.traceEvents.at(-1).name = 'GEMV',
    (_, f) => f.traceEvents.pop(),
  ]) {
    const f = metricsFixture(t);
    change(f.result, f);
    assert.throws(() => loadSimulation(f.save()), /仿真结果无效/, String(change));
  }
});
