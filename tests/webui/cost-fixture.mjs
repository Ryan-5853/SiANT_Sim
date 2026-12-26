import { fixture } from './report-fixture.mjs';

export function costFixture(t, source = 'synthetic') {
  const f = fixture(t);
  const combinations = [
    [18,0],[19,0],[32,1],[32,2],[33,1],[34,1],[34,2],[35,1],[35,3],[36,1],
    [37,1],[39,1],[40,1],[41,1],[42,2],[43,2],[43,3],[44,1],[45,1],[46,4],
  ];
  f.manifest.hardware.cost = { profile: 'external-v0.1', file: '/private/cost.json' };
  f.manifest.source.cpu = source;
  f.manifest.cost_profile = {
    schema_version: '0.1', id: 'cpu-example', source, provenance: '/private/path',
    dispatch_cycles: 57, axi_cycles_per_byte_ppm: 1250000, dtcm_cycles_per_byte_ppm: 333333,
    ops: [{ op: 33, fmt: 2, scale_ppm: 1500000, extra_cycles: 31 },
      { op: 38, fmt: 1, scale_ppm: 1250000, extra_cycles: 11 }],
  };
  f.manifest.cost_defaults = {
    profile: 'synthetic-v0.1', scale_ppm: 1000000, extra_cycles: 0,
    ops: combinations.map(([op,fmt]) => ({ op,fmt })),
  };
  f.write();
  return f;
}
