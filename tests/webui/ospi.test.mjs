import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, writeFileSync } from 'node:fs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';
import { eligibleBaseline } from '../../apps/manager/cubemx-runner.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { ospiFixture } from './ospi-fixture.mjs';

test('OSPI stores separate standalone resource and M7 test images with no physical protocol', t => {
  for (const path of [ospiFixture(t).directory, process.env.SIANT_WEBUI_OSPI].filter(Boolean)) {
    const data = loadCubeReport(path);
    assert.deepEqual(data, loadCubeReport(path + '/resource-boot.json'));
    assert.equal(data.kind, 'cubemx-ospi-bind');
    assert.deepEqual(data.reports.map(r => r.settings.rx_stream), [0, 2]);
    assert.equal(data.physical_protocol, null);
    assert.equal(data.measured_bandwidth, null);
    assert.equal(data.external_access, false);
    assert.equal(data.hardware_verified, false);
    assert.equal(data.deployable, false);
    for (const r of data.reports) {
      const single = path + '/ospi-rx' + r.settings.rx_stream;
      const { binding, ...resources } = r;
      assert.deepEqual(resources, loadCubeReport(single));
      assert.deepEqual(resources, loadCubeReport(single + '/ospi-resources.json'));
      assert.equal(eligibleBaseline(r), false);
      assert.equal(eligibleBaseline(resources), false);
      assert.equal(r.pin_table.length, 10);
      assert.equal(r.pin_table[0].signal, 'OCTOSPIM_P1_IO0');
      assert.equal(r.bus_hz, 65000000);
      assert.equal(r.mdma_request, 22);
      assert.equal(r.command_runtime_linked, false);
      assert.notEqual(binding.bin_sha256, r.resource_build.bin_sha256);
      assert.equal(binding.cpu_model_verified, true);
      assert.equal(binding.double_probe, 'vcvt.f64.f32');
      assert.equal(binding.repeat_matched, true);
      assert.equal(binding.resource_digest_bound, true);
      assert.equal(binding.dtcm_free_after_stack_heap, 7168);
      assert.equal(Object.keys(binding.rejected).length, 6);
    }
    assert.throws(() => createManager({ cubeReport: path, cubeRunner() {} }), /完整链接摘要/);
  }
});

test('OSPI legacy associations lack a raw resource digest and repeated-run proof', t => {
  for (const path of [ospiFixture(t, false).directory, process.env.SIANT_WEBUI_OSPI_LEGACY].filter(Boolean)) {
    for (const item of loadCubeReport(path).reports) {
      assert.equal(item.binding.resource_digest_bound, false);
      assert.equal(item.binding.repeat_matched, false);
      assert.equal(item.binding.double_probe, null);
      assert.equal(eligibleBaseline(item), false);
    }
  }
  const incomplete = ospiFixture(t, false);
  incomplete.boot.repeat_matched = true;
  assert.throws(() => loadCubeReport(incomplete.write()), /ospi.double_probe/);
});

test('OSPI rejects conflicts, mismatched signatures, corrupted negative tests and mixed archives', t => {
  for (const change of [
    r => r.controller = 'OCTOSPI2', r => r.bus_hz++, r => r.mdma_channel++, r => r.mdma_irq = true,
    r => r.physical_protocol = 'unknown', r => r.measured_bandwidth = 1, r => r.command_runtime_linked = true,
    r => r.hal_timebase.source_complete = false, r => r.command_resources.dma.rx.stream++,
    r => r.pins.PD11.blocked_by = 'UART', r => r.pins.PE8.package_pin++, r => r.pins.PG6.af--,
    r => r.build.irq_vectors.IRQ_11 = 'Default_Handler', r => r.build.bin_bytes++,
  ]) {
    const f = ospiFixture(t);
    change(f.resources[0]);
    assert.throws(() => loadCubeReport(f.write() + '/ospi-rx0'), /ospi\./);
  }
  for (const change of [
    b => b.cpu_model = 'Cortex-M33', b => b.cpu_model_verified = false, b => b.external_access = true,
    b => b.hardware_verified = true, b => b.repeat_matched = false, b => delete b.double_probe,
    b => b.images[1].rx_stream = 0, b => delete b.images[0].resource_report_sha256,
    b => b.images[0].board_ioc_sha256 = b.images[1].board_ioc_sha256,
    b => b.images[0].boot.sha256 = b.images[1].boot.sha256, b => b.images[1].boot.cpu_model = 0,
    b => b.images[1].probe.external_access = true, b => b.images[1].probe.rejected.fifo++,
    b => b.images[1].probe.checked.pads--, b => b.images[1].probe.boot_ram.result_bits[1]++,
    b => b.images[0].build.runtime.dtcm_free_after_stack_heap++,
  ]) {
    const f = ospiFixture(t);
    change(f.boot);
    assert.throws(() => loadCubeReport(f.write()), /Linux CubeMX/);
  }
  const f = ospiFixture(t);
  appendFileSync(f.directory + '/ospi-rx0/ospi-resources.json', '\n');
  assert.throws(() => loadCubeReport(f.directory), /ospi.binding/);
  writeFileSync(f.directory + '/runtime_boot.json', '{}');
  assert.throws(() => loadCubeReport(f.directory), /report_type/);
});

test('OSPI HTTP snapshot has no private generator log, path or operations', async t => {
  const f = ospiFixture(t);
  const service = createManager({ tickMs: 0, cubeReport: f.directory });
  const base = await service.start(0);
  t.after(() => service.stop());
  const url = base + '/api/v1/firmware/cubemx-report';
  writeFileSync(f.directory + '/resource-boot.json', 'invalid');
  const data = await (await fetch(url)).json();
  assert.equal(data.reports.length, 2);
  assert.equal(data.mode, 'mock');
  assert.doesNotMatch(JSON.stringify(data), /private|import_details|generator_log/);
  assert.equal((await fetch(url + '?path=elsewhere')).status, 400);
  assert.equal((await fetch(url, { method: 'POST', headers: { Origin: base } })).status, 404);
  assert.equal((await fetch(url + '/resource-boot.json')).status, 404);
  assert.equal(service.cluster.cursor, 0n);
});
