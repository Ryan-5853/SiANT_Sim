import { createHash } from 'node:crypto';
import { isDeepStrictEqual as equal } from 'node:util';
import { check, nonnegative, object, readJSON } from './report-files.mjs';

// Independent constants from check_qwen_greedy_512.py at 7fe1345. The two
// dictionaries are hashed in canonical order. No script or weight is opened.
const source = '669349f92469b36f0d99d8b88fef54b910ff79e07623892714618c44c98699ee';
const scripts = 'f34afd465a89ad6f1ecd937c1755652ad5d08eee43c7ddd4991249b49fa74a8b';
const prompt = [760, 6511, 314, 9338, 369];
const variants = {
  w8a8: {
    images: '2f5f093ffdd2585367a345bc1b663716c6121de7b1a6e5ba5669f2593a5f5669',
    short: 'fe7228a126a629851b141bfa7e8c9a34973d0d9e5e2e4d7be4a47947ab1e1edd',
    weight: 756481536, allocation: { 8: 798217856, 512: 810733184 },
  },
  w4a8: {
    images: '1fc6eb4dc876a853d9673fb50b0aa1523d3d770e4254725440eac181e5be5001',
    short: '442c472cd32d4209f69971060cf5611cfd1c30dbf7817356a3f24fdfcffccd97',
    weight: 507674112, allocation: { 8: 549410432, 512: 561925760 },
  },
};
const digest = text => typeof text === 'string' && /^[0-9a-f]{64}$/.test(text);
const vocab = 248320;
const rowBytes = 4 * vocab;

function fingerprint(record, ending = '') {
  const sorted = JSON.stringify(record, (_, value) => object(value)
    ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]])) : value);
  const ascii = sorted.replace(/[\u007f-\uffff]/g, ch => '\\u' + ch.charCodeAt(0).toString(16).padStart(4, '0'));
  return createHash('sha256').update(ascii + ending).digest('hex');
}

function checkSteps(ref, run) {
  check(Array.isArray(ref.steps) && ref.steps.length === run.positions, 'qwen.trace.steps');
  for (const [i, step] of ref.steps.entries()) {
    check(step?.position === i && step.top1 === run.top1[i] && nonnegative(step.top2) &&
      step.top2 < vocab && step.top2 !== step.top1 && digest(step.logits_sha256) &&
      typeof step.top2_values_f32le === 'string' && /^[0-9a-f]{16}$/.test(step.top2_values_f32le), 'qwen.trace.step');
    const pair = Buffer.from(step.top2_values_f32le, 'hex');
    const best = pair.readFloatLE(0), second = pair.readFloatLE(4);
    check(Number.isFinite(best) && Number.isFinite(second) &&
      (best > second || (best === second && step.top1 < step.top2)), 'qwen.trace.ranking');
  }
  check(Array.isArray(ref.cpu_only_state) && ref.cpu_only_state.length === 24, 'qwen.trace.state');
  for (const [i, entry] of ref.cpu_only_state.entries()) {
    const names = i % 4 === 3 ? ['k', 'v'] : ['conv', 'recurrent'];
    check(entry?.layer === i && Object.keys(entry).length === 3 && names.every(k => digest(entry[k])),
      'qwen.trace.state');
  }
}

// readOne has already checked the selected tokens, their feedback into the
// next inputs, EOS, layout bounds, device frames and aggregate DDR traffic.
export function greedyReference(dir, manifest, run, layout) {
  const hashes = new Map();
  const ref = readJSON(dir, 'reference.json', 1024 * 1024, hashes);
  const report_sha256 = hashes.get('reference.json');
  check(fingerprint(ref, '\n') === report_sha256, 'qwen.trace.encoding');
  const pin = variants[run.precision], n = run.positions, length = run.context;
  const selected = run.generated_ids.length;
  check([8, 512].includes(length) && n >= 8 && run.projection === 'group' && run.tile_cols === 32 &&
    run.interrupt === null && !manifest.wire_log && run.device.requests > 0 &&
    equal(run.prompt_ids, prompt) && [null, 248044].includes(run.eos_id) &&
    run.max_new_tokens === length - prompt.length + 1 && selected === n - prompt.length + 1 &&
    run.revision === '2fc06364715b967f1860aea9cf38778875588b17' && object(manifest.build), 'qwen.trace.run');
  check(run.weight_bytes === pin.weight && run.ddr_allocated_bytes === pin.allocation[length] &&
    run.kv_capacity_bytes === length * 24576 && run.recurrent_and_history_capacity_bytes === 40402944 &&
    equal(manifest.limits, { context: length, axi_bytes: 262144, dtcm_bytes: 98304, window_bytes: 65536,
      ddr_bytes: length === 512 ? pin.allocation[length] : 1073741824 }), 'qwen.trace.budget');
  for (const [name, start] of [['ddr', 0], ['axi', 0x1000000], ['dtcm', 0x2000000]]) {
    let end = start;
    for (const row of layout[name]) {
      check(row.address === end, 'qwen.trace.layout');
      end += Math.ceil(row.bytes / 32) * 32;
    }
    check(end === start + run[name === 'ddr' ? 'ddr_allocated_bytes' : name + '_reserved_bytes'], 'qwen.trace.layout');
  }
  const last = layout.ddr.at(-1);
  check(last.name === 'scratch.logits' && last.writable && last.bytes === rowBytes &&
    last.write_bytes === n * rowBytes, 'qwen.trace.scratch');
  check(ref.schema === 'siant-qwen-greedy-1' && ref.scope === 'bounded-text-logits-vs-self-fed-ordered-cpu' &&
    ref.native_comparison === false && ref.state_comparison === false && ref.v01_loadable === false &&
    ref.measured_hardware === false && ref.sim_time_ns === null && ref.numeric_valid === true &&
    ref.differing_binary32 === 0, 'qwen.trace.scope');
  check(equal(ref.run_sha256, { 'manifest.json': run.manifest_sha256, 'result.json': run.result_sha256,
    'layout.json': run.layout_sha256 }) && equal(ref.build, manifest.build) && equal(ref.limits, manifest.limits) &&
    ref.requests === run.device.requests && ref.model_id === manifest.model_id &&
    ['revision','precision','projection','prompt_ids','max_new_tokens','eos_id','positions','generated_ids',
      'input_ids','stop_reason','logits_sha256'].every(k => equal(ref[k], run[k])), 'qwen.trace.binding');
  check(ref.elements === n * vocab && ref.selections === selected && ref.fed_back_tokens === selected - 1 &&
    ref.last_generated_id === run.generated_ids.at(-1) && ref.last_selection_fed_back === false, 'qwen.trace.feedback');
  checkSteps(ref, run);
  check(object(ref.source_sha256) && fingerprint(ref.source_sha256) === source &&
    object(ref.scripts_sha256) && fingerprint(ref.scripts_sha256) === scripts &&
    fingerprint(manifest.images) === pin.images && ref.images_sha256 === pin.images &&
    ref.first_eight_logits_sha256 === pin.short && (n !== 8 || run.logits_sha256 === pin.short), 'qwen.trace.identity');
  return {
    schema: ref.schema, scope: ref.scope, report_sha256, elements: ref.elements, selections: selected,
    fed_back_tokens: ref.fed_back_tokens, last_selection_fed_back: false, archived_differing_binary32: 0,
    recomputed: false, raw_logits_checked: false, native_comparison: false, state_comparison: false,
    images_sha256: pin.images, first_eight_logits_sha256: pin.short,
  };
}
