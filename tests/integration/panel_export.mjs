// The manager stays in mock mode. Only the offline test harness can build.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createManager } from '../../apps/manager/server.mjs';

const settings = JSON.parse(readFileSync(0, 'utf8'));
const manager = createManager({ tickMs: 0 });
try {
  const origin = await manager.start(0);
  const endpoint = origin + '/api/v1/';
  const before = await (await fetch(endpoint + 'snapshot')).json();
  const { inventory_revision } = before;
  const preview = await fetch(endpoint + 'firmware/preview', {
    method: 'POST', headers: { Origin: origin, 'Content-Type': 'application/json' },
    body: JSON.stringify({ inventory_revision, mode: 'mock', settings }),
    signal: AbortSignal.timeout(5000),
  });
  const report = await preview.json();
  assert.equal(preview.status, 200, JSON.stringify(report));
  assert.equal(report.hardware_verified, false);
  assert.equal(report.deployable, false);
  assert.deepEqual(report.settings, settings);
  const after = await (await fetch(endpoint + 'snapshot')).json();
  assert.equal(before.cursor, after.cursor);
  assert.deepEqual(before.jobs, after.jobs);
  assert.equal(manager.router.adapter.history.length, 0);
  process.stdout.write(JSON.stringify(report));
} finally {
  await manager.stop();
}
