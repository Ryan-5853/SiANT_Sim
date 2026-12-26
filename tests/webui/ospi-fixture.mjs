import { mkdirSync, writeFileSync } from 'node:fs';
import { fixture } from './report-fixture.mjs';
import { hash } from './cubemx-fixture.mjs';

const offline = { hardware_verified: false, deployable: false };
const pins = [
  ['PD11',80,9], ['PD12',81,9], ['PE2',1,9], ['PD13',82,9], ['PE7',58,10],
  ['PE8',59,10], ['PE9',60,10], ['PE10',63,10], ['PF10',22,9], ['PG6',91,10],
];

function build(rx, test) {
  const flash = test ? 43420 : 19384;
  return {
    flash_bytes: flash, flash_padding_bytes: test ? 4 : 0, bin_bytes: flash,
    ram_data_bss_bytes: test ? 433212 : 2176, core_vectors: { '15': 'SysTick_Handler' },
    irq_vectors: {
      IRQ_11: rx === 0 ? 'DMA1_Stream0_IRQHandler' : 'Default_Handler',
      IRQ_12: 'DMA1_Stream1_IRQHandler', IRQ_39: 'USART3_IRQHandler',
      IRQ_13: rx === 2 ? 'DMA1_Stream2_IRQHandler' : 'Default_Handler',
    },
    sha256: Object.fromEntries(['bin','hex','elf'].map(k => ['SiANT_H723ZE.' + k, hash(k + rx + test)])),
    ...(test ? { runtime: {
      build_id: hash('build' + rx), fixed_segments: {
        '.axi_pool': { base: 0x24000000, bytes: 262144 }, '.dtcm_pool': { base: 0x20000000, bytes: 98304 },
        '.valid': { base: 0x24040000, bytes: 45056 }, '.dma_rx': { base: 0x30004000, bytes: 2048 },
        '.dma_tx': { base: 0x30004800, bytes: 64 },
      },
      dtcm_free_after_stack_heap: 7168, dtcm_data_bss_end: 536977920, dtcm_padding_bytes: 4,
      diagnostic_address: 536977792, dtcm_stack_bytes: 16384, dtcm_heap_bytes: 512,
    } } : {}),
  };
}

function resource(rx) {
  return {
    ...offline, schema_version: 1, kind: 'cubemx-ospi-resources', physical_protocol: null, flashed: false,
    part: 'STM32H723ZET6', package: 'LQFP144', cube: '6.18.1', firmware: 'STM32Cube_FW_H7_V1.13.1',
    measured_bandwidth: null, controller: 'OCTOSPI1', manager_port: 1, dqs: false,
    clock_source: 'D1HCLK', kernel_hz: 260000000, prescaler: 4, bus_hz: 65000000, device_address_bits: 19,
    command_runtime_linked: false, mdma_channel: 0, mdma_request: 22, mdma_irq: false, ospi_irq: false,
    uart_rx_stream: rx, uart_tx_stream: 1, hal_checks: 40, clean_rebuild_match: ['bin','hex'],
    build: build(rx, false), generator_log: { warnings: 73, import_notices: 44,
      offline_catalog_errors: 6, import_details: ['/private/path'] },
    pins: Object.fromEntries(pins.map(([pin, package_pin, af], i) => [pin, {
      pin, package_pin, port: 'P1', af, macro: 'GPIO_AF' + af + '_OCTOSPIM_P1', blocked_by: null,
      signal: 'OCTOSPIM_P1_' + (i < 8 ? 'IO' + i : i === 8 ? 'CLK' : 'NCS'),
    }])),
    command_resources: {
      clock: { cpu_hz: 520000000, ahb_hz: 260000000, uart_hz: 120000000, uart_source: 'PLL2_Q' },
      uart: { instance: 'USART3', baud: 3000000, format: '8N1', timeout_ms: 20,
        rx: { pin: 'PD9' }, tx: { pin: 'PD8' } },
      dma: { rx: { controller: 'DMA1', stream: rx }, tx: { controller: 'DMA1', stream: 1 } },
    },
    hal_timebase: { ...offline, source: 'SysTick', source_complete: true, status: 'source_checked',
      missing: [], source_checks: { nvic_enabled: true, generation_flag: true, tick_priority: true,
        source_in_target: true, vector_slot_15: true, handler_declared: true, handler_defined: true, increments_tick: true } },
    arm: { checks: 68, data: { cache_adapter: 'compiled_only' }, assertion_sha256: hash('assertions') },
    vendor_tree_sha256: hash('tree' + rx), seed_sha256: hash('seed' + rx),
    pinout_sha256: hash('pins' + rx), ioc_sha256: hash('ioc' + rx),
  };
}

export function ospiFixture(t, bound = true) {
  const directory = fixture(t).directory;
  const resources = [0,2].map(resource);
  const boot = {
    ...offline, schema_version: 1, scope: 'synthetic_mmio', kind: 'cubemx-ospi-bind',
    physical_protocol: null, external_access: false, cpu_model: 'Cortex-M7', cpu_model_verified: true,
    ...(bound ? { double_probe: 'vcvt.f64.f32', repeat_matched: true } : {}), wheel_sha256: hash('wheel'),
    fixtures: Object.fromEntries(['hal_ospi_model.py','hal_model.py','boot_model.py'].map(k => [k, hash(k)])),
    images: resources.map(r => {
      const rx = r.uart_rx_stream;
      mkdirSync(directory + '/ospi-rx' + rx);
      return {
        rx_stream: rx, build_id: hash('build' + rx), profile: 'h723ze-cubemx-ospi-resource-test-v1',
        build: build(rx, true), vendor_tree_sha256: r.vendor_tree_sha256, board_ioc_sha256: r.ioc_sha256,
        ...(bound ? { resource_report_sha256: hash(JSON.stringify(r)) } : {}),
        boot: { ...offline, name: 'rx' + rx, cpu_model: 10, sha256: hash('bin' + rx + true), frames: 87,
          turns: 2, ticks: 20, self_test: 3, scope: 'synthetic_mmio' },
        probe: { name: 'rx' + rx, hardware_verified: false, external_access: false, bind_passed: true,
          checked: { ospim_pcr1: 50397441, mdma_request: 22, prescaler: 4, pads: 10 },
          rejected: { kernel_source: 3, ospi_irq: 4, mdma_irq: 5, prescaler: 4, request: 5, fifo: 4 },
          boot_ram: { error: 0, received: 36, transmitted: 8, segments: 8, commits: 3,
            replayed: 1, result_bits: [1091567616,1092616192], io_deferred: true } },
      };
    }),
  };
  function write() {
    resources.forEach((r, i) => writeFileSync(directory + '/ospi-rx' + 2*i + '/ospi-resources.json', JSON.stringify(r)));
    writeFileSync(directory + '/resource-boot.json', JSON.stringify(boot));
    return directory;
  }
  return { resources, boot, write, directory: write() };
}
