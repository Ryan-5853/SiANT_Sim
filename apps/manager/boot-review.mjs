import { createHash } from 'node:crypto';
import { isDeepStrictEqual as same } from 'node:util';
import { hasEntry, inChild, parseObject, readBytes } from './report-files.mjs';

// Independent release pins: edges, tiny, smol0, smol2. The three summaries in
// turn authenticate the detailed execution records and exact checkpoint bytes.
const bootSha256 = {
  edges: 'c9b8ed53347be36959bbcdd238ecdc5d5e5b648a615e01b0b2484435e15e918f',
  tiny: 'a7eaa0c4cb63ecdf6482e0f3297e0c2385d5365c7c8189c0059fb4ad46317a7b',
  smol0: '41ded446f7a76ad47dcdd023a81ba69c7d0ab93c2babb28ba2dca50c0260dbd6',
  smol2: '84582234587e86dcdaadbfd1afb1ec637f670027522fbdf4c9fca0f99a01f8ae'
};
const archive = '5fe02d5';
const scope = {
  schema_version: 1, kind: 'siant-auto19-cpu', firmware: 'test_only', cpu: 'Cortex-M7', nodes: 4,
  startup: 'generated_Reset_Handler_from_vectors', original_main: false, handoff: 'generated_main_call',
  program_counter_handoff: false, fixture_input: 'synthetic_five_u32_before_fixture_start',
  node_identity: 'simulated_roster', reset_model: 'cpu_and_synthetic_peripherals_only_retained_sram_and_peer',
  memory: 'h723ze_512k', code_base: 0x08000400, flash_limit_exclusive: 0x08080000,
  stack_worst_case: null, irq_stacking: false, irq_delivery: 'manual_from_vector_table',
  mmio: 'synthetic', control_peer: 'host_c', ddr: 'host_c', norm_policy: 'stream',
  grant: 'model_hook_after_16_startup_frames', controller: 'OCTOSPI1', kernel_hz: 260000000,
  nominal_bus_hz: 65000000, prescaler: 4, device_bits: 19, wire_address_bits: 24,
  mdma_channel: 0, mdma_request: 22, ospi_mdma_callbacks: 'foreground',
  measured_bandwidth: null, physical_protocol: null, external_access: false,
  hardware_verified: false, host_release_allowed: false, deployable: false, flashed: false,
};
const budget = { TABLE: [0x08000000,1024], FLASH: [0x08000400,523264], DTCM: [0x20000000,98304],
  SYS: [0x20018000,16384], STACK: [0x2001c000,16384], AXI: [0x24000000,327680], DMA: [0x30004000,16384] };
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const digest = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s);
const positive = n => Number.isSafeInteger(n) && n > 0;
const sum = list => list.reduce((a,b) => a + b, 0);
const matches = (obj, expected) => Object.entries(expected).every(([k,v]) => same(obj?.[k], v));

function check(ok, why) {
  if (!ok) throw new Error('启动归档核对失败（' + why + '）');
}

function report(dir, file, hash, kib) {
  const bytes = readBytes(dir, file, kib * 1024);
  check(digest(hash) && sha(bytes) === hash, file + ' SHA-256');
  return parseObject(new TextDecoder('utf-8', { fatal: true }).decode(bytes), file);
}

// A linker's one-byte overflow probe is relative to physical capacity.
// The CPU model also reserves its own four-byte return address in Flash.
export function verifyLinkRegions(edge, row) {
  check(edge?.model_return_reserved === 4 && edge.rx === row.rx && digest(edge.elf_sha256) &&
    row.elf_sha256 === edge.elf_sha256 && Object.keys(edge.regions ?? {}).length === 7 &&
    Object.keys(row.regions ?? {}).length === 7, '区域与 ELF');
  const regions = {};
  for (const [name, [base,capacity]] of Object.entries(budget)) {
    const r = edge.regions[name], used = r?.used, free = capacity - used;
    check(positive(used) && free >= 0 && r.base === base && r.capacity === capacity &&
      r.rejected_added === free + 1 && r.safe_added === free - (name === 'FLASH' ? 4 : 0) && r.safe_added >= 0 &&
      same(row.regions[name], { start: base, end: base + capacity, used, free }), name + ' 链接边界');
    regions[name] = { base, capacity, used, safe_added: r.safe_added, rejected_added: r.rejected_added };
  }
  const { TABLE, FLASH, STACK, DTCM } = regions;
  const payload = TABLE.used + FLASH.used, end = FLASH.base + FLASH.used;
  check(STACK.used === STACK.capacity && DTCM.used === DTCM.capacity &&
    digest(row.flash?.mapping_sha256) && same(row.flash, { mapping_sha256: row.flash.mapping_sha256,
      payload, end, high_water: end - TABLE.base, vector_gap: TABLE.capacity - TABLE.used,
      return_slot: 4, tail: FLASH.capacity - FLASH.used, usable_tail: FLASH.safe_added,
    }), 'Flash 高水位、向量空洞与返回位');
  return regions;
}

// Cross-check mapped addresses against the recorded, unpadded ELF sections.
// .data lives in SYS at runtime and contributes its initial bytes to Flash.
function verifySections(sections, startup, regions) {
  const layout = { TABLE: ['.isr_vector'], FLASH: ['.text','.init_array','.fini_array'],
    DTCM: ['.dtcm_pool'], SYS: ['.data','.bss'], STACK: ['.stack'], AXI: ['.axi_pool','.valid'],
    DMA: ['.dma_rx','.dma_tx'] };
  check(Object.keys(sections).length === Object.values(layout).flat().length, 'ELF 段数');
  for (const [name, parts] of Object.entries(layout)) {
    const { base, used } = regions[name];
    let cursor = base;
    for (const part of parts) {
      const section = sections[part];
      const noload = name !== 'TABLE' && name !== 'FLASH' && part !== '.data';
      check(section?.base === cursor && positive(section.bytes) && section.noload === noload, part + ' 地址或长度');
      cursor += section.bytes;
    }
    if (name === 'FLASH') {
      check(startup._sidata === cursor, '.data 加载地址');
      cursor += sections['.data'].bytes;
    }
    check(cursor === base + used, name + ' ELF 段占用');
  }
  check(matches(startup, {
    _sdata: regions.SYS.base, _edata: sections['.bss'].base,
    _sbss: sections['.bss'].base, _ebss: regions.SYS.base + regions.SYS.used,
    _stack_bottom: regions.STACK.base, _estack: regions.STACK.base + regions.STACK.used,
    g_pfnVectors: regions.TABLE.base, lab_axi: regions.AXI.base,
  }), '启动符号地址');
}

// Recreate test_auto19.common(), whose Python JSON representation sorts
// string keys lexically (including the numeric operation names).
function commonReference(source) {
  const copy = structuredClone(source);
  delete copy.identity_checks;
  const stats = copy.arm.observations ?? copy.arm;
  const hal = stats.hal19;
  for (const k of ['elf_sha256','handoff','node_id_source']) delete hal[k];
  for (const k of ['uart_rx_stream','uart_resource_sha256']) delete stats[k];
  for (const node of hal.nodes) {
    for (const k of ['uart_rx_stream','enabled','irq_calls','interrupts','memory','boot']) delete node[k];
  }
  const lexical = (_, v) => v && typeof v === 'object' && !Array.isArray(v) ?
    new Proxy(v, { ownKeys: target => Object.keys(target).sort() }) : v;
  return sha(JSON.stringify(copy, lexical, 2) + '\n');
}

function nodeProof(node, id, route, row, minDepth) {
  const { boot, memory } = node, { sequence, vectors, sections } = route;
  check(node.node_id === id && node.uart_rx_stream === row.rx && node.diagnostic?.[1] === id &&
    matches(boot, { node: id, reason: 'power_on', outcome: 8, starts: 1, unset_rejected: true,
      input_words: [id,0,1,2,3], pc: route.entry, msp: vectors['0'], vtor: budget.TABLE[0],
      main_lr: sequence.reset_call + 5, activation_pc: sequence.gate }) &&
    boot.calls?.[0]?.function === 'fixture_start' && boot.calls[0].lr === sequence.gate_call + 5 &&
    boot.calls.at(-1).function === 'hal_service' && boot.init[0] === 'Reset_Handler' && boot.init.includes('main') &&
    boot.copy_words * 4 === sections['.data'].bytes && boot.zero_words * 4 === sections['.bss'].bytes,
    '向量启动、临时 main 与节点名册');
  const trace = memory.store_trace, stack = row.regions.STACK;
  check(memory.flash_sha256 === row.flash.mapping_sha256 && memory.node === id &&
    memory.exception_stacking === false && memory.worst_case_bytes === null && trace.stack_peak_bytes === null &&
    trace.bottom === stack.start && trace.top === stack.end && trace.reserved === stack.used &&
    trace.min_traced_depth === minDepth && positive(trace.observed_stores) &&
    trace.deepest_store === row.deepest_stores[id] && trace.deepest_store >= minDepth &&
    trace.deepest_store <= trace.reserved && positive(node.calls?.fw_kernel) && node.calls.fw_kernel === row.kernels[id],
    '内核调用与栈写入观测');
}

function inspectRoute(row, route, edge, model, tiny, inputs) {
  const { audit, vectors, result, sections } = route;
  const regions = verifyLinkRegions(edge, row);
  verifySections(sections, audit.startup, regions);
  const insertion = audit.insertion, { arm, c } = result;
  check(route.rx === row.rx && route.elf_sha256 === edge.elf_sha256 &&
    route.files['fixtures/port.elf'] === edge.elf_sha256 && route.prior_elf_sha256 !== edge.elf_sha256 &&
    row.vectors_sha256 === audit.vectors_sha256 && digest(row.vectors_sha256) &&
    same(row.flash, audit.flash) && same(row.regions, audit.regions) &&
    vectors['0'] === row.regions.STACK.end && vectors['1'] === route.entry && route.entry % 2 === 1 &&
    audit.vector_words * 4 === regions.TABLE.used &&
    insertion.offset === row.insertion_offset && insertion.bytes === 56 && insertion.line === 105 &&
    insertion.addition === '  extern void fixture_start(void);\r\n  fixture_start();\r\n' &&
    insertion.modified_object_sha256 === route.linked_objects['main.c.obj'] &&
    insertion.original_object_sha256 === route.original_objects['main.c.obj'] &&
    insertion.original_object_sha256 !== insertion.modified_object_sha256 &&
    insertion.rejected_changes.length === row.rejected_changes && row.rejected_changes === 6 &&
    audit.rejected.length === row.rejected_layout && row.rejected_layout === 14, '链接映像与临时调用点');
  const ids = inputs.steps.map(s => s.input_id), outputs = tiny ? model.short.generated_ids : [];
  check(same(row.top1, inputs.steps.map(s => s.top1)) && same(row.generated_ids, outputs) &&
    [arm, c].every(peer => matches(peer, { input_ids: ids, generated_ids: outputs, steps: inputs.steps,
      checkpoints_sha256: inputs.hash })) &&
    matches(route.inputs, { model: tiny ? 'tiny-dense' : 'smollm2', image_sha256: model.image_sha256,
      precision: 'w4a8', schedule: 'paired' }) &&
    (tiny ? matches(route.inputs, { prompt_ids: [2,5,7], max_new_tokens: 3 }) &&
      matches(route.reference, { numeric_valid: true, first_mismatch: null, predictions: row.top1 }) :
      matches(route.inputs, { input_id: 504, past: 0, count: 1, rx: row.rx }) && route.reference.prefill_only === true),
    '宿主 C、M7 与输入范围');
  const stats = arm.observations ?? arm, hal = stats.hal19;
  const minDepth = tiny ? 1 : 1864;
  check(matches(stats, { cpu_model: 10, cpu: 'cortex-m7', mmio: 'synthetic', deployable: false,
    uart_rx_stream: row.rx, dma_commits: row.commits, dma_segments: row.segments, arm_frames: row.mcu_frames }) &&
    matches(hal, { entry: 'vector', startup: true, handoff: scope.handoff, node_id_source: scope.node_identity,
      hardware_verified: false, external_access: false, deployable: false, physical_protocol: null,
      elf_sha256: edge.elf_sha256 }) && [hal.nodes, row.kernels, row.deepest_stores].every(a => a?.length === 4) &&
    [row.commits,row.segments,row.mcu_frames].every(positive) && row.commits === sum(hal.nodes.map(n => n.commits)) &&
    row.segments === sum(hal.nodes.map(n => n.segments)), '四个 M7 软件实例与传输计数');
  hal.nodes.forEach((n,i) => nodeProof(n, i, route, row, minDepth));
  check(row.identity_cases === (tiny ? 5 : 0) && row.transfer_cases === (tiny ? 3 : 0) &&
    Object.keys(result.identity_checks).length === row.identity_cases &&
    Object.keys(result.negatives).length === row.transfer_cases &&
    commonReference(result) === row.common_reference_sha256, '诊断范围与共同执行摘要');
  if (tiny) {
    ['missing','bad_slot','bad_id','duplicate','wrong_slot'].forEach((k,i) => {
      check(matches(result.identity_checks[k], { expected: i+1, observed: i+1, io: {}, irq: {} }), '身份拒绝');
    });
    for (const [k,code] of [['denied',14],['short',14],['stale',11]]) {
      const evidence = result.negatives[k];
      check(evidence?.code === code && evidence.peer?.dma_commits === 0, '传输拒绝');
    }
  }
  const { rx, elf_sha256, vectors_sha256, flash } = row;
  return { rx, elf_sha256, vectors_sha256, flash, regions, insertion_line: insertion.line,
    insertion_bytes: insertion.bytes, reset_pc: route.entry, initial_msp: vectors['0'] };
}

function readCase(dir, name, pin, edges, cases) {
  const tiny = name === 'tiny', key = tiny ? 'tiny-dense-w4a8' : 'canonical-w4a8';
  const model = cases.get(key), row = report(dir, 'summary.json', pin, 16);
  const proof = report(dir, 'evidence.json', row.evidence_sha256, 256);
  const vendor = proof.linux, bytes = tiny ? 8960 : 588288;
  check(model && matches(row, scope) && matches(proof, scope) && proof.original_file_compared === true &&
    matches(vendor, { archived_images_executed: false, scope: 'two_ospi_projects_only',
      part: 'STM32H723ZET6', package: 'LQFP144' }) && digest(vendor.acceptance_sha256) &&
    matches(row, { ok: true, model: tiny ? 'tiny-dense' : 'smollm2', precision: 'w4a8', schedule: 'paired',
      image_sha256: model.image_sha256, bytes }), 'CPU、硬件边界与模型范围');
  const data = readBytes(dir, 'checkpoints.bin', bytes);
  const paired = model.short.schedules.find(s => s.schedule === 'paired');
  const steps = model.short.steps.slice(0, tiny ? 5 : 1).map((s,i) => ({ ...s, batches: paired.batches[i] }));
  const hash = tiny ? model.short.checkpoints_sha256 : steps[0].sha256;
  check(data.length === bytes && row.checkpoints_sha256 === hash && sha(data) === hash &&
    steps.length === (tiny ? 5 : 1) && sum(steps.map(s => s.bytes)) === bytes, '检查点文件');
  let offset = 0;
  for (const step of steps) {
    check(sha(data.subarray(offset, offset + step.bytes)) === step.sha256, '逐步回读');
    offset += step.bytes;
  }
  const streams = tiny ? [0,2] : [name === 'smol0' ? 0 : 2];
  check(same(row.routes?.map(r => r.rx), streams) && same(proof.routes?.map(r => r.rx), streams), '路由顺序');
  return row.routes.map((r,i) => {
    const route = inspectRoute(r, proof.routes[i], edges[r.rx / 2], model, tiny, { steps, hash });
    const { generated_ids, top1, deepest_stores, kernels, commits, segments, mcu_frames,
      common_reference_sha256, identity_cases, transfer_cases } = r;
    return { route, acceptance: vendor.acceptance_sha256, run: {
      key, rx: r.rx, summary_sha256: pin, evidence_sha256: row.evidence_sha256, checkpoints_sha256: hash,
      bytes, image_sha256: row.image_sha256, input_ids: steps.map(s => s.input_id), generated_ids, top1,
      deepest_stores, kernels, commits, segments, mcu_frames, common_reference_sha256, identity_cases,
      transfer_cases, min_traced_depth: tiny ? 1 : 1864,
    } };
  });
}

export function verifyBootReview(dir, cases, pins) {
  const edge = report(dir, 'edges.json', pins?.edges, 8);
  check(matches(edge, { schema: 'siant-autoboot-link-v1', deployable: false, flashed: false,
    hardware_verified: false }) && same(edge.routes?.map(r => r.rx), [0,2]) &&
    edge.routes[0].elf_sha256 !== edge.routes[1].elf_sha256, '链接报告');
  const rows = ['tiny','smol0','smol2'].flatMap(name =>
    inChild(dir, name, child => readCase(child, name, pins[name], edge.routes, cases)));
  check(rows.every(r => r.acceptance === rows[0].acceptance) &&
    [0,1].every(i => same(rows[i].route, rows[i+2].route)) &&
    [0,2].every(i => rows[i].run.common_reference_sha256 === rows[i+1].run.common_reference_sha256),
    '跨模型映像或跨通路执行不一致');
  const boundary = { archive, schema: edge.schema, base_archive: '0aaad35', timed: false,
    deployable: false, hardware_verified: false, flashed: false, edge_sha256: pins.edges };
  const view = { ...scope, ...boundary, acceptance_sha256: rows[0].acceptance,
    routes: rows.slice(0, 2).map(r => r.route), runs: rows.map(r => r.run) };
  return { index: { ...boundary, sha256: sha(JSON.stringify(view)) }, view };
}

export function loadBootReview(root, cases) {
  if (!hasEntry(root, archive)) return null;
  return inChild(root, archive, dir => verifyBootReview(dir, cases, bootSha256));
}
