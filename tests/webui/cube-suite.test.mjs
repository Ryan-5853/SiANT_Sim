import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, readFileSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { createManager } from '../../apps/manager/server.mjs';
import { loadCubeReport } from '../../apps/manager/cubemx-report.mjs';
import { eligibleBaseline } from '../../apps/manager/cubemx-runner.mjs';
import { hash } from './cubemx-fixture.mjs';
import { suiteFixture } from './cube-suite-fixture.mjs';

test('H723 suite binds 8 individual reports and 3 distinct CPU boot archives to the acceptance index', t => {
  for (const path of [suiteFixture(t).directory, process.env.SIANT_WEBUI_SUITE].filter(Boolean)) {
    const data = loadCubeReport(path);
    assert.deepEqual(data, loadCubeReport(path + '/acceptance.json'));
    assert.equal(data.acceptance_sha256, hash(readFileSync(path + '/acceptance.json')));
    assert.equal(data.kind, 'siant-h723-linux-lab');
    assert.equal(data.hardware_verified, false);
    assert.equal(data.measured_power, null);
    assert.equal(data.measured_bandwidth, null);
    assert.equal(data.external_access, false);
    assert.equal(data.deployable, false);
    assert.deepEqual(Object.keys(data.groups), ['boards','commands','ram','ospi']);
    for (const [group, reports] of Object.entries(data.groups)) {
      assert.deepEqual(reports.map(r => r.settings.rx_stream), [0,2]);
      for (const report of reports) {
        assert.equal(report.project.group, group);
        assert.equal(eligibleBaseline(report), group === 'commands');
        if (group === 'boards') {
          assert.equal(report.boot, undefined);
          assert.equal(report.command, undefined);
          assert.equal(report.board_build.flash_bytes, 16748);
        } else {
          assert.equal((report.boot ?? report.binding).report_sha256, data.boot_sha256[group]);
        }
      }
    }
    assert.equal(data.groups.commands[0].command.dtcm_free_after_stack_heap, 11936);
    assert.equal(data.groups.ram[1].command.dtcm_free_after_stack_heap, 11424);
    assert.equal(data.groups.ospi[0].resource_build.dtcm_free_after_stack_heap, undefined);
    assert.equal(data.groups.ospi[1].binding.dtcm_free_after_stack_heap, 7168);
    assert.doesNotMatch(JSON.stringify(data), /private|import_details|generator_log/);
  }
});

test('H723 suite rejects missing, injected, swapped or contradictory project and section evidence', t => {
  const f = suiteFixture(t), initial = structuredClone(f.acceptance);
  for (const change of [
    a => delete a.projects['boards/hal-tick-rx2'], a => a.projects['../unexpected'] = {},
    a => a.kind = 'other', a => a.flashed = true, a => a.hardware_verified = true, a => a.measured_power = 0,
    a => a.external_access = true, a => a.wheel_sha256 = hash('other'),
    a => a.boot_sha256.ram = a.boot_sha256.commands, a => a.matched_formats.pop(),
    (a, c, r) => c.report_sha256 = r.report_sha256,
    (a, c) => c.source_sha256 = hash('changed'), (a, c) => c.ioc_sha256 = hash('changed'),
    (a, c) => c.sha256['SiANT_H723ZE.bin'] = hash('changed'),
    (a, c) => c.memory.DTCMRAM.bytes++, (a, c) => c.sections['.data'].address++,
    (a, c) => c.sections['.dma_rx'].address++, (a, c) => c.dtcm_padding++,
    (a, c, r) => r.sections['.text'].address -= 4,
    (a, c, r) => r.dtcm_free++, (a, c, r) => r.boot_ram = false,
    a => a.projects['ospi/ospi-rx2'].dtcm_free = 7168,
    a => a.projects['boards/hal-tick-rx0'].source_sha256 = hash('different'),
  ]) {
    const x = structuredClone(initial);
    change(x, x.projects['commands/hal-command-rx0'], x.projects['ram/hal-ram-rx2']);
    writeFileSync(f.directory + '/acceptance.json', JSON.stringify(x));
    assert.throws(() => loadCubeReport(f.directory), /Linux CubeMX/);
  }
  for (const name of ['boards/hal-tick-rx0/board-report.json', 'ram/runtime_boot.json',
    'commands/runtime_boot.json', 'ospi/resource-boot.json', 'boards/hal-tick-rx0/cubemx-evidence.json']) {
    const path = f.directory + '/' + name;
    const saved = readFileSync(path);
    appendFileSync(path, '\n');
    assert.throws(() => loadCubeReport(f.write()), /Linux CubeMX/);
    writeFileSync(path, saved);
  }
  const file = f.directory + '/boards/hal-tick-rx2/cubemx-evidence.json';
  unlinkSync(file);
  symlinkSync(f.directory + '/commands/hal-command-rx2/cubemx-evidence.json', file);
  assert.throws(() => loadCubeReport(f.directory), /Linux CubeMX/);
});

test('H723 suite snapshot never exports raw logs or accepts a report path through HTTP', async t => {
  const f = suiteFixture(t);
  const service = createManager({ cubeReport: f.directory, tickMs: 0 });
  const base = await service.start(0);
  t.after(() => service.stop());
  const url = base + '/api/v1/firmware/cubemx-report';
  writeFileSync(f.directory + '/acceptance.json', '{}');
  const data = await (await fetch(url)).json();
  assert.equal(data.groups.ram.length, 2);
  assert.equal(data.mode, 'mock');
  assert.doesNotMatch(JSON.stringify(data), /private|generator_log|import_details/);
  assert.equal((await fetch(url + '?path=elsewhere')).status, 400);
  assert.equal((await fetch(url + '/acceptance.json')).status, 404);
  assert.equal((await (await fetch(base + '/api/v1/firmware/cubemx-rebuild')).json()).enabled, false);
  assert.equal(service.router.adapter.history.length, 0);
});
