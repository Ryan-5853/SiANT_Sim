import test from 'node:test';
import assert from 'node:assert/strict';
import { loadSimulation } from '../../apps/manager/simulation.mjs';
import { costFixture } from './cost-fixture.mjs';

test('external CPU coverage is complete, ordered and distinct from measured device evidence', t => {
  const f = costFixture(t);
  f.manifest.cost_profile.ops.reverse();
  for (const path of [f.write(), process.env.SIANT_WEBUI_COST].filter(Boolean)) {
    const report = loadSimulation(path);
    assert.equal(report.measured_hardware, false);
    assert.equal(report.cost_profile.source, 'synthetic');
    assert.equal(report.cost_profile.combinations, 22);
    assert.deepEqual(report.cost_profile.ops[0], { op: 33, fmt: 2, scale_ppm: 1500000, extra_cycles: 31 });
    assert.equal(report.cost_defaults.ops.length, 20);
    assert.equal(report.cost_defaults.scale_ppm, 1000000);
    assert.equal(report.timing_sources.cpu, 'synthetic');
    assert.doesNotMatch(JSON.stringify(report), /private|provenance|\.json/);
  }
  const other = costFixture(t, 'fitted');
  other.manifest.cost_profile.id = '/private/file';
  const report = loadSimulation(other.write());
  assert.equal(report.cost_profile.id, null);
  assert.equal(report.timing_sources.cpu, 'fitted');
  assert.equal(report.timing_sources.command, 'synthetic');
  assert.equal(report.measured_hardware, false);
});

test('unknown, duplicate, missing and unsupported external parameters never appear as calibrated', t => {
  for (const edit of [
    x => x.source.cpu = 'measured', x => x.source.control = 'fitted', x => x.source.measured_hardware = true,
    x => x.hardware.cost.profile = 'other', x => x.cost_profile.source = 'fitted',
    x => x.cost_profile.axi_cycles_per_byte_ppm = 0, x => x.cost_profile.ops[0].scale_ppm = 100000001,
    x => x.cost_profile.ops[0].extra_cycles = -1, x => x.cost_profile.ops[0].fmt = 3,
    x => x.cost_profile.ops[0].op = 19, x => x.cost_profile.ops.push(x.cost_profile.ops[1]),
    x => x.cost_defaults.ops.pop(), x => x.cost_defaults.scale_ppm++,
    x => x.cost_defaults.ops.push({ op: 33, fmt: 2 }), x => delete x.cost_defaults,
    x => delete x.cost_profile, x => delete x.hardware.cost,
  ]) {
    const f = costFixture(t);
    edit(f.manifest);
    assert.throws(() => loadSimulation(f.write()), /cost|source/);
  }
});
