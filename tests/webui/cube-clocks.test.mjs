import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, linkSync, readFileSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { createManager } from '../../apps/manager/server.mjs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';
import { hash } from './cubemx-fixture.mjs';
import { clockFixture } from './cube-suite-fixture.mjs';

const fileHash = path => hash(readFileSync(path));

test('H723 clocks bind 8 declared images and 2 distinct temporary OSPI BINs to the exact suite', t => {
  const f = clockFixture(t);
  const pairs = [[f.directory, f.file]];
  for (const suffix of ['', '_ALT']) {
    const file = process.env['SIANT_WEBUI_CLOCKS' + suffix];
    if (file) pairs.push([process.env['SIANT_WEBUI_SUITE' + suffix], file]);
  }
  for (const [root, file] of pairs) {
    const suite = loadCubeReport(root, file);
    const { clocks: c, ...rest } = suite;
    assert.deepEqual(rest, loadCubeReport(root));
    assert.deepEqual(suite, loadCubeReport(root + '/acceptance.json', file));
    assert.equal(c.acceptance_sha256, fileHash(root + '/acceptance.json'));
    assert.equal(c.report_sha256, fileHash(file));
    assert.equal(c.reader_sha256, JSON.parse(readFileSync(file)).reader.sha256);
    assert.equal(c.wheel_sha256, suite.wheel_sha256);
    assert.equal(c.scope, 'synthetic_mmio');
    assert.equal(c.hardware_verified, false);
    assert.equal(c.measured_hz, null);
    assert.equal(c.nominal.sysclk_hz, 520000000);
    assert.equal(c.nominal.ahb_hz, 260000000);
    assert.equal(c.nominal.uart_hz, 120000000);
    assert.equal(c.nominal.actual_baud, 3000000);
    assert.equal(c.nominal.flash_latency, 3);
    assert.equal(c.nominal.flash_wrhighfreq, 3);
    assert.equal(Object.keys(c.st_readback).length, 9);
    for (const [key, value] of Object.entries(c.st_readback)) assert.equal(c.nominal[key], value);
    assert.equal(c.images.length, 10);
    assert.equal(new Set(c.images.map(row => row.bin_sha256)).size, 10);
    assert.equal(c.images.filter(row => row.project !== null).length, 8);
    assert.equal(c.images.filter(row => row.inherited_test.timing_valid).length, 6);
    for (const row of c.images) {
      const [group, stream] = row.name.split('-');
      const project = suite.groups[group === 'bind' ? 'ospi' : group][stream === 'rx0' ? 0 : 1];
      const image = group === 'bind' ? project.binding : project.board_build ?? project.command ?? project.resource_build;
      assert.equal(row.bin_sha256, image.bin_sha256);
      assert.equal(row.project === null, group === 'bind');
      assert.equal(row.flash_acr_after, 0x33);
      assert.equal(row.flash_acr_at_switch, 0x37);
      assert.equal(row.inherited_test.initial, 7);
      assert.equal(row.inherited_test.after, row.endpoint === 'main_loop' ? 0x03 : 0x33);
      if (['ospi','bind'].includes(group)) assert.equal(row.octospi.nominal_hz, 65000000);
      else assert.equal(row.octospi, null);
    }
    for (const [peer] of pairs) {
      if (fileHash(peer + '/acceptance.json') !== c.acceptance_sha256) {
        assert.throws(() => loadCubeReport(peer, file), /时钟复核/);
      }
    }
  }
  appendFileSync(f.directory + '/acceptance.json', '\n');
  assert.throws(() => loadCubeReport(f.directory, f.file), /时钟复核/);
  f.clocks.acceptance_sha256 = fileHash(f.directory + '/acceptance.json');
  assert.equal(loadCubeReport(f.directory, f.saveClocks()).clocks.images.length, 10);
});

test('H723 clocks reject altered provenance, telemetry, identity, timing branches and extra claims', t => {
  const f = clockFixture(t);
  const original = f.clocks;
  for (const change of [
    c => c.kind = 'other', c => c.schema_version = 2, c => delete c.hardware_verified,
    c => c.hardware_verified = true, c => c.flashed = true, c => c.deployable = true,
    c => c.external_access = true, c => c.measured_hz = 520000000, c => c.measured_bandwidth = 1,
    c => c.scope = 'physical', c => c.repeat_matched = false, c => c.cpu_model = 'Cortex-M33',
    c => delete c.double_probe, c => c.assumed_hse_hz++, c => c.flash_acr_reset = 7,
    c => c.wheel_sha256 = hash('other'), c => c.acceptance_sha256 = hash('other'),
    c => c.reader.sha256 = hash('other'), c => c.reader.sections['.bss'].bytes--,
    c => c.reader.inputs['../../bad'] = hash('other'), c => c.fixtures['hal_model.py'] = hash('other'),
    c => delete c.fixtures['h723_clock.py'], c => c.images.pop(), c => c.images.push(c.images[0]),
    c => c.images[1] = c.images[0], (c, b, r) => b.bin_sha256 = r.bin_sha256,
    (c, b, r, o, temp) => temp.bin_sha256 = o.bin_sha256, (c, b, r, o, temp) => temp.project = o.project,
    (c, b) => b.project = '../escape', (c, b) => b.endpoint = 'board_receive',
    (c, b) => b.cpu_model = 0, (c, b) => b.nominal.apb3_hz++, (c, b) => b.nominal.actual_baud--,
    (c, b) => b.st_readback.uart_hz++, (c, b) => delete b.st_readback.axi_hz,
    (c, b) => b.nominal.cpu_hz = b.st_readback.cpu_hz = 550000000,
    (c, b) => b.registers.RCC_PLLCKSELR ^= 1, (c, b) => b.registers.SYST_RVR++,
    (c, b) => b.systick_irq_increment = 0, (c, b) => b.nominal.flash_wrhighfreq = 0,
    (c, b) => b.registers.FLASH_ACR = 3, (c, b) => b.flash_acr_at_switch = 51,
    (c, b, r) => b.inherited_test = r.inherited_test, (c, b, r) => r.inherited_test.at_switch = 7,
    (c, b, r) => r.inherited_test.after = 3, (c, b, r, o) => o.inherited_test.timing_valid = true,
    (c, b, r, o) => b.octospi = o.octospi, (c, b, r, o) => o.octospi = null,
    (c, b, r, o) => o.octospi.registers.MDMA_C0TBR++, (c, b, r, o) => o.octospi.nominal_hz++,
    (c, b, r, o, temp) => temp.octospi.divisor = 2, (c, b, r, o, temp) => temp.measured_hz = 65000000,
  ]) {
    const c = structuredClone(original);
    const row = id => c.images.find(i => i.name === id);
    change(c, row('boards-rx0'), row('ram-rx2'), row('ospi-rx2'), row('bind-rx2'));
    writeFileSync(f.file, JSON.stringify(c));
    assert.throws(() => loadCubeReport(f.directory, f.file), /时钟复核/, String(change));
  }
});

test('H723 clocks reject inconsistent source declarations even if updated report digests agree', t => {
  const f = clockFixture(t);
  const id = 'boards/hal-tick-rx2';
  const path = f.directory + '/' + id + '/board-report.json';
  const board = JSON.parse(readFileSync(path));
  board.clock.apb_hz++;
  writeFileSync(path, JSON.stringify(board));
  f.acceptance.projects[id].report_sha256 = fileHash(path);
  f.write();
  f.clocks.acceptance_sha256 = fileHash(f.directory + '/acceptance.json');
  assert.throws(() => loadCubeReport(f.directory, f.saveClocks()), /declaration/);
});

test('H723 clocks are opt-in, local, bounded and unavailable on individual reports or duplicate JSON keys', t => {
  const f = clockFixture(t);
  assert.throws(() => createManager({ cubeClocks: f.file }), /Linux CubeMX/);
  assert.throws(() => loadCubeReport(f.directory + '/commands', f.file), /Linux CubeMX/);
  assert.throws(() => loadCubeReport(f.directory + '/commands/runtime_boot.json', f.file), /Linux CubeMX/);
  const link = f.file + '.alias.json';
  for (const path of ['', f.file + '.missing.json', link, f.directory]) {
    assert.throws(() => loadCubeReport(f.directory, path), /Linux CubeMX/);
  }
  symlinkSync(f.file, link);
  assert.throws(() => loadCubeReport(f.directory, link), /Linux CubeMX/);
  unlinkSync(link);
  linkSync(f.file, link);
  assert.throws(() => loadCubeReport(f.directory, f.file), /Linux CubeMX/);
  unlinkSync(link);
  for (const bad of ['{', Buffer.from([255]), '{"scope":"other",' + JSON.stringify(f.clocks).slice(1),
    JSON.stringify(f.clocks) + ' '.repeat(65536)]) {
    writeFileSync(f.file, bad);
    assert.throws(() => loadCubeReport(f.directory, f.file), /Linux CubeMX/);
  }
  assert.equal(loadCubeReport(f.directory).clocks, undefined);
});

test('H723 clocks HTTP exposes a frozen summary only, no paths, commands or extra router operations', async t => {
  const f = clockFixture(t);
  const service = createManager({ cubeReport: f.directory, cubeClocks: f.file, tickMs: 0 });
  const base = await service.start(0);
  t.after(() => service.stop());
  const url = base + '/api/v1/firmware/cubemx-report';
  const digest = fileHash(f.file);
  unlinkSync(f.file);
  const data = await (await fetch(url)).json();
  assert.equal(data.mode, 'mock');
  assert.equal(data.clocks.report_sha256, digest);
  assert.equal(data.clocks.images.length, 10);
  assert.doesNotMatch(JSON.stringify(data), /reader\.elf|registers|fixtures|\.py|\.c"|board-clocks\.json|\/private\//);
  assert.equal((await fetch(url + '?clocks=other')).status, 400);
  assert.equal((await fetch(url + '/board-clocks.json')).status, 404);
  assert.equal((await (await fetch(base + '/api/v1/firmware/cubemx-rebuild')).json()).enabled, false);
  assert.equal(service.router.adapter.history.length, 0);
});
