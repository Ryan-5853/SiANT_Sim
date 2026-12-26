import { isDeepStrictEqual as equal } from 'node:util';
import { inChild, nonnegative, object, readJSON } from './report-files.mjs';

export const ospiResource = 'ospi-resources.json';
export const ospiBoot = 'resource-boot.json';
const sha = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s);
const positive = n => nonnegative(n) && n > 0;
const offline = r => r?.hardware_verified === false && r.deployable === false;
const resourcePins = [
  ['PD11',80,9], ['PD12',81,9], ['PE2',1,9], ['PD13',82,9], ['PE7',58,10],
  ['PE8',59,10], ['PE9',60,10], ['PE10',63,10], ['PF10',22,9], ['PG6',91,10],
];
const rejected = { kernel_source: 3, ospi_irq: 4, mdma_irq: 5, prescaler: 4, request: 5, fifo: 4 };
const checked = { ospim_pcr1: 50397441, mdma_request: 22, prescaler: 4, pads: 10 };
const ram = { error: 0, received: 36, transmitted: 8, segments: 8, commits: 3, replayed: 1,
  result_bits: [0x41100000, 0x41200000], io_deferred: true };
function requireProof(ok, field) {
  if (!ok) throw new Error(`Linux CubeMX 离线报告不匹配（ospi.${field}）`);
}

function pinTable(pins) {
  requireProof(object(pins) && Object.keys(pins).length === resourcePins.length, 'pins');
  return resourcePins.map(([pin, package_pin, af], index) => {
    const signal = 'OCTOSPIM_P1_' + (index < 8 ? 'IO' + index : index === 8 ? 'CLK' : 'NCS');
    const row = pins[pin];
    requireProof(row?.signal === signal && row.port === 'P1' && row.pin === pin && row.package_pin === package_pin &&
      row.af === af && row.macro === 'GPIO_AF' + af + '_OCTOSPIM_P1' && row.blocked_by === null, 'pin_table');
    return { pin, package_pin, af, signal, selected: true };
  });
}

function compiled(build, rx) {
  const signatures = build?.sha256;
  const irq = build?.irq_vectors;
  requireProof(positive(build?.flash_bytes) && build.flash_bytes <= 524288 &&
    build.flash_bytes === build.bin_bytes && nonnegative(build.flash_padding_bytes) &&
    build.flash_padding_bytes < build.flash_bytes && positive(build.ram_data_bss_bytes) &&
    build.core_vectors?.['15'] === 'SysTick_Handler' && irq?.IRQ_39 === 'USART3_IRQHandler' &&
    irq.IRQ_12 === 'DMA1_Stream1_IRQHandler' && ['0','2'].every(n =>
      irq['IRQ_' + (11 + Number(n))] === (Number(n) === rx ? 'DMA1_Stream' + n + '_IRQHandler' : 'Default_Handler')) &&
    ['elf','bin','hex'].every(ext => sha(signatures?.['SiANT_H723ZE.' + ext])), 'link');
  return {
    flash_bytes: build.flash_bytes, flash_padding_bytes: build.flash_padding_bytes,
    ram_data_bss_bytes: build.ram_data_bss_bytes, bin_sha256: signatures['SiANT_H723ZE.bin'],
    elf_sha256: signatures['SiANT_H723ZE.elf'], hex_sha256: signatures['SiANT_H723ZE.hex'],
  };
}

// Accept only the two pinned resource experiments. Do not infer a physical
// protocol, memory type, bandwidth or wiring from the mux choices.
export function readOSPIResources(dir, clocks) {
  const hashes = new Map();
  const r = readJSON(dir, ospiResource, 128 * 1024, hashes);
  const rx = r.uart_rx_stream;
  const { clock, uart, dma } = r.command_resources ?? {};
  clocks?.declaration(clock);
  requireProof(r.schema_version === 1 && r.kind === 'cubemx-ospi-resources' && offline(r) &&
    r.flashed === false && r.physical_protocol === null && r.measured_bandwidth === null &&
    r.command_runtime_linked === false && r.part === 'STM32H723ZET6' && r.package === 'LQFP144' &&
    r.cube === '6.18.1' && r.firmware === 'STM32Cube_FW_H7_V1.13.1' &&
    [r.vendor_tree_sha256, r.ioc_sha256, r.seed_sha256, r.pinout_sha256].every(sha) &&
    equal(r.clean_rebuild_match, ['bin','hex']), 'scope');
  requireProof(r.controller === 'OCTOSPI1' && r.manager_port === 1 && r.dqs === false &&
    r.clock_source === 'D1HCLK' && r.kernel_hz === 260000000 && r.prescaler === 4 &&
    r.bus_hz === r.kernel_hz / r.prescaler && r.device_address_bits === 19 &&
    r.mdma_channel === 0 && r.mdma_request === 22 && r.mdma_irq === false && r.ospi_irq === false, 'controller');
  requireProof([0,2].includes(rx) && r.uart_tx_stream === 1 && clock?.cpu_hz === 520000000 &&
    clock.ahb_hz === r.kernel_hz && clock.uart_source === 'PLL2_Q' && clock.uart_hz === 120000000 &&
    uart?.instance === 'USART3' && uart.baud === 3000000 && uart.format === '8N1' &&
    uart.timeout_ms === 20 && uart.rx?.pin === 'PD9' && uart.tx?.pin === 'PD8' &&
    dma?.rx?.controller === 'DMA1' && dma.rx.stream === rx &&
    dma.tx?.controller === 'DMA1' && dma.tx.stream === 1, 'uart');
  const time = r.hal_timebase, log = r.generator_log;
  requireProof(offline(time) && time.source === 'SysTick' && time.source_complete === true &&
    time.status === 'source_checked' && equal(time.missing, []) &&
    ['nvic_enabled','generation_flag','tick_priority','source_in_target','vector_slot_15',
      'handler_declared','handler_defined','increments_tick'].every(key => time.source_checks?.[key] === true) &&
    positive(r.hal_checks) && positive(r.arm?.checks) && sha(r.arm.assertion_sha256) &&
    r.arm.data?.cache_adapter === 'compiled_only' && nonnegative(log?.warnings) &&
    nonnegative(log.offline_catalog_errors) && nonnegative(log.import_notices), 'generator');
  return {
    available: true, kind: r.kind, hardware_verified: false, deployable: false, flashed: false,
    physical_protocol: null, measured_bandwidth: null, part: r.part, package: r.package, cube: r.cube,
    firmware: r.firmware, command_runtime_linked: false, pin_table: pinTable(r.pins),
    settings: { rx_stream: rx, tx_stream: 1, rx_pin: 'PD9', tx_pin: 'PD8', uart_source: 'PLL2_Q',
      baud: 3000000, timeout_ms: 20 },
    ioc: { sha256: r.ioc_sha256 }, vendor_tree_sha256: r.vendor_tree_sha256,
    evidence_sha256: hashes.get(ospiResource), pinout_sha256: r.pinout_sha256, seed_sha256: r.seed_sha256,
    hal_checks: r.hal_checks, arm_checks: r.arm.checks, warnings: log.warnings, import_notices: log.import_notices,
    offline_catalog_errors: log.offline_catalog_errors, resource_build: compiled(r.build, rx),
    controller: r.controller, manager_port: r.manager_port, kernel_hz: r.kernel_hz, prescaler: r.prescaler,
    bus_hz: r.bus_hz, mdma_channel: r.mdma_channel, mdma_request: r.mdma_request, dqs: false,
    mdma_irq: false, ospi_irq: false, device_address_bits: r.device_address_bits,
  };
}

export function readOSPIBundle(dir, memoryLayout, clocks) {
  const hashes = new Map();
  const log = readJSON(dir, ospiBoot, 64 * 1024, hashes);
  clocks?.model(log.fixtures?.['hal_model.py'], log.fixtures?.['boot_model.py']);
  requireProof(log.schema_version === 1 && log.kind === 'cubemx-ospi-bind' && offline(log) &&
    log.scope === 'synthetic_mmio' && log.external_access === false && log.physical_protocol === null &&
    log.cpu_model === 'Cortex-M7' && log.cpu_model_verified === true &&
    Array.isArray(log.images) && log.images.length === 2 && sha(log.wheel_sha256) &&
    ['hal_ospi_model.py','hal_model.py','boot_model.py'].every(key => sha(log.fixtures?.[key])), 'model');
  // Do not silently downgrade a partially bound version to the legacy format.
  const bound = Object.hasOwn(log, 'double_probe') || Object.hasOwn(log, 'repeat_matched') ||
    log.images.some(row => object(row) && Object.hasOwn(row, 'resource_report_sha256'));
  requireProof(!bound || (log.double_probe === 'vcvt.f64.f32' && log.repeat_matched === true), 'double_probe');
  const reports = [0,2].map(rx => {
    const name = 'rx' + rx;
    const resource = inChild(dir, 'ospi-' + name, item => readOSPIResources(item, clocks));
    const image = log.images.find(row => row?.rx_stream === rx);
    requireProof(resource.settings.rx_stream === rx && image?.profile === 'h723ze-cubemx-ospi-resource-test-v1' &&
      image.vendor_tree_sha256 === resource.vendor_tree_sha256 && image.board_ioc_sha256 === resource.ioc.sha256 &&
      (!bound || image.resource_report_sha256 === resource.evidence_sha256) &&
      sha(image.build_id) && image.build?.runtime?.build_id === image.build_id, 'binding');
    const { boot, probe, build } = image;
    const artifact = compiled(build, rx);
    const runtime = build.runtime;
    const memory = memoryLayout(build, runtime);
    requireProof(memory.alignment_checked && nonnegative(runtime.dtcm_free_after_stack_heap) &&
      offline(boot) && boot.scope === log.scope && boot.name === name && boot.cpu_model === 10 &&
      boot.sha256 === artifact.bin_sha256 && boot.self_test === 3 && boot.frames === 87 &&
      positive(boot.ticks) && positive(boot.turns) && probe?.name === name &&
      probe.hardware_verified === false && probe.external_access === false && probe.bind_passed === true &&
      equal(probe.boot_ram, ram) && equal(probe.rejected, rejected) && equal(probe.checked, checked), 'probe');
    resource.binding = {
      scope: log.scope, cpu_model: log.cpu_model, cpu_model_verified: true, resource_digest_bound: bound,
      double_probe: bound ? log.double_probe : null, repeat_matched: bound, external_access: false,
      report_sha256: hashes.get(ospiBoot), wheel_sha256: log.wheel_sha256, build_id: image.build_id,
      frames: boot.frames, ticks: boot.ticks, turns: boot.turns, self_test: boot.self_test,
      checked: { ...checked }, rejected: { ...rejected }, dtcm_free_after_stack_heap: runtime.dtcm_free_after_stack_heap,
      ...artifact, ...memory,
    };
    return resource;
  });
  return { available: true, kind: log.kind, reports, hardware_verified: false, deployable: false,
    external_access: false, physical_protocol: null, measured_bandwidth: null };
}
