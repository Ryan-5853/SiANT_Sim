import { mkdirSync, writeFileSync, unlinkSync } from 'node:fs';
import { cubeRecord, hash } from './cubemx-fixture.mjs';
import { fixture } from './report-fixture.mjs';
import { compareBuild } from '../../apps/manager/cubemx-runner.mjs';

// No executable input: bind tiny strings instead of building a board or
// invoking any compiler. The real locked CLI has a separate opt-in test.
export function rebuildFixture(t, rx = 0) {
  const dir = fixture(t).directory;
  const output = dir + '/command';
  const generated = dir + '/generated';
  const item = cubeRecord(output, rx);
  cubeRecord(generated, rx);
  unlinkSync(generated + '/command-report.json');
  const board = {
    schema_version: 1, generator_verified: true, hardware_verified: false, flashed: false,
    deployable: false, native_runtime_linked: false, clean_rebuild_match: ['bin','hex'],
    settings: item.evidence.settings, rx_stream: rx,
    input_sha256: hash('ioc-' + rx), pinout_sha256: hash('pins-' + rx),
  };
  writeFileSync(generated + '/SiANT_H723ZE.ioc', 'ioc-' + rx);
  writeFileSync(generated + '/pinout.csv', 'pins-' + rx);
  writeFileSync(generated + '/board-report.json', JSON.stringify(board));
  for (const field of ['identity', 'vectors']) writeFileSync(output + '/' + field + '.json', field + '-' + rx);
  mkdirSync(output + '/arm-build');
  for (const ext of ['elf','hex','bin']) {
    writeFileSync(output + '/arm-build/SiANT_H723ZE.' + ext, ext + '-' + rx);
  }
  return { ...item, dir };
}

export function fixtureRunner(t) {
  const runs = [rebuildFixture(t, 0), null, rebuildFixture(t, 2)];
  const done = Promise.withResolvers();
  const calls = [];
  return {
    calls, done,
    async run(id, baseline, phase, signal) {
      calls.push(id);
      phase('generating');
      const stop = () => done.reject(Object.assign(new Error('local test'), { code: 'STOPPED' }));
      signal.addEventListener('abort', stop, { once: true });
      try { await done.promise; }
      finally { signal.removeEventListener('abort', stop); }
      phase('checking');
      return compareBuild(runs[baseline.settings.rx_stream].dir, baseline);
    },
  };
}
