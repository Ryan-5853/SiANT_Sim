import { check, nonnegative, object } from './report-files.mjs';

// Adjustable ISA 0.1 CPU arithmetic pairs. Coverage counts profile entries,
// not instructions sampled from a trace. Link costs remain synthetic.
const formats = new Map([
  [18, [0]], [19, [0]], [32, [1,2]], [33, [1,2]], [34, [1,2]], [35, [1,3]],
  [36, [1]], [37, [1]], [38, [1]], [39, [1]], [40, [1]], [41, [1]], [42, [2]],
  [43, [2,3]], [44, [1]], [45, [1]], [46, [4]],
]);
const pairs = [...formats.values()].reduce((n, list) => n + list.length, 0);
const ppm = n => nonnegative(n) && n > 0 && n <= 100000000;
const cycles = n => nonnegative(n) && n <= 0xffffffff;

export function costModel(manifest) {
  const { hardware, source, cost_profile: profile, cost_defaults: defaults } = manifest;
  const cost = hardware.cost;
  check(source?.measured_hardware === false &&
    ['command', 'data', 'control', 'ddr'].every(k => source[k] === 'synthetic'), 'source');
  const timing_sources = { cpu: source.cpu, command: source.command, data: source.data,
    control: source.control, ddr: source.ddr };
  if (cost?.profile !== 'external-v0.1') {
    check(source.cpu === 'synthetic' && profile == null && defaults == null &&
      (!cost || (cost.profile === 'synthetic-v0.1' && cycles(cost.dispatch_cycles))), 'source.cpu');
    return { timing_sources };
  }
  check(object(defaults) && source.cpu === profile?.source, 'cost_profile');
  return { timing_sources, ...externalProfile(profile, defaults) };
}

export function externalProfile(profile, defaults) {
  check(object(profile) && profile.schema_version === '0.1' && ['synthetic','fitted'].includes(profile.source) &&
    typeof profile.id === 'string' && profile.id.length > 0 &&
    cycles(profile.dispatch_cycles) && ppm(profile.axi_cycles_per_byte_ppm) && ppm(profile.dtcm_cycles_per_byte_ppm),
  'cost_profile');
  // A standalone fit has no manifest. Its unlisted operations inherit the
  // simulator's fixed defaults. A run must supply and validate its own list.
  const standalone = defaults === undefined;
  if (standalone) defaults = { profile: 'synthetic-v0.1', scale_ppm: 1000000, extra_cycles: 0, ops: [] };
  check(object(defaults) && defaults.profile === 'synthetic-v0.1' && defaults.scale_ppm === 1000000 &&
    defaults.extra_cycles === 0, 'cost_defaults');
  const seen = new Set();
  function normalize(list, fallback) {
    check(Array.isArray(list) && list.length <= pairs, 'cost.ops');
    return list.map(row => {
      check(object(row) && formats.get(row.op)?.includes(row.fmt), 'cost.op_fmt');
      const { op, fmt } = row;
      const key = op + '/' + fmt;
      check(!seen.has(key), 'cost.duplicate');
      seen.add(key);
      if (fallback) {
        check(row.scale_ppm == null && row.extra_cycles == null, 'cost_defaults.ops');
        return { op, fmt };
      }
      check(ppm(row.scale_ppm) && cycles(row.extra_cycles), 'cost.factor');
      return { op, fmt, scale_ppm: row.scale_ppm, extra_cycles: row.extra_cycles };
    }).sort((a,b) => a.op - b.op || a.fmt - b.fmt);
  }
  const ops = normalize(profile.ops, false);
  if (standalone) {
    for (const [op, formatsForOp] of formats) for (const fmt of formatsForOp) {
      if (!seen.has(op + '/' + fmt)) defaults.ops.push({ op, fmt });
    }
  }
  const inherited = normalize(defaults.ops, true);
  check(seen.size === pairs, 'cost.coverage');
  // Never follow the original profile path or echo arbitrary provenance text.
  return {
    cost_profile: {
      profile: 'external-v0.1', source: profile.source, combinations: pairs,
      id: /^[\p{L}\p{N}_-][\p{L}\p{N}_. -]{0,95}$/u.test(profile.id) ? profile.id : null,
      dispatch_cycles: profile.dispatch_cycles, axi_cycles_per_byte_ppm: profile.axi_cycles_per_byte_ppm,
      dtcm_cycles_per_byte_ppm: profile.dtcm_cycles_per_byte_ppm, ops,
    },
    cost_defaults: {
      profile: defaults.profile, scale_ppm: defaults.scale_ppm, extra_cycles: defaults.extra_cycles, ops: inherited,
    },
  };
}
