import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, symlinkSync, unlinkSync } from 'node:fs';
import { calibrationFixture } from './calibration-fixture.mjs';
import { loadSimulation } from '../../apps/manager/simulation.mjs';
import { createManager } from '../../apps/manager/server.mjs';

test('calibration independently predicts samples and recomputes holdout metrics without publishing raw inputs', t => {
  for (const measured of [false, true]) {
    const f = calibrationFixture(t, measured);
    const report = loadSimulation(f.directory + '/calibration.json');
    assert.equal(report.kind, 'calibration');
    assert.equal(report.measured_hardware, false);
    assert.equal(report.observations_measured, measured);
    assert.equal(report.cost_profile.source, measured ? 'fitted' : 'synthetic');
    assert.equal(report.observations_verified, false);
    assert.equal(report.samples_verified, true);
    assert.equal(report.cost_defaults.ops.length, 21);
    assert.deepEqual(report.counts, { total: 21, train: 16, holdout: 5 });
    assert.deepEqual(report.groups.at(-1).worst_holdout, { observed: 71, predicted: 73, error: 2 });
    assert.equal(report.conditions.compiler, null);
    assert.doesNotMatch(JSON.stringify(report), /private|provenance|\.csv|arithmetic_base_cycles/);
  }
});

test('calibration rejects changed artifacts even when CSV or CPU digests are recomputed', t => {
  for (const change of [
    f => f.report.profile_sha256 = '0'.repeat(64),
    f => f.report.samples_sha256 = '0'.repeat(64),
    f => f.report.observations_sha256 = '',
    f => f.report.source = 'measured',
    f => f.profile.source = 'fitted',
    f => f.profile.id = 'other',
    f => f.profile.provenance = 'changed',
    f => f.report.conditions.clock_hz = 551000000,
    f => f.report.groups[0].unit = 'ns',
    f => f.report.groups[0].key = 'axi',
    f => f.report.groups[1].holdout.mape *= 100,
    f => f.report.groups[0].holdout.bias *= -1,
    f => f.report.groups[2].train.count++,
    f => f.lines[1] = f.lines[1].replace('2,2,0,1,', '2,3,1,1,'),
    f => f.lines[4] = f.lines[4].replace('6,8,2,4,', '4,6,2,3,'),
    f => f.lines[5] = f.lines[5].replace('s5,', 's4,'),
    f => f.lines[7] += ',',
    f => f.lines[1] = f.lines[1].replace('train', 'holdout'),
    f => f.report.links.data.bandwidth_Bps--,
    f => f.profile.ops[0].scale_ppm *= 3,
    f => f.lines.push('malformed'),
    f => f.lines.pop(),
    f => f.lines[0] += ',untrusted',
  ]) {
    const f = calibrationFixture(t);
    change(f);
    assert.throws(() => loadSimulation(f.write()), /仿真结果无效/, change.toString());
  }
  const measured = calibrationFixture(t, true);
  measured.report.conditions.firmware = 'unbound';
  assert.throws(() => loadSimulation(measured.write()), /conditions/);
});

test('calibration requires all fixed, bounded files and rejects symbolic links', t => {
  for (const file of ['profile.json', 'calibration.json', 'samples.csv']) {
    const { directory } = calibrationFixture(t);
    const name = directory + '/' + file;
    appendFileSync(name, Buffer.alloc(4194304));
    assert.throws(() => loadSimulation(directory), /大小/);
    unlinkSync(name);
    assert.throws(() => loadSimulation(directory));
    symlinkSync('profile.json', name);
    assert.throws(() => loadSimulation(directory));
  }
});

test('calibration uses a fixed archive and serves no input paths, row queries or commands', async t => {
  const path = process.env.SIANT_WEBUI_CALIBRATION;
  const manager = createManager({ tickMs: 0, simulation: path || calibrationFixture(t).directory });
  t.after(() => manager.stop());
  const base = await manager.start(0);
  const url = base + '/api/v1/simulation';
  const report = await (await fetch(url)).json();
  assert.equal(report.kind, 'calibration');
  assert.equal(report.source, 'siant-fit');
  assert.equal(report.sample_source, 'synthetic');
  assert.equal(report.measured_hardware, false);
  if (path) {
    assert.equal(report.groups.length, 9);
    assert.deepEqual(report.counts, { train: 47, holdout: 27, total: 74 });
    assert.equal(report.cost_defaults.ops.length, 19);
    assert.equal(report.groups.find(g => g.key === 'control').holdout.bias, -2);
    assert.equal(report.groups.find(g => g.key === 'axi').holdout.mae, 1.5);
  }
  for (const suffix of ['?path=x', '/samples.csv', '/runs/dispatch', '/profile.json', '/calibration.json']) {
    assert.ok((await fetch(url + suffix)).status >= 400);
  }
  assert.ok((await fetch(url, { method: 'POST' })).status >= 400);
  assert.equal(manager.router.adapter.history.length, 0);
});
