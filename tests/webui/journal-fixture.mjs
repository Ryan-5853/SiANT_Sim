import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('./test-results/', import.meta.url));

// A fresh directory owns the test database and any SQLite sidecars. Keep it
// across service restarts. Register cleanup last, even when an assertion
// throws, so the test's earlier after-hooks close all managers and journals.
export function withJournalFile(run) {
  return async t => {
    mkdirSync(root, { recursive: true });
    const dir = mkdtempSync(join(root, 'journal-'));
    try { await run(t, join(dir, 'mock.sqlite')); }
    finally { t.after(() => rmSync(dir, { recursive: true, force: true })); }
  };
}
