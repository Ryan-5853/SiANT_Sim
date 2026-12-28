import { isDeepStrictEqual as same } from 'node:util';
import { check, nonnegative, object, readJSON, inChild, inDirectory } from './report-files.mjs';
import { reviewMemory } from './resource-memory.mjs';

// Supplied by release review. No HTTP/CLI trust overrides.
const resourceReviewSha256 = '543a9ee07f5a8fd6bccd73173cfdfc9a3559ed2af5396fe51baa3399980cb083';
const files = {
  routes: { 'summary.json': 4096, 'snapshots.json': 384*1024, 'exact.json': 64*1024 },
  memory: { 'summary.json': 16*1024, 'evidence.json': 128*1024 },
};
const sha = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s);
const commit = s => typeof s === 'string' && /^[0-9a-f]{40}$/.test(s);
const word = n => nonnegative(n) && n <= 0xffffffff;
const matches = (item, fields) => Object.entries(fields).every(([k,v]) => same(item?.[k],v));
const keys = (obj, names) => object(obj) && same(Object.keys(obj).sort(), [...names].sort());
const families = ['commands','ram','boards','ospi','native','native-ram'];
const uart = { PD8: 'USART3_TX', PD9: 'USART3_RX' };
const ospi = { PD11: 'IO0', PD12: 'IO1', PE2: 'IO2', PD13: 'IO3',
  PE7: 'IO4', PE8: 'IO5', PE9: 'IO6', PE10: 'IO7', PF10: 'CLK', PG6: 'NCS' };
const stages = ['boot','transmitting','dma_complete','uart_complete'];

function candidates(pins) {
  const pads = new Map(), byAf = new Set();
  check(Array.isArray(pins) && pins.length === 67, 'pin table');
  const rows = pins.map(({pin, package_pin, signal, af}) => {
    check(typeof pin === 'string' && /^P[A-G](?:[0-9]|1[0-5])$|^PC[23]_C$/.test(pin) &&
      nonnegative(package_pin) && package_pin > 0 && package_pin <= 144 &&
      nonnegative(af) && af < 16 && typeof signal === 'string' &&
      /^(?:USART3_(?:TX|RX)|OCTOSPIM_P[12]_(?:N?CLK|DQS|NCS|IO[0-7]))$/.test(signal) &&
      (!pads.has(pin) || pads.get(pin) === package_pin) && !byAf.has(pin+'/'+af), 'package pin');
    pads.set(pin, package_pin);
    byAf.add(pin+'/'+af);
    return { pin, package_pin, signal, af };
  });
  check(pads.size === 58 && new Set(pads.values()).size === pads.size &&
    same(rows.filter(p => p.signal.startsWith('USART')).map(p => p.pin+'/'+p.signal+'/'+p.af).sort(),
      ['PB10/USART3_TX/7','PB11/USART3_RX/7','PC10/USART3_TX/7','PC11/USART3_RX/7',
        'PD8/USART3_TX/7','PD9/USART3_RX/7']), 'package map');
  return rows;
}

// Decode the sampled MODER and AFR bits, not just the assignment labels.
// No data about a port outside the capture is inferred from its omission.
function mux(gpio, pins, expected, ports) {
  check(keys(gpio,[...ports]), 'capture');
  const selected = {};
  for (const {pin,af,signal} of pins) {
    const bank = gpio[pin[1]];
    if (!bank) continue;
    const bit = Number.parseInt(pin.slice(2),10);
    const afr = bit < 8 ? bank.AFRL : bank.AFRH;
    check(word(afr) && word(bank.MODER), 'GPIO register');
    if (((bank.MODER >>> (2*bit)) & 3) === 2 && ((afr >>> (4*(bit%8))) & 15) === af) {
      selected[pin] = signal;
    }
  }
  check(same(selected,expected), 'GPIO assignment');
}

function stream(raw, request, active, address, count) {
  check(word(raw.CR) && raw.MUX === request && raw.NDTR === count &&
    !!(raw.CR & 1) === active && raw.PAR === (address ? 0x40004824 + (request === 46 ? 4 : 0) : 0) &&
    raw.M0AR === address && raw.M1AR === 0 && raw.FCR === 0, 'DMA state');
  return { active, request, count, peripheral: raw.PAR, buffer: address, cr: raw.CR };
}

export function reviewStage(image, stage, observation, pins) {
  const { kind, rx, name, states } = image;
  const native = kind === 'native' || kind === 'native-ram';
  const runtime = kind !== 'boards' && kind !== 'ospi';
  const ports = native ? 'ABCD' : 'ABCDEFG';
  const assignments = { ...uart };
  if (kind === 'ospi') for (const [pin,suffix] of Object.entries(ospi)) {
    assignments[pin] = 'OCTOSPIM_P1_' + suffix;
  }
  const rejected = {
    idle_alias: 14, request_bit7: 2, sync: 2, uart_extra: 4, uart_missing: 2,
    ospi_extra: native ? 32 : kind === 'ospi' ? 51 : 61,
    ...(native && { unobserved_port: 3 }), ...(kind === 'ospi' && { ospi_missing: 10 }),
  };
  check(matches(observation, { image: name, stage, captured_ports: ports, assignments,
    requests: { [rx]:45, 1:46 }, rejected }), 'assignment scope');
  const {gpio, dma, uart: u, irq} = states[stage];
  mux(gpio,pins,assignments,ports);
  check(keys(dma, Array.from({length:16},(_,i) => String(i))), 'DMA streams');
  for (const [n, item] of Object.entries(dma)) {
    if (![rx,1].includes(Number(n))) check(item.MUX === 0 && word(item.CR) && !(item.CR & 1), 'idle stream');
  }
  const tx = stage === 'transmitting';
  const receive = stream(dma[rx],45,runtime,runtime ? 0x30004000 : 0, runtime ? (stage === 'boot' ? 2048 : 1996) : 0);
  const send = stream(dma[1],46,tx,native || stage !== 'boot' ? 0x30004800 : 0,tx ? 52 : 0);
  check(same(u,{ BRR:40, CR1: !native && stage === 'dma_complete' ? 77 : 13,
    CR2:0, CR3: !runtime ? 0 : native || tx ? 193 : 65, PRESC:0 }), 'USART3');
  const active = [11+rx,12,39];
  check(irq.vtor === 0x08000000 && irq.primask === 0 && irq.faultmask === 0 && irq.basepri === 0 &&
    active.every(n => irq.priority[n] === 80 && irq.writes.some(item =>
      item.address === 0xe000e100 + 4*Math.floor(n/32) && word(item.mask) && (item.mask & (1 << (n%32))))),
  'interrupts');
  return { stage, receive, send, uart: { brr:u.BRR, cr1:u.CR1, cr3:u.CR3 } };
}

function routes(index, summary, snapshot, exact) {
  const scope = { hardware_verified:false, deployable:false, external_access:false };
  check(matches(summary, { ...scope, scope:'synthetic_mmio', ok:true, errors:[], images:12, mmio_stages:36,
    snapshots_sha256:index.files['routes/snapshots.json'], flashed:false, decoder_cases:62, tx_guard_cases:40 }) &&
    matches(snapshot,{ ...scope, scope:'synthetic_mmio', archive:summary.archive }) &&
    summary.archive.rebuilt === 8 && sha(summary.archive.acceptance_sha256) && sha(snapshot.wheel_sha256) &&
    matches(exact,{ ...scope, schema_version:1, kind:'siant-h723-route-assignments', mmio:'synthetic',
      ok:true, original:summary, request_mask:255, physical_protocol:null, host_release_allowed:false, flashed:false }),
  'register scope');
  const pins = candidates(exact.pins), counts = {};
  check(Array.isArray(snapshot.images) && snapshot.images.length === 12 &&
    Array.isArray(snapshot.negative_checks) && snapshot.negative_checks.length === 62 &&
    Array.isArray(exact.observations) && exact.observations.length === 36, 'stage count');
  const rows = [];
  for (const kind of families) for (const rx of [0,2]) {
    const name = kind+'-rx'+rx;
    const source = snapshot.images.find(r => r.name === name);
    const required = ['boards','ospi'].includes(kind) ? ['boot'] : stages;
    check(matches(source,{ rx, kind, cpu:10 }) && sha(source.sha256) && keys(source.states,required), 'snapshot');
    const history = required.map(stage => {
      const obs = exact.observations.find(x => x.stage === stage && x.image === name);
      const state = reviewStage(source,stage,obs,pins);
      for (const [key,n] of Object.entries(obs.rejected)) counts[key] = (counts[key] ?? 0) + n;
      return state;
    });
    const boot = exact.observations.find(r => r.image === name && r.stage === 'boot');
    rows.push({ name, kind, rx, bin_sha256: source.sha256, stages: history, rejected: boot.rejected,
      ports: boot.captured_ports, assignments: boot.assignments });
  }
  check(same(counts,exact.rejected) && snapshot.negative_checks.every(item =>
    typeof item.field === 'string' && rows.some(r => r.name === item.image)), 'rejection counts');
  return { rows, pins, rejected: counts };
}

export function loadResourceReview(path, suite) {
  if (path === undefined) return null;
  return inDirectory(path, root => {
    const digests = new Map();
    const index = readJSON(root,'index.json',4096,digests);
    const indexHash = digests.get('index.json');
    check(sha(resourceReviewSha256) && indexHash === resourceReviewSha256 &&
      index.schema === 'siant.h723.resources.v1' && index.hardware_observed === false &&
      commit(index.memory_commit) && commit(index.routes_commit) && object(index.files) &&
      Object.keys(index.files).length === 5, 'resource index');
    // Read only fixed paths from the launch-time directory, never a
    // relative path supplied in a JSON field or by a browser.
    function read(group) {
      return inChild(root,group,dir => Object.entries(files[group]).map(([name,max]) => {
        const value = readJSON(dir,name,max,digests);
        check(digests.get(name) === index.files[group+'/'+name], 'file digest');
        return value;
      }));
    }
    const [summary,snapshot,exact] = read('routes');
    const [brief,evidence] = read('memory');
    return resourceView(index,indexHash,summary,snapshot,exact,brief,evidence,suite);
  });
}

// Pure normalization for already-decoded input. File registration and
// digest checks happen only in loadResourceReview, before publication.
export function resourceView(index,indexHash,summary,snapshot,exact,brief,evidence,suite) {
  const { rows,pins,rejected } = routes(index,summary,snapshot,exact);
  const memory = reviewMemory(brief,evidence,index,suite,snapshot);
  return {
    schema:index.schema, index_sha256:indexHash, files:index.files, acceptance_sha256:summary.archive.acceptance_sha256,
    routes_commit:index.routes_commit, memory_commit:index.memory_commit, suite_bound:suite.available === true,
    simulated:true, hardware_observed:false, hardware_verified:false, deployable:false, host_release_allowed:false,
    flashed:false, exec_on_target:false, external_access:false, physical_protocol:null, stack_peak_bytes:null,
    device:brief.device, package:evidence.linux.package, partition:brief.partition,
    counts:{ snapshots:summary.mmio_stages, decoder:summary.decoder_cases, tx_guard:summary.tx_guard_cases,
      sections:brief.allocated_sections, faults:brief.faults_rejected, overflow:brief.linker_one_byte_rejections },
    rejected, pins, rows, memory,
  };
}
