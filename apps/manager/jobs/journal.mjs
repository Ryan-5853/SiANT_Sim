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
        CREATE TABLE IF NOT EXISTS mock_routes (
          id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL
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

  recordRoute(entry) {
    // The last row doubles as the recovery checkpoint. Prune old entries
    // in the same transaction, never deleting the current checkpoint.
    this.db.exec('BEGIN IMMEDIATE');
    try {
      this.db.prepare('INSERT INTO mock_routes(data) VALUES(?)').run(JSON.stringify(entry));
      this.db.exec('DELETE FROM mock_routes WHERE id <= last_insert_rowid() - 256; COMMIT;');
    } catch (error) {
      this.db.exec('ROLLBACK');
      throw error;
    }
  }

  routes(limit = 32) {
    return this.db.prepare('SELECT id, data FROM mock_routes ORDER BY id DESC LIMIT ?')
      .all(limit).map(row => ({ id: row.id, ...JSON.parse(row.data) }));
  }

  close() { if (this.db.isOpen) this.db.close(); }
}
