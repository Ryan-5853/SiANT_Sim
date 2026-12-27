import { randomUUID } from 'node:crypto';
import { mockReport } from '../isa.mjs';

const declared = target => target?.mode === 'mock' && target.safe_probe === true &&
  target.uart_role === 'siant' && target.refresh === 'report' && !target.terminal_reason;

// A deterministic offline responder. Faults are available to the test harness
// only. No browser or CLI option can configure a simulated failure.
export class MockReports {
  faults = new Map();

  answer(target) {
    const fault = this.faults.get(target.target_id);
    if (fault === 'timeout') return null;
    const reply = mockReport(target.endpoint, 'READY', 1, 2);
    if (fault === 'bad_crc') reply[48] ^= 1;
    return reply;
  }
}

export class ReportPolls {
  #records = new Map();
  #pending = new Map();
  #recent = null;

  constructor(cluster, { periodMs = 6000, failureLimit = 3 } = {}) {
    if (!Number.isSafeInteger(periodMs) || periodMs < 250 ||
        !Number.isSafeInteger(failureLimit) || failureLimit < 1 || failureLimit > 100) {
      throw new Error('模拟轮询周期或失败阈值无效');
    }
    this.cluster = cluster;
    this.limit = failureLimit;
    this.period = periodMs;
    const first = cluster.clock() + periodMs;
    for (const target of cluster.targets.values()) {
      if (!declared(target)) continue;
      const id = target.target_id;
      const sample = target.fields.state;
      this.#records.set(id, {
        target_id: id, next_ms: first, last_at_ms: null, measured_ms: null,
        last_valid_ms: sample?.source === 'report' ? sample.received_at_ms : null,
        attempts: 0, consecutive_failures: 0, last_error: null,
      });
    }
  }

  ready(id) {
    const t = this.cluster.targets.get(id);
    return this.#records.has(id) && declared(t) && !t.maintenance &&
      t.mapping_revision === this.cluster.revision && this.cluster.host.allowsDebug(id, 'siant');
  }

  request(id) {
    if (!this.#pending.has(id)) this.#pending.set(id, { request_id: randomUUID(), target_id: id });
    return this.#pending.get(id);
  }

  next(now) {
    for (const id of this.#pending.keys()) if (this.ready(id)) return id;
    let selected;
    for (const row of this.#records.values()) {
      if (this.ready(row.target_id) && row.next_ms <= now && (!selected || row.next_ms < selected.next_ms)) {
        selected = row;
      }
    }
    return selected?.target_id;
  }

  // Tests can advance the existing mock schedule without a second timer.
  bringForward(time) {
    for (const row of this.#records.values()) row.next_ms = time;
  }

  successfulReport(id, now) {
    const row = this.#records.get(id);
    if (!row) return;
    row.last_valid_ms = now;
    row.consecutive_failures = 0;
    row.last_error = null;
  }

  // Enter only after an actual TX on a verified selection and a confirmed
  // release. Queue time, pauses and selector failures do not imply a lost MCU.
  complete(id, now, error) {
    const row = this.#records.get(id);
    this.#recent = id;
    this.#pending.delete(id);
    row.next_ms = now + this.period;
    row.measured_ms = row.last_at_ms === null ? null : now - row.last_at_ms;
    row.last_at_ms = now;
    row.attempts++;
    if (!error) {
      this.successfulReport(id, now);
      return;
    }
    row.last_error = error;
    row.consecutive_failures++;
    if (row.consecutive_failures < this.limit) return;
    // Update communication alone. Last state and capacity retain their own
    // timestamps. Repeat failures do not raise another alert until recovery.
    this.cluster.observe(id, 'report', { communication: 'offline' }, now);
    if (row.consecutive_failures === this.limit) {
      this.cluster.publish('alert.raised', id, {
        revision: this.cluster.get(id).revision, source: 'report', code: 'REPORT_UNREACHABLE',
        cause: error, consecutive_failures: this.limit,
      });
    }
  }

  status(paused) {
    const pending = this.#pending.keys().next().value ?? null;
    const targets = [...this.#records.values()].map(row => ({
      ...row, waiting: this.#pending.has(row.target_id), paused: paused || !this.ready(row.target_id),
    }));
    const focus = pending ?? this.#recent ?? targets[0]?.target_id ?? null;
    const row = this.#records.get(focus);
    return {
      target_id: focus, period_ms: this.period, failure_limit: this.limit, pending, targets,
      measured_ms: row?.measured_ms ?? null, last_at_ms: row?.last_at_ms ?? null,
      paused: paused || !this.ready(focus),
    };
  }
}
