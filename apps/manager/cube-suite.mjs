import { isDeepStrictEqual as equal } from 'node:util';
import { readClocks } from './cube-clocks.mjs';
import { inChild, nonnegative, object, readJSON } from './report-files.mjs';

export const acceptance = 'acceptance.json';
const boardReport = 'board-report.json';
const families = { boards: 'hal-tick', commands: 'hal-command', ram: 'hal-ram', ospi: 'ospi' };
const streams = [0, 2];
const formats = ['elf', 'bin', 'hex', 'map'];
const sha = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s);
const complete = (obj, names) => object(obj) && Object.keys(obj).length === names.length &&
  names.every(k => Object.hasOwn(obj, k));
const project = (family, rx) => family + '/' + families[family] + '-rx' + rx;

function proof(ok, label) {
  if (!ok) throw new Error(`Linux CubeMX 离线报告不匹配（suite.${label}）`);
}

function board(dir, rx, resources, clocks) {
  const hashes = new Map();
  const raw = readJSON(dir, boardReport, 128 * 1024, hashes);
  clocks?.declaration(raw.clock);
  const result = resources(dir, clocks);
  const b = raw.build;
  proof(raw.schema_version === 1 && raw.generator_verified === true && raw.hardware_verified === false &&
    raw.deployable === false && raw.flashed === false && raw.native_runtime_linked === false &&
    !result.command && result.source_complete && raw.chip === result.part && raw.package === result.package &&
    raw.cube === result.cube && raw.firmware === result.firmware && raw.rx_stream === rx &&
    equal(raw.settings, result.settings) && raw.hal_checks === result.hal_checks &&
    raw.log?.warnings === result.warnings && raw.log.offline_catalog_errors === result.offline_catalog_errors &&
    equal(raw.clean_rebuild_match, ['bin','hex']) && b?.bin_bytes === b?.flash_bytes &&
    b?.core_vectors?.[15] === 'SysTick_Handler' && b.irq_vectors?.IRQ_39 === 'USART3_IRQHandler' &&
    b.irq_vectors.IRQ_12 === 'DMA1_Stream1_IRQHandler' &&
    b.irq_vectors['IRQ_' + (11 + rx)] === 'DMA1_Stream' + rx + '_IRQHandler', 'board');
  result.board_build = {
    report_sha256: hashes.get(boardReport), flash_bytes: b.flash_bytes, ram_data_bss_bytes: b.ram_data_bss_bytes,
    bin_sha256: b.sha256?.['SiANT_H723ZE.bin'], hex_sha256: b.sha256?.['SiANT_H723ZE.hex'],
    elf_sha256: b.sha256?.['SiANT_H723ZE.elf'],
  };
  return result;
}

const region = (address, bytes) => ({ address, bytes });
const flash = region(0x08000000, 524288);
const fixed = {
  '.axi_pool': region(0x24000000, 262144), '.dtcm_pool': region(0x20000000, 98304),
  '.valid': region(0x24040000, 45056), '.dma_rx': region(0x30004000, 2048),
  '.dma_tx': region(0x30004800, 64),
};

// The acceptance tool parsed the map. Only reconcile its compact section
// table with the bound reports, without opening any map, image or source path.
function layout(row, build) {
  const linked = row.runtime_linked;
  const dtcm = linked ? region(0x20018000, 32768) : region(0x20000000, 131072);
  proof(equal(row.memory, {
    FLASH: flash, ITCMRAM: region(0, 65536), DTCMRAM: dtcm, RAM_D1: region(0x24000000, 327680),
    RAM_D2: region(0x30000000, 32768), RAM_D3: region(0x38000000, 16384),
    ...(linked ? { SIANT_DTCM: region(0x20000000, 98304) } : {}),
  }), 'memory');
  const s = row.sections;
  const extra = linked ? Object.keys(fixed) : [];
  proof(complete(s, ['.isr_vector', '.text', '.data', '.bss', '._user_heap_stack', ...extra]) &&
    extra.every(name => equal(s[name], fixed[name])) &&
    Object.values(s).every(seg => nonnegative(seg?.address) && nonnegative(seg.bytes) && seg.bytes > 0),
  'sections');
  const v = s['.isr_vector'], text = s['.text'], data = s['.data'], bss = s['.bss'], stack = s['._user_heap_stack'];
  const end = dtcm.address + dtcm.bytes, free = end - stack.address - stack.bytes;
  const padding = stack.address - dtcm.address - data.bytes - bss.bytes;
  const total = data.bytes + bss.bytes + stack.bytes + extra.reduce((n, k) => n + s[k].bytes, 0);
  proof(v.address === flash.address && v.address + v.bytes + (build.flash_padding_bytes ?? 0) === text.address &&
    text.address - flash.address + text.bytes + data.bytes <= build.flash_bytes && build.flash_bytes <= flash.bytes &&
    data.address === dtcm.address && data.address + data.bytes <= bss.address &&
    bss.address + bss.bytes <= stack.address && free >= 0 && total === build.ram_data_bss_bytes, 'ranges');
  if (linked) proof(build.alignment_checked && row.dtcm_free === free && row.dtcm_padding === padding &&
    row.stack_bytes === build.dtcm_stack_bytes && stack.bytes === row.stack_bytes + build.dtcm_heap_bytes &&
    stack.address === build.dtcm_data_bss_end && free === build.dtcm_free_after_stack_heap &&
    padding === build.dtcm_padding_bytes, 'dtcm');
}

function match(group, rx, data, boardData, index) {
  const row = index.projects[project(group, rx)];
  const linked = group === 'commands' || group === 'ram';
  const build = data.command ?? data.resource_build ?? data.board_build;
  const digest = data.command_sha256 ?? data.board_build?.report_sha256 ?? data.evidence_sha256;
  proof(data.part === index.part && data.cube === index.cube &&
    data.firmware.replaceAll(' ', '_') === index.firmware && row?.rx_stream === rx &&
    data.settings.rx_stream === rx && row.runtime_linked === linked && row.report_sha256 === digest &&
    row.ioc_sha256 === data.ioc.sha256 && sha(row.source_sha256) &&
    nonnegative(row.flash_bytes) && row.flash_bytes === build?.flash_bytes &&
    complete(row.sha256, formats.map(ext => 'SiANT_H723ZE.' + ext)) && formats.every(ext => {
      const hash = row.sha256['SiANT_H723ZE.' + ext];
      return sha(hash) && (ext === 'map' || hash === build[ext + '_sha256']);
    }), 'project');
  if (linked) {
    proof(build.ram_boot_check === (group === 'ram') && row.boot_ram === build.ram_boot_check &&
      row.build_id === build.build_id && row.source_sha256 === build.source_tree_sha256 &&
      build.vendor_tree_sha256 === index.projects[project('boards', rx)].source_sha256 &&
      data.evidence_sha256 === boardData.evidence_sha256 && build.clean_rebuild_match, 'command');
  } else {
    proof(row.log?.warnings === data.warnings && row.log.offline_catalog_errors === data.offline_catalog_errors &&
      !['dtcm_free', 'dtcm_padding', 'stack_bytes', 'boot_ram', 'build_id'].some(k => Object.hasOwn(row, k)),
    'resources');
    if (group === 'ospi') proof(row.source_sha256 === data.vendor_tree_sha256 &&
      row.log.import_notices === data.import_notices && data.binding.resource_digest_bound, 'ospi');
  }
  if (group !== 'boards') {
    const boot = data.binding ?? data.boot;
    proof(boot?.cpu_model_verified === true && boot.wheel_sha256 === index.wheel_sha256 &&
      boot.report_sha256 === index.boot_sha256[group], 'boot');
  }
  layout(row, build);
  data.project = { group, source_sha256: row.source_sha256, report_sha256: digest,
    map_sha256: row.sha256['SiANT_H723ZE.map'], flash_bytes: row.flash_bytes };
}

// The eight paths are constants, never derived from acceptance.json or HTTP.
export function readSuite(dir, resources, bundle, ospi, clockPath) {
  const hashes = new Map();
  const index = readJSON(dir, acceptance, 128 * 1024, hashes);
  const projects = Object.keys(families).flatMap(k => streams.map(rx => project(k, rx)));
  proof(index.schema_version === 1 && index.kind === 'siant-h723-linux-lab' &&
    index.part === 'STM32H723ZET6' && index.cube === '6.18.1' && index.firmware === 'STM32Cube_FW_H7_V1.13.1' &&
    index.hardware_verified === false && index.deployable === false && index.flashed === false &&
    index.mmio === 'synthetic' && index.external_access === false && index.physical_protocol === null &&
    index.measured_bandwidth === null && index.measured_power === null &&
    equal(index.matched_formats, formats) && sha(index.wheel_sha256) &&
    complete(index.boot_sha256, ['commands','ram','ospi']) && complete(index.projects, projects), 'acceptance');
  const clocks = clockPath === undefined ? null : readClocks(clockPath, hashes.get(acceptance), index.wheel_sha256);
  const groups = {
    boards: inChild(dir, 'boards', child => streams.map(rx =>
      inChild(child, 'hal-tick-rx' + rx, item => board(item, rx, resources, clocks)))),
    commands: inChild(dir, 'commands', child => bundle(child, clocks)).reports,
    ram: inChild(dir, 'ram', child => bundle(child, clocks)).reports,
    ospi: inChild(dir, 'ospi', child => ospi(child, clocks)).reports,
  };
  for (const [key, reports] of Object.entries(groups)) {
    reports.forEach((r, i) => match(key, streams[i], r, groups.boards[i], index));
  }
  return {
    available: true, kind: index.kind, groups, acceptance_sha256: hashes.get(acceptance),
    ...(clocks ? { clocks: clocks.finish(index.projects, groups) } : {}),
    wheel_sha256: index.wheel_sha256, boot_sha256: index.boot_sha256, hardware_verified: false,
    deployable: false, flashed: false, external_access: false, physical_protocol: null,
    measured_bandwidth: null, measured_power: null,
  };
}
