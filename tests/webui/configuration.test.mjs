import assert from 'node:assert/strict';
import { test } from 'node:test';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));

async function setup(t) {
  const service = createManager({ tickMs: 0 });
  const origin = await service.start(0);
  t.after(() => service.stop());
  async function preview(settings, expected = 200, extra = {}) {
    const response = await fetch(origin + '/api/v1/firmware/preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: origin },
      body: JSON.stringify({ mode: 'mock', inventory_revision: service.cluster.revision, settings, ...extra }),
    });
    const result = await response.json();
    assert.equal(response.status, expected, JSON.stringify(result));
    return result;
  }
  return { service, preview };
}

test('native preview matches the FW4 CLI byte-for-byte after JSON decoding without touching the queue or route', async t => {
  const { service, preview } = await setup(t);
  const snapshot = service.cluster.snapshot();
  const settings = { rx_stream: 7, tx_pin: 'PB10' };
  const reference = JSON.parse(execFileSync('python3', ['-B', 'tools/firmware/siant-fw', 'preview'], {
    cwd: root, input: JSON.stringify({ schema_version: 1, sample: 'h723-lab', settings }),
  }));
  const result = await preview(settings);
  assert.deepEqual(result, reference);
  assert.equal(result.settings.tx_stream, 1);
  assert.equal(result.resources.dma.rx.irq_number, 47);
  assert.equal(result.resources.pins.PB10, 'command.tx');
  assert.equal(result.resources.pins.PD8, undefined);
  assert.equal(result.deployable, false);
  assert.equal(result.hardware_verified, false);
  assert.equal(result.changes.length, 2);
  assert.equal(result.resource_changes.length, 9);
  assert.equal(service.router.adapter.history.length, 0);
  const after = service.cluster.snapshot();
  assert.equal(after.cursor, snapshot.cursor);
  assert.deepEqual(after.targets, snapshot.targets);
  assert.deepEqual(after.jobs, []);
});

test('conflicting streams, timeout and unregistered inputs cannot reach a deployment action', async t => {
  const { preview } = await setup(t);
  const stream = await preview({ rx_stream: 1 }, 422);
  assert.equal(stream.code, 'STREAM_CONFLICT');
  assert.deepEqual(stream.details.owners, ['dma.rx', 'dma.tx']);
  assert.deepEqual(stream.details.candidates, [0, 2, 3, 4, 5, 6, 7]);
  const slow = await preview({ baud: 115200, timeout_ms: 20 }, 422);
  assert.equal(slow.code, 'TIMEOUT');
  assert.match(slow.message, /48 ms/);
  assert.equal((await preview({ baud: 115200, timeout_ms: 50 })).settings.timeout_ms, 50);
  for (const values of [
    { path: 'external' }, { node_id: 1 }, { output: 'file' }, { rx_stream: '1' },
    { tx_pin: '../foo' }, { tx_pin: { value: 'PD8' } }, { command: 'build' }, null, [],
  ]) assert.equal((await preview(values, 400)).code, 'INVALID_SETTINGS');
  assert.equal((await preview({}, 400, { sample: 'other-board' })).code, 'UNKNOWN_FIELD');
  assert.equal((await preview({}, 409, { mode: 'hardware' })).code, 'REVISION');
});
