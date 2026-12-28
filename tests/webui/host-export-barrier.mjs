// Preloaded only in the test CLI. Pause before the final exclusive write,
// after all payloads exist and while exportSteps can still roll them back.
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import { resolve } from 'node:path';

const manifest = resolve(process.argv.at(-1), 'manifest.json');
const open = fs.openSync;
fs.openSync = (path, flags, ...args) => {
  if (path === manifest && flags === 'wx') {
    fs.writeSync(3, '1');
    // EOF from a vanished parent must also unwind the unfinished export.
    if (fs.readSync(0, Buffer.alloc(1), 0, 1, null) !== 1) throw new Error('export barrier closed');
  }
  return open(path, flags, ...args);
};
syncBuiltinESMExports();
