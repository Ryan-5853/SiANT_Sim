// Test-only child. Never open the CLI's persistent database or expose a test
// control over HTTP. The parent owns a new directory and the only IPC channel.
import assert from 'node:assert/strict';
import { writeSync } from 'node:fs';
import { basename, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';
import { Journal } from '../../apps/manager/jobs/journal.mjs';
import { Firmware } from '../../apps/manager/jobs/firmware.mjs';

const [action, port] = process.argv.slice(2);
assert.ok(process.send && ['interrupt', 'bad-uid', 'review', 'resume'].includes(action));
assert.equal(dirname(process.cwd()), fileURLToPath(new URL('./test-results', import.meta.url)));
assert.match(basename(process.cwd()), /^lifecycle-\w{6}$/);

class Interrupted extends Firmware {
  stage(...args) {
    const result = super.stage(...args);
    if (result.ok && result.phase === 'writing' && result.evidence.target_id === 'sim-b') {
      // The real FW3 mock returned. Interrupt before the queue can journal its
      // receipt. Only the test parent sees this witness on the child's pipe.
      writeSync(1, JSON.stringify(result.evidence));
      process.kill(process.pid, 'SIGKILL');
    }
    return result;
  }
}

const manager = createManager({
  journal: new Journal('mock.sqlite'), firmware: action === 'interrupt' ? new Interrupted() : undefined,
  tickMs: action === 'resume' ? 2000 : 0, stageMs: 100,
});
// The original inventory stays intact. Only this process's independent
// selector will report an unexpected UID on the first review after restart.
if (action === 'bad-uid') manager.router.adapter.keys.get('demo/willow').uid = 'DEMO-UID-MISMATCH';
process.once('SIGTERM', () => manager.stop());
if (action === 'interrupt') process.once('message', command => {
  assert.equal(command, 'advance');
  for (let i = 0; i < 16; ++i) manager.queue.tick();
  assert.fail('expected the second target to reach the mock writing stage');
});
process.send(await manager.start(Number(port)));
