import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const hash = data => createHash('sha256').update(data).digest('hex');
export function calibrationFixture(t, measured = false) {
  const base = fileURLToPath(new URL('./test-results/', import.meta.url));
  mkdirSync(base, { recursive: true });
  const directory = mkdtempSync(base + 'fit-');
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const id = 'lab-fixture';
  const provenance = '/private/notes';
  const profile = {
    schema_version: '0.1', id, provenance, source: measured ? 'fitted' : 'synthetic',
    dispatch_cycles: 2, axi_cycles_per_byte_ppm: 1500000, dtcm_cycles_per_byte_ppm: 500000,
    ops: [{ op: 33, fmt: 2, scale_ppm: 1250000, extra_cycles: 1 }],
  };
  const lines = ['id,group,split,unit,observed,predicted,error,count,bytes,change,arithmetic_base_cycles,axi_bytes,dtcm_bytes'];
  const groups = [];
  const add = (key, columns, predictions) => {
    const unit = key === 'data' ? 'ns' : 'cycles';
    const n = predictions.length;
    for (const [i, p] of predictions.entries()) {
      const split = i === n - 1 ? 'holdout' : 'train';
      const error = split === 'train' ? 0 : 2;
      lines.push(['s' + lines.length, key, split, unit, p - error, p, error, ...columns(i+1)].join(','));
    }
    groups.push({ key, unit,
      train: { count: n - 1, mae: 0, max_abs: 0, p95_abs: 0, bias: 0, mape: 0 },
      holdout: { count: 1, mae: 2, max_abs: 2, p95_abs: 2, bias: 2, mape: 2/(predictions.at(-1)-2) },
    });
  };
  add('dispatch', x => [x, '', '', '', '', ''], [2,4,6,8]);
  add('axi', x => ['', x, '', '', '', ''], [2,3,5,6]);
  add('dtcm', x => ['', x*2, '', '', '', ''], [1,2,3,4]);
  add('op-33-2', x => ['', '', '', x*3, 2, 1], [7,11,15,18]);
  add('data', x => ['', x, x%2, '', '', ''], [33,30,53,50,73]);
  const report = {
    schema_version: 1, id, provenance, kind: 'siant-calibration-v1',
    source: measured ? 'measured' : 'synthetic', measured_hardware: measured,
    conditions: { clock_hz: 520000000, board: 'lab h723', cache: 'synthetic',
      compiler: '/private/cc', firmware: measured ? '0'.repeat(64) : 'fixture' },
    links: { data: { bandwidth_Bps: 100000000, setup_ns: 10, turnaround_ns: 13 } },
    groups, observations_sha256: 'a'.repeat(64),
  };
  function write() {
    const cpu = JSON.stringify(profile);
    const samples = lines.join('\n') + '\n';
    writeFileSync(directory + '/profile.json', cpu);
    writeFileSync(directory + '/samples.csv', samples);
    writeFileSync(directory + '/calibration.json', JSON.stringify({
      profile_sha256: hash(cpu), samples_sha256: hash(samples), ...report,
    }));
    return directory;
  }
  return { directory: write(), write, lines, profile, report };
}

// The fitter sorts CSV rows independently of the original observation order.
export function observationFixture(t, measured = false) {
  const fit = calibrationFixture(t, measured);
  const { directory, lines, report } = fit;
  const features = lines[0].split(',').slice(7);
  const samples = lines.slice(1).map(line => {
    const [id, group, split, unit, actual, , , ...columns] = line.split(',');
    const row = { id, group, split, unit, observed: Number(actual) };
    columns.forEach((v, i) => { if (v !== '') row[features[i]] = Number(v); });
    return row;
  }).reverse();
  const { id, source, measured_hardware, provenance, conditions } = report;
  const input = { schema_version: 1, kind: 'siant-observations-v1', id, source, measured_hardware,
    provenance, conditions: { ...conditions }, samples };
  const path = directory + '/original-only.json';
  function save(text = JSON.stringify(input)) {
    report.observations_sha256 = hash(text);
    writeFileSync(path, text);
    fit.write();
  }
  save();
  return { ...fit, path, input, save };
}

// The report can describe a noisy fit or use coefficients other than the
// exact training solution. Keep the saved predictions and their errors valid.
export function linkFixture(t, slow = false) {
  const f = calibrationFixture(t);
  const zero = { mae: 0, bias: 0, p95_abs: 0, max_abs: 0, mape: 0 };
  function add(key, points, stats = {}, held = 4) {
    f.report.links[key] = { bandwidth_Bps: 1e9, setup_ns: 0, turnaround_ns: 0 };
    for (const [bytes, change, observed = bytes] of points) {
      f.lines.push(['r' + f.lines.length, key, 'train', 'ns', observed, bytes, bytes - observed,
        '', bytes, change, '', '', ''].join(','));
    }
    f.lines.push(['r' + f.lines.length, key, 'holdout', 'ns', held, held, 0, '', held, 1, '', '', ''].join(','));
    f.report.groups.push({ key, unit: 'ns', train: { ...zero, count: points.length, ...stats },
      holdout: { ...zero, count: 1 } });
  }
  if (slow) {
    f.lines.splice(f.lines.findIndex(line => line.includes(',data,')));
    f.report.groups = f.report.groups.filter(g => g.key !== 'data');
    // Training is exactly 1 B/s with a 1 ns setup. Its extrapolation for
    // 2^28 bytes differs from the nearest JS Number by precisely 1 ns.
    add('data', [[1,0,1e9+1], [2,0,2e9+1], [1,1,1e9+1], [2,1,2e9+1]], {
      mae: 1499999999.5, bias: -1499999999.5, p95_abs: 1999999999, max_abs: 1999999999,
      mape: (1e9 / (1e9 + 1) + 1999999999 / (2e9 + 1)) / 2,
    }, 2 ** 28);
  } else {
    add('control', [[1,0], [2,0], [3,0]]);
    add('ddr', [[1,0], [2,0], [1,1], [2,1], [1,0,2]],
      { mae: 0.2, bias: -0.2, p95_abs: 1, max_abs: 1, mape: 0.1 });
  }
  return f.write();
}
