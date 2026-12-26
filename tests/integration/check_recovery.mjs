// End the first mock manager without normal cleanup. The replacement process
// must retain the uncertain write and reject implicit work on another target.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, rmSync, rmdirSync, writeSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Journal } from '../../apps/manager/jobs/journal.mjs';
import { createManager } from '../../apps/manager/server.mjs';

const targets = ['sim-a', 'sim-b', 'sim-c'];
const selection = { profile: 'command', target_ids: targets };

function interrupt(database) {
  const { queue } = createManager({ tickMs: 0, journal: new Journal(database) });
  const { preview_id, plan_digest } = queue.preview(selection);
  const request = { preview_id, plan_digest, idempotency_key: randomUUID() };
  const { job_id } = queue.submit(request);
  // Stop at the persisted boundary between identification and write evidence.
  for (let step = 0; step < 15; ++step) {
    const { items } = queue.get(job_id);
    if (items[1].phase === 'writing') {
      assert.equal(items[0].phase, 'passed');
      assert.equal(items[0].writes, 1);
      assert.equal(items[1].writes, 0);
      assert.equal(items[2].phase, 'queued');
      writeSync(1, JSON.stringify({ request, job_id, passed: items[0] }));
      process.exit(0);
    }
    queue.tick();
  }
  assert.fail('second mock target never reached writing');
}

async function inspect(database, { request, job_id, passed }) {
  const instance = createManager({ tickMs: 0, journal: new Journal(database) });
  try {
    const url = await instance.start(0);
    async function api(path, status, body) {
      const response = await fetch(url + '/api/v1' + path, {
        signal: AbortSignal.timeout(5000),
        ...(body && {
          method: 'POST', headers: { Origin: url, 'Content-Type': 'application/json' },
          body: JSON.stringify({ mode: 'mock', inventory_revision: instance.cluster.revision, ...body }),
        }),
      });
      const data = await response.json();
      assert.equal(response.status, status, JSON.stringify(data));
      return data;
    }
    const id = '/jobs/' + job_id;
    const job = await api(id, 200);
    assert.equal(job.status, 'needs_review');
    assert.deepEqual(job.items[0], passed);
    assert.deepEqual(job.items.map(entry => entry.phase), ['passed', 'review', 'not_run']);
    assert.equal(job.items[1].error, 'RESTART_UNKNOWN');
    assert.equal(job.items[1].write_unknown, true);
    assert.equal(job.items[2].writes, 0);
    assert.equal(instance.router.status().fault.target_id, 'sim-b');
    // Two concurrent HTTP retries must both find the *original* frozen plan.
    const replies = await Promise.all([api('/deployments', 202, request), api('/deployments', 202, request)]);
    for (const reply of replies) assert.deepEqual(reply, job);
    await api('/deployments/preview', 409, selection);
    await api('/sessions', 409, { target_id: 'sim-a', role: 'console', queue: false });
    for (let i = 0; i < 20; ++i) instance.queue.tick();
    assert.deepEqual(await api(id, 200), job);
    assert.equal(instance.router.adapter.history.length, 0);
    return job;
  } finally {
    await instance.stop();
  }
}

if (process.argv[2] === '--interrupt') {
  interrupt(process.argv[3]);
} else {
  const dir = mkdtempSync(join(tmpdir(), 'siant offline '));
  const database = join(dir, 'jobs.sqlite');
  try {
    const report = JSON.parse(execFileSync(process.execPath,
      [fileURLToPath(import.meta.url), '--interrupt', database],
      { encoding: 'utf8', timeout: 30000 }));
    const afterCrash = await inspect(database, report);
    const reopened = await inspect(database, report);
    assert.deepEqual(reopened, afterCrash);
    console.log('Process restart: one pass, one unknown write, one untouched. No replay or automatic switch.');
  } finally {
    for (const suffix of ['', '-journal', '-shm', '-wal']) rmSync(database + suffix, { force: true });
    rmdirSync(dir);
  }
}
