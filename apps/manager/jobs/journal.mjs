import { DatabaseSync } from 'node:sqlite';
import { mkdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export function defaultJournal() {
  const folder = new URL('../runs/', import.meta.url);
  mkdirSync(folder, { recursive: true, mode: 0o700 });
  return new Journal(fileURLToPath(new URL('mock-jobs.sqlite', folder)));
}

// A single manager owns this database. Each full job record and its audit
// entries are replaced in one SQLite transaction, before a public event.
export class Journal {
  constructor(file = ':memory:') {
    this.db = new DatabaseSync(file);
    try {
      this.db.exec(`
        PRAGMA locking_mode=EXCLUSIVE;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS mock_jobs (
          id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL,
          preview TEXT UNIQUE NOT NULL, data TEXT NOT NULL
        );
        BEGIN EXCLUSIVE;
        COMMIT;
      `);
    } catch (error) {
      this.db.close();
      throw error;
    }
  }

  history() {
    return this.db.prepare('SELECT data FROM mock_jobs ORDER BY rowid').all().map(row => JSON.parse(row.data));
  }

  lookup(key) {
    const row = this.db.prepare('SELECT data FROM mock_jobs WHERE request_key=?').get(key);
    return row && JSON.parse(row.data);
  }

  create(job, key) {
    this.db.prepare('INSERT INTO mock_jobs(id,request_key,preview,data) VALUES(?,?,?,?)')
      .run(job.job_id, key, job.preview_id, JSON.stringify(job));
  }

  save(job) {
    this.db.prepare('UPDATE mock_jobs SET data=? WHERE id=?').run(JSON.stringify(job), job.job_id);
  }

  close() { if (this.db.isOpen) this.db.close(); }
}
