import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, readFileSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { cubeFixture, cubeBundle, hash } from './cubemx-fixture.mjs';

test('Linux CubeMX evidence and linked-only command builds stay separate from boot and physical runs', t => {
  const f = cubeFixture(t);
  for (const target of [f.directory, process.env.SIANT_WEBUI_CUBE].filter(Boolean)) {
    const r = loadCubeReport(target + '/cubemx-evidence.json');
    assert.equal(r.generator_verified, true);
    assert.equal(r.command.status, 'linked_only');
    assert.equal(r.command.flashed, false);
    assert.equal(r.hardware_verified, false);
    assert.equal(r.deployable, false);
    assert.equal(r.boot, undefined);
    assert.equal(r.data_candidates.physical_protocol, null);
    assert.ok(r.data_candidates.pin_options.some(pin => pin.blocked === 'analog'));
    assert.equal(r.command_sha256, hash(readFileSync(target + '/command-report.json')));
    assert.equal(r.evidence_sha256, hash(readFileSync(target + '/cubemx-evidence.json')));
    assert.doesNotMatch(JSON.stringify(r), /private|\.ioc|SiANT_H723ZE|\/home\/|\.json/);
  }
  const file = f.directory + '/command-report.json';
  delete f.command.cubemx_evidence_sha256;
  writeFileSync(file, JSON.stringify(f.command));
  assert.deepEqual(loadCubeReport(f.directory).command, { status: 'unbound' });
  unlinkSync(file);
  const time = f.evidence.hal_timebase;
  time.source_complete = time.source_checks.vector_slot_15 = false;
  time.status = 'incomplete';
  writeFileSync(f.directory + '/cubemx-evidence.json', JSON.stringify(f.evidence));
  const report = loadCubeReport(f.directory);
  assert.equal(report.command, undefined);
  assert.equal(report.source_complete, false);
  assert.deepEqual(report.missing, ['vector_slot_15']);
});

test('CubeMX report rejects input, resource, source, address, IRQ and hash mismatches', t => {
  for (const change of [
    e => e.hardware_verified = true, e => e.deployable = true, e => e.generator_verified = false,
    e => e.clock.uart_hz++, e => e.settings.rx_stream++, e => e.settings.tx_pin = ['PD8'],
    e => e.pin_table.PD8.selected = false, e => e.ioc.sha256 = '0'.repeat(64),
    e => e.hal_timebase.source_checks.vector_slot_15 = false,
    e => e.data_candidates.physical_protocol = 'configured', e => e.data_candidates.reserved = true,
    e => e.data_candidates.pin_options[0].signal = '/private/file',
    (_, c) => c.rx_stream = 2, (_, c) => c.flashed = true, (_, c) => c.ops.push('GEMV'),
    (_, c) => c.build.runtime.build_id = '0'.repeat(64), (_, c) => c.build.runtime.command_entry = 0,
    (_, c) => c.build.irq_vectors.IRQ_11 = 'Default_Handler', (_, c) => c.build.core_vectors[15] = 'Default_Handler',
    (_, c) => c.source_timebase.status = 'incomplete',
  ]) {
    const f = cubeFixture(t);
    change(f.evidence, f.command);
    assert.throws(() => loadCubeReport(f.write()), /Linux CubeMX/);
  }
  const f = cubeFixture(t);
  appendFileSync(f.directory + '/cubemx-evidence.json', '\n');
  assert.throws(() => loadCubeReport(f.directory), /command.binding/);
  unlinkSync(f.directory + '/command-report.json');
  symlinkSync('cubemx-evidence.json', f.directory + '/command-report.json');
  assert.throws(() => loadCubeReport(f.directory), /Linux CubeMX/);
});

test('CubeMX aggregate binds RX0 and RX2 boot evidence to individual command reports and image digests', t => {
  const f = cubeBundle(t);
  for (const target of [f.directory, process.env.SIANT_WEBUI_CUBES].filter(Boolean)) {
    const data = loadCubeReport(target + '/runtime_boot.json');
    assert.deepEqual(data.reports.map(r => r.settings.rx_stream), [0,2]);
    assert.ok(data.reports.every(r => r.boot.scope === 'synthetic_mmio' && r.boot.self_test === 1 &&
      r.boot.frames === 87 && r.boot.ticks === 20 && r.boot.turns === 2 && !r.hardware_verified && !r.deployable));
    assert.ok(data.reports[0].boot.stream_faults.includes('overflow'));
    assert.ok(data.reports[1].boot.stream_faults.includes('tx_timeout'));
    assert.notEqual(data.reports[0].command.bin_sha256, data.reports[1].command.bin_sha256);
  }
  for (const edit of [
    b => b.hardware_verified = true, b => b.deployed = true, b => b.scope = 'hardware',
    b => b.images[0].name = 'rx2', b => b.images[1].self_test = 0,
    b => b.images[0].command_report_sha256 = b.images[1].command_report_sha256,
    b => b.images[1].sha256 = b.images[0].sha256, b => b.images[1].deployable = true,
    b => b.failures_checked.push('rx2_tx_timeout'), b => b.failures_checked.push('../../other'),
  ]) {
    const other = cubeBundle(t);
    edit(other.boot);
    assert.throws(() => loadCubeReport(other.write()), /runtime_boot/);
  }
});

test('CubeMX boot attributes M7 only when the probe and both image models agree', t => {
  for (const path of [cubeBundle(t).directory, process.env.SIANT_WEBUI_LEGACY].filter(Boolean)) {
    for (const item of loadCubeReport(path).reports) {
      assert.equal(item.boot.cpu_model_verified, false);
      assert.equal(item.boot.cpu_model, null);
    }
  }
  for (const path of [cubeBundle(t, true).directory, process.env.SIANT_WEBUI_M7].filter(Boolean)) {
    for (const item of loadCubeReport(path).reports) {
      assert.equal(item.boot.cpu_model_verified, true);
      assert.equal(item.boot.cpu_model, 'Cortex-M7');
      assert.equal(item.boot.double_probe, 'vcvt.f64.f32');
      assert.equal(item.hardware_verified, false);
    }
  }
  for (const change of [
    boot => delete boot.double_probe,
    boot => boot.cpu_model = 'Cortex-M33',
    boot => boot.cpu_model_verified = false,
    boot => boot.images[0].cpu_model = 11,
    boot => delete boot.images[1].cpu_model,
  ]) {
    const fixture = cubeBundle(t, true);
    change(fixture.boot);
    assert.throws(() => loadCubeReport(fixture.write()), /runtime_boot.cpu_model/);
  }
});

test('CubeMX legacy and aligned memory reports distinguish linker padding and reject inconsistent totals', t => {
  const f = cubeFixture(t);
  const b = f.command.build;
  Object.assign(b.runtime, { dtcm_data_bss_end: 0x20018f60, dtcm_heap_bytes: 512, dtcm_stack_bytes: 16384 });
  assert.equal(loadCubeReport(f.write()).command.alignment_checked, false);
  b.runtime.dtcm_padding_bytes = 12;
  assert.throws(() => loadCubeReport(f.write()), /alignment/);
  const path = process.env.SIANT_WEBUI_ALIGNMENT;
  if (path) {
    for (const r of loadCubeReport(path).reports) {
      assert.equal(r.command.alignment_checked, true);
      assert.equal(r.command.dtcm_padding_bytes, 12);
      assert.equal(r.command.flash_padding_bytes, 0);
      assert.equal(r.command.dtcm_free_after_stack_heap, 11936);
    }
  }
});

test('CubeMX RAM pre-UART boot requires paired model and operand checks and never enables rebuilding', t => {
  for (const path of [cubeBundle(t, true, true).directory, process.env.SIANT_WEBUI_RAM].filter(Boolean)) {
    for (const r of loadCubeReport(path).reports) {
      assert.equal(r.command.driver, 'h723ze-cubemx-hal-ram-v1');
      assert.equal(r.command.ram_boot_check, true);
      assert.equal(r.command.dtcm_free_after_stack_heap, 11424);
      assert.equal(r.command.dtcm_padding_bytes, 4);
      assert.equal(r.command.flash_padding_bytes, 4);
      assert.equal(r.boot.kind, 'cubemx-ram-boot');
      assert.equal(r.boot.self_test, 3);
      assert.deepEqual(r.boot.boot_ram.result_bits, [0x41100000,0x41200000]);
      assert.ok(r.boot.stream_faults.includes('ram_operand_corruption'));
      assert.equal(r.hardware_verified, false);
    }
    assert.throws(() => createManager({ cubeReport: path, cubeRunner() {} }), /完整链接摘要/);
  }
  for (const change of [
    b => b.images[1].self_test = 1,
    b => b.images[0].boot_ram.result_bits[0]++,
    b => b.images[0].boot_ram.received++,
    b => b.images[1].boot_ram.io_deferred = false,
    b => b.failures_checked.pop(),
  ]) {
    const f = cubeBundle(t, true, true);
    change(f.boot);
    assert.throws(() => loadCubeReport(f.write()), /runtime_boot/);
  }
  const legacy = cubeBundle(t, false, true);
  assert.throws(() => loadCubeReport(legacy.directory), /ram_model/);
  const other = cubeBundle(t, true);
  other.boot.images[1].boot_ram = {};
  assert.throws(() => loadCubeReport(other.write()), /runtime_boot.ram/);
});

test('CubeMX endpoint is an immutable startup snapshot without path, generator or probe commands', async t => {
  const f = cubeBundle(t);
  const service = createManager({ tickMs: 0, cubeReport: f.directory });
  const base = await service.start(0);
  t.after(() => service.stop());
  const url = base + '/api/v1/firmware/cubemx-report';
  writeFileSync(f.directory + '/runtime_boot.json', 'invalid');
  const data = await (await fetch(url)).json();
  assert.equal(data.reports.length, 2);
  assert.equal(data.mode, 'mock');
  assert.equal((await fetch(url + '?path=elsewhere')).status, 400);
  assert.equal((await fetch(url, { method: 'POST', headers: { Origin: base } })).status, 404);
  assert.equal((await fetch(url + '/runtime_boot.json')).status, 404);
  assert.equal(service.cluster.cursor, 0n);
  assert.deepEqual(loadCubeReport(), { available: false });
});
