import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, symlinkSync, truncateSync, unlinkSync } from 'node:fs';
import { calibrationFixture, observationFixture } from './calibration-fixture.mjs';
import { fixture } from './report-fixture.mjs';
import { linkAmbiguity } from '../../apps/manager/calibration-links.mjs';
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
    for (const [key, count, ns] of [['data', 9766, '7020'], ['ddr', 244140, '1184'], ['control', 39063, '3860']]) {
      assert.deepEqual(report.groups.find(g => g.key === key).link_ambiguity,
        { status: 'exact', bytes: 256, change: 0, count, min_ns: ns, max_ns: ns });
    }
    assert.equal(report.groups.find(g => g.key === 'axi').holdout.mae, 1.5);
  }
  for (const suffix of ['?path=x', '/samples.csv', '/runs/dispatch', '/profile.json', '/calibration.json']) {
    assert.ok((await fetch(url + suffix)).status >= 400);
  }
  assert.ok((await fetch(url, { method: 'POST' })).status >= 400);
  assert.equal(manager.router.adapter.history.length, 0);
});

test('calibration binds original observations by ID and compares unredacted conditions before display', t => {
  for (const measured of [false, true]) {
    const { directory, path, input, save } = observationFixture(t, measured);
    const legacy = loadSimulation(directory);
    assert.equal(legacy.observations_verified, false);
    const report = loadSimulation(directory + '/calibration.json', path);
    assert.deepEqual(report, { ...legacy, observations_verified: true });
    assert.equal(report.measured_hardware, false);
    assert.equal(report.observations_measured, measured);
    assert.equal(report.conditions.compiler, null);
    assert.doesNotMatch(JSON.stringify(report), /original-only|private|provenance|arithmetic_base_cycles|"s21"/);
    appendFileSync(path, '\n');
    assert.throws(() => loadSimulation(directory, path), /observations.sha256/);
    truncateSync(path, 8 * 1024 * 1024 + 1);
    assert.throws(() => loadSimulation(directory, path), /8 MiB/);
    save(JSON.stringify(input, null, 2) + '\n');
    assert.equal(loadSimulation(directory, path).observations_verified, true);
    unlinkSync(path);
    assert.throws(() => loadSimulation(directory, path), /--calibration-observations/);
    assert.equal(loadSimulation(directory).observations_verified, false);
  }
});

test('calibration rejects rebound original digests with differing metadata, labels or sample columns', t => {
  const { directory, path, input, save } = observationFixture(t);
  const record = (doc, group) => doc.samples.find(r => r.group === group);
  for (const change of [
    d => d.schema_version = 2, d => d.kind = 'raw', d => d.id = 'wrong', d => d.source = 'measured',
    d => d.measured_hardware = true, d => delete d.provenance, d => d.provenance += '-other',
    d => d.extra = true, d => d.conditions.clock_hz++, d => d.conditions.board = 'unknown',
    d => d.conditions.compiler = '/private/other', d => delete d.conditions.cache,
    d => d.conditions.firmware = 'other', d => d.conditions.extra = 'synthetic',
    d => d.samples.pop(), d => d.samples.push({ ...d.samples[0], id: 'extra' }),
    d => d.samples[0].id = d.samples[1].id, d => d.samples[0].id = 'other',
    d => d.samples[0].unit = 'cycles', d => d.samples[0].group = 'ddr',
    d => d.samples[0].split = 'train', d => d.samples[0].observed++,
    d => record(d, 'dispatch').count++, d => record(d, 'dispatch').count = true,
    d => record(d, 'axi').bytes = '4', d => delete record(d, 'dtcm').bytes,
    d => record(d, 'data').change = 0, d => record(d, 'data').count = null,
    d => record(d, 'op-33-2').arithmetic_base_cycles++, d => record(d, 'op-33-2').axi_bytes++,
    d => delete record(d, 'op-33-2').dtcm_bytes, d => d.samples[0].predicted = 73,
  ]) {
    const doc = structuredClone(input);
    change(doc);
    save(JSON.stringify(doc));
    assert.throws(() => loadSimulation(directory, path), /observations\./, change.toString());
  }
  for (const text of [
    JSON.stringify(input).replace('"observed":71', '"observed":71.0'),
    JSON.stringify(input).replace('"clock_hz":520000000', '"clock_hz":52e7'),
    JSON.stringify(input).replace('"count":1', '"count":1,"count":1'),
  ]) {
    save(text);
    assert.throws(() => loadSimulation(directory, path), /原始观测 JSON/);
  }
});

test('calibration observations pair only with a fit and fail before opening the journal', t => {
  const { directory, path } = observationFixture(t);
  const journal = () => assert.fail('invalid inputs must not open a database');
  for (const simulation of [undefined, fixture(t).directory, directory + '/comparison.json']) {
    assert.throws(() => createManager({ simulation, calibrationObservations: path, journal }),
      /--calibration-observations.*--simulation/);
  }
  for (const calibrationObservations of ['', directory, directory + '/missing.json']) {
    assert.throws(() => createManager({ simulation: directory, calibrationObservations, journal }),
      /--calibration-observations/);
  }
  appendFileSync(path, '\n');
  assert.throws(() => createManager({ simulation: directory, calibrationObservations: path, journal }),
    /observations.sha256/);
});

test('calibration serves only the startup verdict after the original is removed', async t => {
  const { directory, path } = observationFixture(t);
  const manager = createManager({ tickMs: 0, simulation: directory, calibrationObservations: path });
  t.after(() => manager.stop());
  unlinkSync(path);
  const url = await manager.start(0) + '/api/v1/simulation';
  const report = await (await fetch(url)).json();
  assert.equal(report.observations_verified, true);
  assert.equal(report.measured_hardware, false);
  assert.equal((await fetch(url + '/original-only.json')).status, 404);
  assert.doesNotMatch(JSON.stringify(report), /original-only|private|provenance|arithmetic_base_cycles|"s21"/);
});

function training(sizes, bandwidth, setup = 0, turn = 0) {
  return [0, 1].flatMap(change => sizes.map(bytes => ({
    bytes, change, observed: setup + change * turn + Math.ceil(bytes * 1e9 / bandwidth),
  })));
}

test('calibration counts all exact integer rates and evaluates the same holdout without selecting on it', () => {
  for (const [rate, sizes, count, min, max] of [
    [64000000, [32,64,2048,4095], 1376, 1025995, 1026026],
    [52000000, [32,64,4095,8192], 153, 1262305, 1262308],
    [16250000, [32,64,4095,4097], 5, 4034984, 4034985],
  ]) {
    const train = training(sizes, rate, 2000, 500);
    for (const change of [0, 1]) {
      const bytes = 65536;
      const expected = { bytes, change, count, status: 'exact',
        min_ns: String(min + 500 * change), max_ns: String(max + 500 * change) };
      assert.deepEqual(linkAmbiguity(train, { bytes, change, observed: 1 }), expected);
      assert.deepEqual(linkAmbiguity([...train, ...train].reverse(), { bytes, change, observed: 1e13 }), expected);
    }
  }
});

test('calibration distinguishes narrow spans, missing directions, noise and offsets outside uint32', () => {
  const point = { bytes: 7, change: 0 };
  const check = (rows, status, count) => assert.deepEqual(linkAmbiguity(rows, point),
    { ...point, status, count, min_ns: null, max_ns: null });
  const rows = training([1,2], 4e9);
  check(training([8,15], 1e8), 'incomplete', null);
  check(rows.slice(0, 3), 'incomplete', null);
  check(training([1,2,3], 1e8).slice(0, 3), 'incomplete', null);
  check([...rows, { ...rows[0], observed: 2 }], 'no_exact', 0);
  check(training([1,2], 4e9, 1, -1), 'no_exact', 0);
  check(training([1,2], 4e9, 2**32, 0), 'no_exact', 0);
  check(training([1,2], 4e9, 0, 2**32), 'no_exact', 0);
});

test('calibration preserves a unique slow rate, exact large endpoints, and disjoint offset counts', () => {
  const limit = 0xffffffff;
  const bytes = 2**28;
  const ns = String(BigInt(bytes) * 1000000000n + 2n * BigInt(limit));
  assert.deepEqual(linkAmbiguity(training([1,2], 1, limit, limit), { bytes, change: 1 }),
    { bytes, change: 1, status: 'exact', count: 1, min_ns: ns, max_ns: ns });
  // Both lengths take 1 ns for every rate between 2e9 and uint32 max.
  assert.deepEqual(linkAmbiguity(training([1,2], 4e9), { bytes: 3, change: 0 }),
    { bytes: 3, change: 0, status: 'exact', count: 2294967296, min_ns: '1', max_ns: '2' });
  // Here the continuous intercept is negative, while an integer zero is feasible.
  assert.deepEqual(linkAmbiguity(training([2,5], 2e9), { bytes: 10, change: 1 }),
    { bytes: 10, change: 1, status: 'exact', count: 500000000, min_ns: '5', max_ns: '5' });
});

test('calibration accepts 12000 rows and 512 repeated training receipts without counting duplicates as rates', t => {
  const f = calibrationFixture(t);
  const group = f.report.groups.find(g => g.key === 'data');
  for (const [split, count] of [['train', 512], ['holdout', 12000 - 512 - 16]]) {
    const row = f.lines.find(line => line.includes(',data,' + split + ','));
    while (group[split].count < count) {
      f.lines.push('repeat-' + f.lines.length + row.slice(row.indexOf(',')));
      group[split].count++;
    }
  }
  const report = loadSimulation(f.write());
  assert.equal(report.counts.total, 12000);
  assert.ok(report.groups.filter(g => g.unit === 'cycles').every(g => !Object.hasOwn(g, 'link_ambiguity')));
  assert.deepEqual(report.groups.at(-1).link_ambiguity,
    { bytes: 5, change: 1, status: 'exact', count: 5003127, min_ns: '72', max_ns: '74' });
});
