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
        CREATE TABLE IF NOT EXISTS mock_alerts (
          id INTEGER PRIMARY KEY AUTOINCREMENT, target_id TEXT, data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS mock_alert_target ON mock_alerts(target_id,id);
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

  recordAlert(event, inventory_revision) {
    // Deliberately independent of the terminal ring and route checkpoints.
    // Persist only the correlation fields for an alert, never frame bytes,
    // arbitrary diagnostics or private lease/session identifiers.
    const { service_id, target_id, cursor, observed_at_ms, revision, payload } = event;
    const { source, code, cause, consecutive_failures, generation, job_id, phase, step } = payload;
    const data = { service_id, inventory_revision, cursor, observed_at_ms, revision,
      source, code, cause, consecutive_failures, generation, job_id, phase, step };
    this.db.prepare('INSERT INTO mock_alerts(target_id,data) VALUES(?,?)')
      .run(target_id ?? null, JSON.stringify(data));
  }

  alerts(id, before) {
    const params = [id];
    if (before !== undefined) {
      if (typeof before !== 'string' || !/^[1-9]\d{0,18}$/.test(before) ||
          BigInt(before) > 9223372036854775807n ||
          !this.db.prepare('SELECT 1 FROM mock_alerts WHERE target_id=? AND id=?').get(id, BigInt(before))) {
        return null;
      }
      params.push(BigInt(before));
    }
    const limit = 12;
    const rows = this.db.prepare('SELECT CAST(id AS TEXT) AS alert_id,data FROM mock_alerts WHERE target_id=?' +
      (before !== undefined ? ' AND id<?' : '') + ' ORDER BY id DESC LIMIT ?').all(...params, limit + 1);
    const records = rows.slice(0, limit).map(row => ({ alert_id: row.alert_id, ...JSON.parse(row.data) }));
    return { records, next: rows.length > limit ? records.at(-1).alert_id : null };
  }

  close() { if (this.db.isOpen) this.db.close(); }
}
