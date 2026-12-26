import { basename, dirname } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { ospiBoot, ospiResource, readOSPIBundle, readOSPIResources } from './ospi-report.mjs';
import { acceptance, readSuite } from './cube-suite.mjs';
import { hasEntry, inChild, inDirectory, nonnegative, object, readJSON } from './report-files.mjs';

const sha = s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s);
const positive = n => nonnegative(n) && n > 0;
const bounded = (list, limit) => Array.isArray(list) && list.length <= limit;
const generated = 'cubemx-evidence.json';
const linked = 'command-report.json';
const usart = {
  PD8: 'USART3_TX', PB10: 'USART3_TX', PC10: 'USART3_TX',
  PD9: 'USART3_RX', PB11: 'USART3_RX', PC11: 'USART3_RX',
};
const fixed = { NRST: 'Reset', PA13: 'DEBUG_JTMS-SWDIO', PA14: 'DEBUG_JTCK-SWCLK', PH0: 'RCC_OSC_IN', PH1: 'RCC_OSC_OUT' };
const checks = ['generation_flag', 'handler_declared', 'handler_defined', 'increments_tick',
  'nvic_enabled', 'source_in_target', 'tick_priority', 'vector_slot_15'];
const ops = ['NOP','HALT','RESET','REPORT','COPY','FILL'];
const commandScope = report => report.hardware_verified === false && report.deployable === false;
function requireReport(valid, field) {
  if (!valid) throw new Error(`Linux CubeMX 离线报告不匹配（${field}）`);
}

function pinTable(report) {
  const table = report.pin_table;
  const { rx_pin, tx_pin } = report.settings;
  const used = new Set();
  return Object.entries({ ...fixed, ...usart }).map(([pin, signal]) => {
    const row = table?.[pin];
    const serial = pin in usart;
    requireReport(row?.signal === signal && positive(row.package_pin) && row.package_pin <= 144 &&
      !used.has(row.package_pin) && typeof row.selected === 'boolean' &&
      (!serial || (row.af === 'GPIO_AF7_USART3' && row.selected === [rx_pin, tx_pin].includes(pin))),
    'pin_table');
    used.add(row.package_pin);
    return { pin, signal, package_pin: row.package_pin, selected: row.selected, af: serial ? 7 : null };
  });
}

function candidates(data) {
  if (data == null) return null;
  requireReport(commandScope(data) && data.reserved === false && data.physical_protocol === null &&
    data.selected_controller === null && data.selected_io_manager_port === null && data.selected_mdma_channel === null &&
    data.clock?.measured_bandwidth === null && bounded(data.pin_options, 256), 'data_candidates');
  const options = [], seen = new Set();
  for (const row of data.pin_options) {
    requireReport(object(row) && ['P1','P2'].includes(row.port) && typeof row.signal === 'string' &&
      /^OCTOSPIM_P[12]_(?:IO[0-7]|DQS|N?CLK|NCS)$/.test(row.signal) &&
      row.signal.startsWith('OCTOSPIM_' + row.port + '_') && typeof row.pin === 'string' &&
      /^P[A-K](?:[0-9]|1[0-5])(?:_C)?$/.test(row.pin) &&
      positive(row.package_pin) && row.package_pin <= 144 && nonnegative(row.af) && row.af <= 15,
    'data_candidates.pin_options');
    const key = row.signal + '/' + row.pin;
    requireReport(!seen.has(key), 'data_candidates.duplicate');
    seen.add(key);
    const { port, signal, pin, package_pin, af } = row;
    const blocked = row.blocked_by == null ? null : row.blocked_by === 'analog_switch_unverified' ? 'analog' : 'occupied';
    options.push({ port, signal, pin, package_pin, af, blocked });
  }
  return { physical_protocol: null, reserved: false, pin_options: options };
}

function resources(report) {
  const { ioc, settings: s, clock, hal_timebase: time, native_differences: differences } = report;
  requireReport(report.ok === true && report.schema_version === 1 && commandScope(report) &&
    report.generator_verified === true && report.native_runtime_linked === false &&
    report.part === 'STM32H723ZET6' && report.package === 'LQFP144' &&
    typeof report.scope === 'string' && /^linux-cubemx-\d+\.\d+\.\d+-generated-resources$/.test(report.scope) &&
    typeof report.db === 'string' && /^DB\.\d+\.\d+\.\d+$/.test(report.db) &&
    typeof report.firmware_package === 'string' && /^STM32Cube FW_H7 V\d+\.\d+\.\d+$/.test(report.firmware_package),
  'identity');
  requireReport(ioc?.generator_verified === true && sha(ioc.sha256) && positive(ioc.bytes) &&
    ioc.bytes <= 131072 && report.sha256?.['SiANT_H723ZE/SiANT_H723ZE.ioc'] === ioc.sha256,
  'ioc.sha256');
  requireReport(object(s) && Object.keys(s).length === 7 && typeof s.rx_pin === 'string' &&
    typeof s.tx_pin === 'string' && usart[s.rx_pin] === 'USART3_RX' &&
    usart[s.tx_pin] === 'USART3_TX' && [s.rx_stream,s.tx_stream].every(n => nonnegative(n) && n <= 7) &&
    s.rx_stream !== s.tx_stream && ['PCLK1','PLL2_Q'].includes(s.uart_source) &&
    [115200,921600,1000000,3000000].includes(s.baud) && [20,50,100].includes(s.timeout_ms),
  'settings');
  requireReport(positive(clock?.cpu_hz) && positive(clock.uart_hz) && clock.uart_source === s.uart_source &&
    clock.uart_hz === (s.uart_source === 'PCLK1' ? clock.apb_hz : clock.pll2_vco_hz / clock.pll2?.q),
  'clock');
  requireReport(time?.source === 'SysTick' && commandScope(time) && time.elf_binding_verified === false &&
    checks.every(k => typeof time.source_checks?.[k] === 'boolean') &&
    time.source_complete === checks.every(k => time.source_checks[k]) &&
    time.status === (time.source_complete ? 'source_checked' : 'incomplete'), 'hal_timebase');
  const log = report.generator_log;
  requireReport(bounded(differences, 128) && positive(report.hal_checks) && positive(report.arm?.checks) &&
    nonnegative(log?.warnings) && nonnegative(log.offline_catalog_errors), 'checks');
  return {
    available: true, part: report.part, package: report.package, generator_verified: true,
    hardware_verified: false, deployable: false, cube: report.scope.split('-')[2], db: report.db,
    firmware: report.firmware_package, ioc: { sha256: ioc.sha256, bytes: ioc.bytes }, settings: s,
    cpu_hz: clock.cpu_hz, uart_hz: clock.uart_hz, pin_table: pinTable(report),
    source_complete: time.source_complete, missing: checks.filter(k => !time.source_checks[k]),
    hal_checks: report.hal_checks, arm_checks: report.arm.checks, native_differences: differences.length,
    warnings: log.warnings, offline_catalog_errors: log.offline_catalog_errors,
    data_candidates: candidates(report.data_candidates),
  };
}

function memoryLayout(build, runtime) {
  if (!Object.hasOwn(build, 'flash_padding_bytes') && !Object.hasOwn(runtime, 'dtcm_padding_bytes')) {
    return { alignment_checked: false };
  }
  // Pinned H723 LAB layout. Derive the heap start from the free interval and
  // reconcile .data/.bss + heap/stack with the linked DTCM and AXI/DMA pools.
  const fixedPools = {
    '.axi_pool': { base: 0x24000000, bytes: 262144 }, '.dtcm_pool': { base: 0x20000000, bytes: 98304 },
    '.valid': { base: 0x24040000, bytes: 45056 }, '.dma_rx': { base: 0x30004000, bytes: 2048 },
    '.dma_tx': { base: 0x30004800, bytes: 64 },
  };
  const start = 0x20018000, top = 0x20020000;
  const reserved = Object.values(fixedPools).reduce((total, pool) => total + pool.bytes, 0);
  const bytes = build.ram_data_bss_bytes - reserved;
  const padding = runtime.dtcm_padding_bytes;
  const free = runtime.dtcm_free_after_stack_heap;
  const end = runtime.dtcm_data_bss_end;
  const stack = runtime.dtcm_stack_bytes, heap = runtime.dtcm_heap_bytes;
  requireReport(isDeepStrictEqual(runtime.fixed_segments, fixedPools) &&
    stack === 16384 && heap === 512 && bytes >= stack + heap && nonnegative(padding) &&
    start + bytes + padding + free === top && positive(end) && end >= start + bytes - stack - heap &&
    end <= top - stack - heap - free && runtime.diagnostic_address >= start && runtime.diagnostic_address < end &&
    nonnegative(build.flash_padding_bytes) && build.flash_padding_bytes < build.flash_bytes &&
    build.bin_bytes === build.flash_bytes, 'command.alignment');
  return {
    alignment_checked: true, dtcm_padding_bytes: padding, flash_padding_bytes: build.flash_padding_bytes,
    dtcm_data_bss_end: end, dtcm_stack_bytes: stack, dtcm_heap_bytes: heap,
  };
}

function command(report, evidence, owner) {
  // Older command reports cannot bind to the byte-exact resource check.
  if (!Object.hasOwn(report, 'cubemx_evidence_sha256')) return { status: 'unbound' };
  const build = report.build;
  const runtime = build?.runtime;
  const ram = report.driver === 'h723ze-cubemx-hal-ram-v1';
  const s = owner.settings;
  requireReport(report.cubemx_evidence_sha256 === owner.evidence_sha256 &&
    report.schema_version === 1 && commandScope(report) && report.generator_verified === true &&
    report.flashed === false && report.data_port === false && report.inference === false &&
    report.profile === 'command' && report.status === 'linked_only' && report.command_runtime_linked === true &&
    (ram ? report.ram_boot_check === true : report.driver === 'h723ze-cubemx-hal-v1' &&
      !Object.hasOwn(report, 'ram_boot_check')) && report.board === 'h723-lab' && report.node_id === 0 &&
    report.chip === owner.part && report.cube === owner.cube && report.firmware === owner.firmware &&
    report.rx_stream === s.rx_stream && report.tx_stream === s.tx_stream && [0,2].includes(s.rx_stream) &&
    s.tx_stream === 1 && s.rx_pin === 'PD9' && s.tx_pin === 'PD8' && s.baud === 3000000 &&
    isDeepStrictEqual(report.ops, ops) &&
    isDeepStrictEqual(report.source_timebase, evidence.hal_timebase) && owner.source_complete, 'command.binding');
  requireReport(sha(report.build_id) && runtime?.build_id === report.build_id &&
    sha(build.sha256?.['SiANT_H723ZE.elf']) && sha(build.sha256['SiANT_H723ZE.bin']) &&
    positive(build.flash_bytes) && positive(build.ram_data_bss_bytes) &&
    positive(runtime.command_entry) && positive(runtime.diagnostic_address) &&
    nonnegative(runtime.dtcm_free_after_stack_heap), 'command.build');
  const irq = build.irq_vectors;
  const branches = build.linked_branches;
  const streams = [s.rx_stream,s.tx_stream].map(n => 'DMA1_Stream' + n + '_IRQHandler');
  requireReport(build.core_vectors?.['15'] === 'SysTick_Handler' && irq?.IRQ_39 === 'USART3_IRQHandler' &&
    bounded(branches, 128) && branches.some(([from,to]) => from === 'SysTick_Handler' && to === 'HAL_IncTick') &&
    streams.every((handler, i) => irq['IRQ_' + (11 + [s.rx_stream, s.tx_stream][i])] === handler),
  'command.vectors');
  const fingerprints = {
    hex_sha256: build.sha256['SiANT_H723ZE.hex'], vendor_tree_sha256: report.vendor_tree_sha256,
    source_tree_sha256: report.source_tree_sha256, identity_sha256: report.identity_sha256,
    vectors_sha256: report.vectors_sha256,
  };
  requireReport(Object.values(fingerprints).every(v => v === undefined || sha(v)), 'command.hash');
  const layout = memoryLayout(build, runtime);
  requireReport(!ram || layout.alignment_checked, 'command.ram');
  return { status: 'linked_only', build_id: report.build_id, ops, flashed: false, ...fingerprints,
    ...layout, driver: report.driver, ram_boot_check: ram,
    clean_rebuild_match: isDeepStrictEqual(report.clean_rebuild_match, ['bin','hex']),
    elf_sha256: build.sha256['SiANT_H723ZE.elf'], bin_sha256: build.sha256['SiANT_H723ZE.bin'],
    flash_bytes: build.flash_bytes,
    ram_data_bss_bytes: build.ram_data_bss_bytes, command_entry: runtime.command_entry,
    diagnostic_address: runtime.diagnostic_address, dtcm_free_after_stack_heap: runtime.dtcm_free_after_stack_heap };
}

function readResources(dir, clocks) {
  const digests = new Map();
  const evidence = readJSON(dir, generated, 256 * 1024, digests);
  clocks?.declaration(evidence.clock);
  const report = resources(evidence);
  report.evidence_sha256 = digests.get(generated);
  if (hasEntry(dir, linked)) {
    report.command = command(readJSON(dir, linked, 64 * 1024, digests), evidence, report);
    report.command_sha256 = digests.get(linked);
  }
  return report;
}

const bootLog = 'runtime_boot.json';
const faults = ['partition','boost','dcache','icache','mpu','supply','vos_timeout','hse_timeout'];
const errors = ['overflow','tx_timeout','uart_overrun','rx_transfer_error','tx_transfer_error'];
function bundle(dir, clocks) {
  const hashes = new Map();
  const log = readJSON(dir, bootLog, 32 * 1024, hashes);
  clocks?.model(log.fixture_sha256, log.base_fixture_sha256);
  const names = ['rx0','rx2'];
  const ram = log.kind === 'cubemx-ram-boot';
  const failureTypes = ram ? [...errors, 'ram_operand_corruption'] : errors;
  const allowed = new Set([...faults, ...names.flatMap(n => failureTypes.map(e => n + '_' + e))]);
  requireReport(log.schema_version === 1 && (ram || log.kind === 'cubemx-command-boot') &&
    log.scope === 'synthetic_mmio' && commandScope(log) && log.deployed === false &&
    bounded(log.images, 2) && log.images.length === 2 &&
    bounded(log.failures_checked, allowed.size) && log.failures_checked.every(k => allowed.delete(k)), 'runtime_boot');
  // Legacy synthetic boots exercised the HAL but did not establish the CPU
  // model. Require both per-image model IDs and the double-precision probe
  // before attributing a run to the Cortex-M7 model.
  const verified = ['cpu_model', 'cpu_model_verified', 'double_probe'].some(k => Object.hasOwn(log, k)) ||
    log.images.some(item => object(item) && Object.hasOwn(item, 'cpu_model'));
  requireReport(!verified || (log.cpu_model === 'Cortex-M7' && log.cpu_model_verified === true &&
    log.double_probe === 'vcvt.f64.f32' && log.images.every(item => item?.cpu_model === 10)),
  'runtime_boot.cpu_model');
  requireReport(!ram || verified, 'runtime_boot.ram_model');
  const reports = names.map((name, n) => {
    const item = log.images.find(image => image.name === name);
    const result = inChild(dir, (ram ? 'hal-ram-' : 'hal-command-') + name, readResources);
    requireReport(result.command?.status === 'linked_only' && result.settings.rx_stream === n * 2 &&
      item?.scope === log.scope && commandScope(item) && item.command_report_sha256 === result.command_sha256 &&
      item.sha256 === result.command.bin_sha256 && positive(item.frames) && positive(item.turns) &&
      positive(item.ticks) && item.self_test === (ram ? 3 : 1) &&
      result.command.ram_boot_check === ram, 'runtime_boot.image');
    const specific = log.failures_checked.filter(k => k.startsWith(name + '_')).map(k => k.slice(4));
    // Fixed pre-UART fixture in hal_model.py. A normal command-only boot
    // cannot inherit RAM validation or CPU execution evidence from this run.
    const proof = { error: 0, received: 36, transmitted: 8, segments: 8, commits: 3, replayed: 1,
      result_bits: [0x41100000, 0x41200000], io_deferred: true };
    requireReport(ram ? isDeepStrictEqual(item.boot_ram, proof) &&
      specific.includes('ram_operand_corruption') : !Object.hasOwn(item, 'boot_ram'), 'runtime_boot.ram');
    result.boot = {
      report_sha256: hashes.get(bootLog), scope: log.scope, frames: item.frames, turns: item.turns,
      wheel_sha256: sha(log.wheel_sha256) ? log.wheel_sha256 : null,
      kind: log.kind, boot_ram: ram ? proof : null,
      cpu_model_verified: verified, cpu_model: verified ? log.cpu_model : null,
      double_probe: verified ? log.double_probe : null,
      ticks: item.ticks, self_test: item.self_test, faults: log.failures_checked.filter(k => faults.includes(k)),
      stream_faults: specific,
    };
    return result;
  });
  return { available: true, hardware_verified: false, deployable: false, reports };
}

export function loadCubeReport(path, clockPath) {
  const suite = dir => readSuite(dir, readResources, bundle,
    (child, clocks) => readOSPIBundle(child, memoryLayout, clocks), clockPath);
  if (path === undefined) {
    if (clockPath !== undefined) throw new Error('Linux CubeMX 时钟复核需同时指定 --cubemx-report 验收套件');
    return { available: false };
  }
  requireReport(typeof path === 'string' && path.trim(), 'directory');
  try {
    const file = basename(path);
    if (file === acceptance) return inDirectory(dirname(path), suite);
    if (clockPath !== undefined) return inDirectory(path, dir => {
      requireReport(hasEntry(dir, acceptance) &&
        ![generated, bootLog, ospiResource, ospiBoot].some(name => hasEntry(dir, name)), 'clock_suite');
      return suite(dir);
    });
    if (file === generated) return inDirectory(dirname(path), readResources);
    if (file === bootLog) return inDirectory(dirname(path), bundle);
    if (file === ospiResource) return inDirectory(dirname(path), readOSPIResources);
    if (file === ospiBoot) return inDirectory(dirname(path), dir => readOSPIBundle(dir, memoryLayout));
    return inDirectory(path, dir => {
      const present = [generated, bootLog, ospiResource, ospiBoot, acceptance].filter(name => hasEntry(dir, name));
      requireReport(present.length === 1, 'report_type');
      if (present[0] === acceptance) return suite(dir);
      if (present[0] === ospiBoot) return readOSPIBundle(dir, memoryLayout);
      if (present[0] === ospiResource) return readOSPIResources(dir);
      return present[0] === bootLog ? bundle(dir) : readResources(dir);
    });
  } catch (error) {
    if (error.message?.startsWith('Linux CubeMX')) throw error;
    throw new Error('Linux CubeMX 离线报告无法读取，请检查文件、目录与摘要格式');
  }
}
