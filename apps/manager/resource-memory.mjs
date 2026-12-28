import { isDeepStrictEqual as same } from 'node:util';
import { check, nonnegative, object } from './report-files.mjs';

const projects = { boards: 'hal-tick', commands: 'hal-command', ram: 'hal-ram', ospi: 'ospi' };
const areas = {
  '.dtcm_pool': [0x20000000, 98304], '.axi_pool': [0x24000000, 262144],
  '.valid': [0x24040000, 45056], '.dma_rx': [0x30004000, 2048], '.dma_tx': [0x30004800, 64],
};
const sha = s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s);
const integer = n => nonnegative(n) && n <= 0xffffffff;
const keys = (obj, names) => object(obj) && same(Object.keys(obj).sort(), [...names].sort());
const end = section => section.base + section.bytes;

// Reconcile the section VMAs, load addresses and startup spans. These are
// static link limits. In particular, ._user_heap_stack reserves space in
// the linker script while the actual stack grows down from the DTCM top.
export function imageLayout(row) {
  const { profile, sections, loads, bounds } = row;
  const auto = profile === 'auto';
  const pools = auto || profile === 'commands' || profile === 'ram';
  const code = ['.isr_vector','.text',...(auto ? [] : ['.rodata','.ARM']),'.init_array','.fini_array'];
  const stack = auto ? '.stack' : '._user_heap_stack';
  check(keys(sections, [...code,'.data','.bss',stack,...(pools ? Object.keys(areas) : [])]) &&
    keys(loads, [...code,'.data']), 'section list');
  const sorted = Object.entries(sections).map(([name,s]) => {
    const load = Object.hasOwn(loads,name);
    check(integer(s.base) && integer(s.bytes) && s.bytes > 0 && integer(s.alignment) &&
      s.alignment > 0 && s.alignment <= 65536 && !(s.alignment & (s.alignment-1)) &&
      s.base % s.alignment === 0 && integer(s.flags) && (s.flags & 2) !== 0 &&
      (load ? integer(loads[name]) && s.type !== 8 : s.type === 8), 'section');
    return { name, base: s.base, bytes: s.bytes, alignment: s.alignment, lma: loads[name] ?? null };
  }).sort((a,b) => a.base - b.base);
  check(sorted.every((s,i) => !i || end(sorted[i-1]) <= s.base), 'section overlap');
  if (pools) for (const [name,[base,bytes]] of Object.entries(areas)) {
    check(sections[name].base === base && sections[name].bytes === bytes, 'pool');
  }
  const vector = sections['.isr_vector'], text = sections['.text'];
  const data = sections['.data'], bss = sections['.bss'], reserve = sections[stack];
  const flash = 0x08000000, dtcm = 0x20000000;
  const stackBytes = pools ? 16384 : 1024, heapBytes = auto ? 0 : 512;
  const stackBottom = dtcm + 131072 - stackBytes;
  const heapGap = auto ? 0 : (8 - end(bss) % 8) % 8;
  const free = stackBottom - end(bss) - heapGap - heapBytes;
  check(vector.base === flash && vector.bytes === 716 && text.base === (auto ? flash+1024 :
    profile === 'ram' ? flash+720 : end(vector)) && integer(row.entry) && row.entry % 2 === 1 &&
    row.entry-1 >= text.base && row.entry-1 < end(text), 'entry point');
  const flashSections = sorted.filter(s => code.includes(s.name));
  const flashEnd = loads['.data'] + data.bytes;
  const tail = flash + 524288 - flashEnd, slot = auto ? 4 : 0;
  check(flashSections.every(s => s.base === s.lma && s.base >= flash) &&
    end(flashSections.at(-1)) <= loads['.data'] && tail >= slot &&
    data.base === dtcm + (pools ? 98304 : 0) &&
    data.bytes > 0 && free >= 0 && (auto ? reserve.base === stackBottom && reserve.bytes === stackBytes :
      reserve.base === end(bss) && reserve.bytes === stackBytes + heapBytes + heapGap), 'link regions');
  const actual = {
    code: text.base, data_bytes: data.bytes, data_lma: loads['.data'], data_vma: data.base,
    zero_start: end(data), zero_end: end(bss), bss_alignment_gap: bss.base-end(data),
    heap_alignment_gap: heapGap, heap_bytes: heapBytes, dtcm_free: free, stack_bottom: stackBottom,
    stack_bytes: stackBytes, flash_end: flashEnd, flash_tail: tail, usable_tail: tail-slot, return_slot: slot,
    axi_tail: pools ? 0x24050000 - end(sections['.valid']) : null,
    dma_tail: pools ? 0x30008000 - end(sections['.dma_tx']) : null,
  };
  check(same(bounds, actual), 'budget');
  if (auto) {
    const margins = { FLASH: tail, TABLE: 1024-vector.bytes, SYS: free, DTCM: 0,
      STACK: 0, AXI: bounds.axi_tail, DMA: bounds.dma_tail };
    check(row.original_register_model_executed === false && keys(row.link_rejections, Object.keys(margins)) &&
      row.insertion?.rejected_changes?.length === 6 && sha(row.insertion.modified_sha256) &&
      Object.entries(margins).every(([area,left]) => {
        const test = row.link_rejections[area];
        return test.added === left+1 && test.reason === "region `" + area + "' overflowed by 1 byte";
      }), 'one-byte link rejection');
  } else check(!row.link_rejections, 'overflow scope');
  return { sections: sorted, bounds, entry: row.entry, elf_sha256: row.elf_sha256,
    rejected: Object.keys(row.rejected).length,
    link_rejections: auto ? Object.fromEntries(Object.entries(row.link_rejections).map(([k,v]) => [k,v.added])) : null };
}

export function reviewMemory(summary, evidence, index, suite, snapshot) {
  const acceptance = snapshot.archive.acceptance_sha256;
  for (const report of [summary,evidence]) {
    check(report.schema_version === 1 && report.kind === 'siant-h723ze-image-audit' &&
      report.device === 'STM32H723ZET6' && report.partition === '00' && report.ok === true &&
      report.physical_protocol === null && report.stack_peak_bytes === null &&
      report.hardware_verified === false && report.deployable === false && report.exec_on_target === false &&
      report.host_release_allowed === false && report.flashed === false && report.external_access === false &&
      report.acceptance_sha256 === acceptance && report.images === 10 && report.allocated_sections === 116 &&
      report.linker_one_byte_rejections === 14 && report.faults_rejected === 316, 'memory scope');
  }
  const linux = evidence.linux;
  check(summary.evidence_sha256 === index.files['memory/evidence.json'] &&
    linux.acceptance_sha256 === acceptance && linux.archived_images_executed === false &&
    linux.part === evidence.device && linux.package === 'LQFP144' && linux.scope === 'two_ospi_projects_only' &&
    linux.projects.length === 2 && sha(linux.resource_boot_sha256) &&
    evidence.wheel_sha256 === snapshot.wheel_sha256 && Object.keys(evidence.rows).length === 10 &&
    keys(summary.bounds,Object.keys(evidence.rows)), 'memory reports');
  if (suite.available) check(suite.acceptance_sha256 === acceptance &&
    suite.wheel_sha256 === evidence.wheel_sha256 && suite.boot_sha256.ospi === linux.resource_boot_sha256,
  'suite binding');
  const result = {};
  for (const profile of [...Object.keys(projects),'auto']) for (const rx of [0,2]) {
    const name = profile + '-rx' + rx;
    const key = profile === 'auto' ? name : profile + '/' + projects[profile] + '-rx' + rx;
    const row = evidence.rows[key];
    check(row?.profile === profile && row.rx === rx && sha(row.elf_sha256) && sha(row.vector_sha256) &&
      object(row.rejected) && same(summary.bounds[key],{...row.bounds, elf_sha256: row.elf_sha256}),
    'image identity');
    if (profile !== 'auto') {
      const hashes = row.rebuilt;
      check(keys(hashes,['bin','hex','elf','map'].map(k => 'SiANT_H723ZE.'+k)) &&
        Object.values(hashes).every(sha) && hashes['SiANT_H723ZE.elf'] === row.elf_sha256 &&
        hashes['SiANT_H723ZE.bin'] === snapshot.images.find(i => i.name === name)?.sha256, 'BIN binding');
      if (profile === 'ospi') check(same(linux.projects.find(p => p.rx === rx)?.rebuilt, hashes), 'OSPI');
      if (suite.available) {
        const item = suite.groups[profile].find(r => r.settings.rx_stream === rx);
        const build = item.command ?? item.resource_build ?? item.board_build;
        check(['bin','hex','elf'].every(ext => build[ext+'_sha256'] === hashes['SiANT_H723ZE.'+ext]) &&
          item.project.map_sha256 === hashes['SiANT_H723ZE.map'] &&
          item.project.flash_bytes === row.bounds.flash_end - 0x08000000, 'project binding');
      }
    } else check(!row.rebuilt, 'temporary');
    result[name] = { key, ...imageLayout(row) };
  }
  const all = Object.values(result);
  check(all.reduce((n,r) => n + r.sections.length, 0) === summary.allocated_sections &&
    all.reduce((n,r) => n + r.rejected, 0) === summary.faults_rejected, 'audit counts');
  return result;
}
