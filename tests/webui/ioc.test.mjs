import assert from 'node:assert/strict';
import test from 'node:test';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const sample = readFileSync(root + 'configs/boards/h723-lab.ioc', 'utf8');

async function setup(t) {
  const service = createManager({ tickMs: 0 });
  const origin = await service.start(0);
  t.after(() => service.stop());
  const headers = { Origin: origin, 'Content-Type': 'application/json' };
  const post = (action, payload, raw) => fetch(origin + '/api/v1/firmware/' + action, {
    method: 'POST', headers,
    body: raw ?? JSON.stringify({ mode: 'mock', inventory_revision: service.cluster.revision, ...payload }),
  });
  return { service, post };
}

test('imports fixed and local IOC only via stdin and exposes no unmapped values', async t => {
  const { service, post } = await setup(t);
  const before = service.cluster.snapshot();
  const known = await (await post('import-ioc', { sample: 'h723-lab' })).json();
  assert.equal(known.settings.rx_pin, 'PB11');
  assert.equal(known.settings.tx_stream, 3);
  assert.equal(known.ioc.generator_verified, false);
  assert.ok(known.ioc.mapped.some(item => item.key === 'USART3.BaudRate'));
  const ioc = sample + '\nProjectManager.ForeignPath=/private-do-not-echo/location\n';
  const response = await post('import-ioc', { ioc });
  assert.equal(response.status, 200);
  const local = await response.json();
  assert.doesNotMatch(JSON.stringify(local), /private-do-not-echo/);
  assert.equal(local.ioc.sha256, createHash('sha256').update(ioc).digest('hex'));
  assert.equal(local.input_sha256, known.input_sha256);
  assert.equal(local.ioc.unmapped.at(-1).key, 'ProjectManager.ForeignPath');
  assert.equal(local.hardware_verified, false);
  assert.equal(service.router.adapter.history.length, 0);
  assert.equal(service.cluster.snapshot().cursor, before.cursor);
  assert.deepEqual(service.cluster.jobs, []);
});

test('local IOC rejects wrong encoding, duplicates, oversized text, paths, tools and mixed sources', async t => {
  const { post } = await setup(t);
  const invoke = data => post('import-ioc', data);
  for (const data of [
    { sample: 'other' }, { sample: 'h723-lab', ioc: sample }, { path: '../../x' }, { input: 'x' },
    { ioc: sample, command: 'run' }, { ioc: sample, output: 'x' }, { ioc: '\ud801' }, {}, { ioc: [] },
  ]) assert.equal((await invoke(data)).status, 400);
  assert.equal((await invoke({ ioc: 'a'.repeat(128 * 1024 + 1) })).status, 413);
  assert.equal((await invoke({ ioc: 'a'.repeat(256 * 1024 + 1) })).status, 413);
  assert.equal((await post('import-ioc', {}, Buffer.from([123, 34, 128, 34, 58, 49, 125]))).status, 400);
  const duplicate = await invoke({ ioc: sample + '\nUSART3.BaudRate=3000000\n' });
  assert.equal(duplicate.status, 422);
  assert.equal((await duplicate.json()).code, 'IOC_DUPLICATE');
  assert.equal((await invoke({ mode: 'real', ioc: sample })).status, 409);
  assert.equal((await post('import-ioc?file=x', { ioc: sample })).status, 400);
});

test('project archive is byte-identical to native source export, bound to verified settings', async t => {
  const { post, service } = await setup(t);
  const candidate = await (await post('import-ioc', { sample: 'h723-lab' })).json();
  const { settings, input_sha256 } = candidate;
  const checked = await (await post('preview', { settings })).json();
  assert.equal(checked.input_sha256, input_sha256);
  const download = await post('preview-project', { settings, input_sha256 });
  assert.equal(download.status, 200);
  assert.equal(download.headers.get('content-type'), 'application/zip');
  assert.match(download.headers.get('content-disposition'), /^attachment; filename="h723-lab-[0-9a-f]{12}\.zip"$/);
  const archive = Buffer.from(await download.arrayBuffer());
  const expected = execFileSync('python3', ['-B', 'tools/firmware/siant-fw', 'preview-project'], {
    cwd: root, input: JSON.stringify({
      schema_version: 1, sample: 'h723-lab', settings, expected_input_sha256: input_sha256,
    }),
  });
  assert.deepEqual(archive, expected);
  // These archives are held in memory only, never extracted.
  for (const name of ['../unexpected', 'project/flash.bin', 'project/board.ioc']) {
    const invalid = execFileSync('python3', ['-I', '-B', '-c',
      'import io,sys,zipfile\nb=io.BytesIO(sys.stdin.buffer.read())\n' +
      "with zipfile.ZipFile(b, 'a') as z: z.writestr(sys.argv[1], b'forbidden')\n" +
      'sys.stdout.buffer.write(b.getvalue())', name], { input: archive });
    assert.throws(() => execFileSync('python3', ['-I', '-B', 'apps/manager/verify_project.py'],
      { cwd: root, input: invalid, stdio: 'pipe' }));
  }
  const stale = await post('preview-project', { settings: { ...settings, baud: 1000000 }, input_sha256 });
  assert.equal(stale.status, 409);
  assert.equal((await stale.json()).code, 'PREVIEW_CHANGED');
  for (const data of [
    { settings: {}, input_sha256 }, { settings, input_sha256, ioc: sample },
    { settings, input_sha256, command: 'build' }, { settings, input_sha256, path: 'other' },
  ]) assert.equal((await post('preview-project', data)).status, 400);
  assert.equal((await post('preview-project', { settings })).status, 409);
  assert.equal(service.router.adapter.history.length, 0);
  assert.equal(service.cluster.jobs.length, 0);
});
