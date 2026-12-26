import { cpSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { fixture } from './report-fixture.mjs';
import { cubeBundle, hash } from './cubemx-fixture.mjs';
import { ospiFixture } from './ospi-fixture.mjs';

const read = path => JSON.parse(readFileSync(path, 'utf8'));
const fileHash = path => hash(readFileSync(path));
const save = (path, value) => writeFileSync(path, JSON.stringify(value));
const region = (address, bytes) => ({ address, bytes });
const fixed = {
  '.axi_pool': region(0x24000000, 262144), '.dtcm_pool': region(0x20000000, 98304),
  '.valid': region(0x24040000, 45056), '.dma_rx': region(0x30004000, 2048),
  '.dma_tx': region(0x30004800, 64),
};

function memory(linked) {
  return {
    FLASH: region(0x08000000, 524288), ITCMRAM: region(0, 65536), RAM_D1: region(0x24000000, 327680),
    RAM_D2: region(0x30000000, 32768), RAM_D3: region(0x38000000, 16384),
    ...(linked ? { DTCMRAM: region(0x20018000, 32768), SIANT_DTCM: region(0x20000000, 98304) }
      : { DTCMRAM: region(0x20000000, 131072) }),
  };
}

function sections(group) {
  const linked = ['commands', 'ram'].includes(group);
  const ram = group === 'ram';
  const base = linked ? 0x20018000 : 0x20000000;
  const bytes = ram ? 124 : linked ? 20 : 16;
  const offset = ram ? 128 : linked ? 32 : 16;
  const bss = { commands: 3904, ram: 4320, boards: 420, ospi: 620 }[group];
  return {
    '.isr_vector': region(0x08000000, 716), '.text': region(0x080002cc + (ram ? 4 : 0), 15000),
    '.data': region(base, bytes), '.bss': region(base + offset, bss),
    '._user_heap_stack': region(base + offset + bss, linked ? 16896 : 1540),
    ...(linked ? fixed : {}),
  };
}

export function suiteFixture(t) {
  const root = fixture(t).directory;
  const files = {
    commands: cubeBundle(t, true), ram: cubeBundle(t, true, true), ospi: ospiFixture(t),
  };
  const acceptance = {
    schema_version: 1, kind: 'siant-h723-linux-lab', cube: '6.18.1', firmware: 'STM32Cube_FW_H7_V1.13.1',
    part: 'STM32H723ZET6', hardware_verified: false, deployable: false, flashed: false,
    external_access: false, measured_bandwidth: null, measured_power: null, physical_protocol: null,
    mmio: 'synthetic', matched_formats: ['elf','bin','hex','map'], wheel_sha256: hash('wheel'),
    boot_sha256: {}, projects: {},
  };
  for (const [group, source] of Object.entries(files)) {
    source.boot.wheel_sha256 = acceptance.wheel_sha256;
    cpSync(source.write(), root + '/' + group, { recursive: true });
  }

  function record(key, rx, path, report, extra) {
    const group = key.split('/')[0];
    const linked = group === 'commands' || group === 'ram';
    acceptance.projects[key] = {
      rx_stream: rx, flash_bytes: report.build.flash_bytes, runtime_linked: linked,
      report_sha256: fileHash(path), sha256: { ...report.build.sha256, 'SiANT_H723ZE.map': hash(key) },
      memory: memory(linked), sections: sections(group), ...extra,
    };
  }
  for (const rx of [0,2]) {
    const prefix = 'boards/hal-tick-rx' + rx;
    const base = root + '/' + prefix;
    mkdirSync(base, { recursive: true });
    const evidencePath = '/cubemx-evidence.json';
    const original = root + '/commands/hal-command-rx' + rx + evidencePath;
    cpSync(original, base + evidencePath);
    const evidence = read(original);
    const config = { ioc_sha256: evidence.ioc.sha256, source_sha256: hash('vendor-' + rx) };
    const raw = {
      schema_version: 1, generator_verified: true, hardware_verified: false, native_runtime_linked: false,
      deployable: false, flashed: false, chip: evidence.part, package: evidence.package, cube: '6.18.1',
      firmware: evidence.firmware_package, rx_stream: rx, log: evidence.generator_log,
      hal_checks: evidence.hal_checks, settings: evidence.settings, clean_rebuild_match: ['bin','hex'],
      build: {
        flash_bytes: 16748, bin_bytes: 16748, flash_padding_bytes: 0, ram_data_bss_bytes: 1976,
        core_vectors: { 15: 'SysTick_Handler' },
        irq_vectors: { IRQ_39: 'USART3_IRQHandler', IRQ_12: 'DMA1_Stream1_IRQHandler',
          ['IRQ_' + (11 + rx)]: 'DMA1_Stream' + rx + '_IRQHandler' },
        sha256: Object.fromEntries(['elf','bin','hex'].map(k => ['SiANT_H723ZE.' + k, hash(k + prefix)])),
      },
    };
    const path = base + '/board-report.json';
    save(path, raw);
    record(prefix, rx, path, raw, { ...config, log: raw.log });

    for (const type of ['commands','ram']) {
      const ram = type === 'ram';
      const key = type + (ram ? '/hal-ram-rx' : '/hal-command-rx') + rx;
      const file = root + '/' + key + '/command-report.json';
      const item = read(file);
      const runtime = item.build.runtime;
      if (!ram) {
        Object.assign(item.build, { bin_bytes: 22956, flash_padding_bytes: 0 });
        Object.assign(runtime, {
          dtcm_free_after_stack_heap: 11936, dtcm_padding_bytes: 12, dtcm_data_bss_end: 536973152,
          dtcm_stack_bytes: 16384, dtcm_heap_bytes: 512,
          fixed_segments: Object.fromEntries(Object.entries(fixed).map(([k,v]) => [k, { base: v.address, bytes: v.bytes }])),
        });
      }
      item.build_id = runtime.build_id = hash(key + '-build');
      item.source_tree_sha256 = hash(key + '-source');
      item.build.sha256 = Object.fromEntries(['elf','bin','hex'].map(k => ['SiANT_H723ZE.' + k, hash(k + key)]));
      save(file, item);
      record(key, rx, file, item, { source_sha256: item.source_tree_sha256, ioc_sha256: evidence.ioc.sha256,
        build_id: item.build_id, boot_ram: ram, dtcm_free: runtime.dtcm_free_after_stack_heap,
        dtcm_padding: runtime.dtcm_padding_bytes, stack_bytes: 16384 });
      const image = files[type].boot.images[rx / 2];
      image.command_report_sha256 = fileHash(file);
      image.sha256 = item.build.sha256['SiANT_H723ZE.bin'];
    }
    const key = 'ospi/ospi-rx' + rx;
    const file = root + '/' + key + '/ospi-resources.json';
    const r = read(file);
    record(key, rx, file, r, { log: r.generator_log, ioc_sha256: r.ioc_sha256, source_sha256: r.vendor_tree_sha256 });
  }
  for (const [family, source] of Object.entries(files)) {
    const file = root + '/' + family + (family === 'ospi' ? '/resource-boot.json' : '/runtime_boot.json');
    save(file, source.boot);
    acceptance.boot_sha256[family] = fileHash(file);
  }
  function write() {
    save(root + '/acceptance.json', acceptance);
    return root;
  }
  return { directory: write(), acceptance, write };
}
