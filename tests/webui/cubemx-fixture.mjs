import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { fixture } from './report-fixture.mjs';

export const hash = bytes => createHash('sha256').update(bytes).digest('hex');

export function cubeRecord(directory, rx = 0) {
  mkdirSync(directory, { recursive: true });
  const serial = {
    PD8: 'USART3_TX', PB10: 'USART3_TX', PC10: 'USART3_TX',
    PD9: 'USART3_RX', PB11: 'USART3_RX', PC11: 'USART3_RX',
  };
  const pins = { ...serial, NRST: 'Reset', PA13: 'DEBUG_JTMS-SWDIO', PA14: 'DEBUG_JTCK-SWCLK',
    PH0: 'RCC_OSC_IN', PH1: 'RCC_OSC_OUT' };
  const pin_table = Object.fromEntries(Object.entries(pins).map(([pin,signal], i) =>
    [pin, { signal, package_pin: i + 1, selected: !pin.startsWith('PB') && !pin.startsWith('PC'),
      af: pin in serial ? 'GPIO_AF7_USART3' : null }]));
  const offline = { hardware_verified: false, deployable: false };
  const hal_timebase = { ...offline, status: 'source_checked', source: 'SysTick', source_complete: true,
    source_checks: { generation_flag: true, handler_declared: true, handler_defined: true,
      increments_tick: true, nvic_enabled: true, source_in_target: true, tick_priority: true, vector_slot_15: true },
    missing: [], elf_binding_verified: false };
  const id = hash('ioc-' + rx);
  const evidence = {
    ok: true, schema_version: 1, scope: 'linux-cubemx-6.18.1-generated-resources',
    db: 'DB.6.0.181', firmware_package: 'STM32Cube FW_H7 V1.13.1',
    ...offline, generator_verified: true, native_runtime_linked: false, native_differences: [],
    package: 'LQFP144', part: 'STM32H723ZET6', ioc: { generator_verified: true, sha256: id, bytes: 5 },
    sha256: { 'SiANT_H723ZE/SiANT_H723ZE.ioc': id, '/private/file': 'hidden' },
    settings: { rx_pin: 'PD9', tx_pin: 'PD8', rx_stream: rx, tx_stream: 1,
      baud: 3000000, timeout_ms: 20, uart_source: 'PLL2_Q' },
    clock: { cpu_hz: 520000000, uart_hz: 120000000, uart_source: 'PLL2_Q', pll2_vco_hz: 480000000, pll2: { q: 4 } },
    pin_table, hal_timebase, arm: { checks: 68 }, hal_checks: 88,
    generator_log: { warnings: 5, offline_catalog_errors: 1 },
    data_candidates: { ...offline, reserved: false, physical_protocol: null,
      selected_controller: null, selected_io_manager_port: null, selected_mdma_channel: null,
      clock: { measured_bandwidth: null }, pin_options: [
        { signal: 'OCTOSPIM_P1_CLK', pin: 'PF10', package_pin: 22, port: 'P1', af: 9, blocked_by: null },
        { signal: 'OCTOSPIM_P2_DQS', pin: 'PC2_C', package_pin: 28, port: 'P2', af: 9, blocked_by: 'analog_switch_unverified' },
      ] },
  };
  const command = {
    ...offline, schema_version: 1, driver: 'h723ze-cubemx-hal-v1', profile: 'command',
    generator_verified: true, command_runtime_linked: true, node_id: 0, firmware: evidence.firmware_package,
    status: 'linked_only', board: 'h723-lab', chip: 'STM32H723ZET6', cube: '6.18.1',
    flashed: false, data_port: false, inference: false, source_timebase: structuredClone(hal_timebase),
    rx_stream: rx, tx_stream: 1, build_id: hash('build-' + rx), ops: ['NOP','HALT','RESET','REPORT','COPY','FILL'],
    source_tree_sha256: hash('source-' + rx), vendor_tree_sha256: hash('vendor-' + rx),
    identity_sha256: hash('identity-' + rx), vectors_sha256: hash('vectors-' + rx),
    clean_rebuild_match: ['bin','hex'],
    build: {
      flash_bytes: 22956, ram_data_bss_bytes: 428436,
      sha256: { 'SiANT_H723ZE.elf': hash('elf-' + rx), 'SiANT_H723ZE.bin': hash('bin-' + rx),
        'SiANT_H723ZE.hex': hash('hex-' + rx) },
      core_vectors: { 15: 'SysTick_Handler' },
      irq_vectors: { ['IRQ_' + (11 + rx)]: `DMA1_Stream${rx}_IRQHandler`,
        IRQ_12: 'DMA1_Stream1_IRQHandler', IRQ_39: 'USART3_IRQHandler' },
      linked_branches: [['SysTick_Handler','HAL_IncTick']],
      runtime: { command_entry: 134236228, diagnostic_address: 536973056,
        dtcm_free_after_stack_heap: 11948, build_id: hash('build-' + rx) },
    },
  };
  function write() {
    const raw = JSON.stringify(evidence) + '\n';
    writeFileSync(directory + '/cubemx-evidence.json', raw);
    command.cubemx_evidence_sha256 = hash(raw);
    writeFileSync(directory + '/command-report.json', JSON.stringify(command) + '\n');
    return directory;
  }
  return { directory: write(), write, evidence, command };
}

export const cubeFixture = t => cubeRecord(fixture(t).directory);

export function cubeBundle(t, verified = false) {
  const root = fixture(t).directory;
  const boot = {
    schema_version: 1, kind: 'cubemx-command-boot', hardware_verified: false, deployed: false,
    deployable: false, scope: 'synthetic_mmio', failures_checked: ['icache','rx0_overflow','rx2_tx_timeout'],
    ...(verified ? { cpu_model: 'Cortex-M7', cpu_model_verified: true, double_probe: 'vcvt.f64.f32' } : {}),
    images: [0,2].map(i => {
      const folder = cubeRecord(root + '/hal-command-rx' + i, i).directory;
      return {
        name: 'rx' + i, sha256: hash('bin-' + i),
        ...(verified ? { cpu_model: 10 } : {}),
        command_report_sha256: hash(readFileSync(folder + '/command-report.json')),
        scope: 'synthetic_mmio', frames: 87, turns: 2, ticks: 20, self_test: 1,
        hardware_verified: false, deployable: false,
      };
    }),
  };
  function write() {
    writeFileSync(root + '/runtime_boot.json', JSON.stringify(boot));
    return root;
  }
  return { boot, write, directory: write() };
}
