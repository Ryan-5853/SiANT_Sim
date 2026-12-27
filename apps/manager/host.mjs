import { randomUUID } from 'node:crypto';

// In-process simulation only. ACK, DMA, window ownership and dependencies
// are separate barriers. No sequence generated here is an ISA sequence.
const barriers = ['command', 'dma', 'window', 'dependency'];
const zero = () => Object.fromEntries(barriers.map(key => [key, 0]));
const clear = pending => barriers.every(key => pending[key] === 0);
const limit = 64;

export class MockHost {
  #entries = new Map();

  constructor(cluster) {
    this.cluster = cluster;
    for (const target of cluster.targets.values()) {
      const id = target.target_id;
      this.#entries.set(id, {
        // The Host's assignment cannot be changed by relabelling a port
        // in the dashboard inventory after the Host was initialized.
        link: target.refresh !== 'host' ? null : target.uart_role === 'siant' ? 'command' : 'independent',
        paused: false, available: true, generation: 1n, allowAdmission: true,
        pending: new Map(), submitted: 0n, responded: 0n, changed_at_ms: cluster.clock(),
      });
      target.host = this.inspect(id);
    }
  }

  inspect(id) {
    const entry = this.#entries.get(id);
    if (!entry) return null;
    const pending = zero();
    for (const remaining of entry.pending.values()) {
      for (const kind of remaining) pending[kind]++;
    }
    const state = !entry.available ? 'unavailable' :
      entry.paused ? (clear(pending) ? 'maintenance' : 'draining') :
        entry.link ? 'host' : 'unassigned';
    return {
      adapter: 'MockHost', simulated: true, state, pending, generation: String(entry.generation),
      submitted: String(entry.submitted), responded: String(entry.responded),
      shared_command: entry.link === 'command',
      observed_at_ms: entry.changed_at_ms,
    };
  }

  // Read the current owner and in-flight work from this adapter. The
  // observation time is the last state transition, not a lease expiration.
  allowsDebug(id, role) {
    let host;
    try { host = this.inspect(id); } catch { return false; }
    if (host?.adapter !== 'MockHost' || host.simulated !== true || host.shared_command !== false) return false;
    if (role === 'console') return host.state === 'host' || host.state === 'unassigned';
    return role === 'siant' && host.state === 'unassigned' && !!host.pending && clear(host.pending);
  }

  #changed(id, emit = true) {
    const entry = this.#entries.get(id);
    const target = this.cluster.get(id);
    entry.changed_at_ms = this.cluster.clock();
    target.host = this.inspect(id);
    target.maintenance = entry.paused;
    if (emit) {
      target.revision = String(BigInt(target.revision) + 1n);
      this.cluster.publish('device.observed', id, target);
    }
  }

  // Testable callback boundary. A late or duplicate confirmation, a different
  // service or an old handoff generation cannot drain a new command.
  submit(id, required = ['command']) {
    const entry = this.#entries.get(id);
    if (!entry?.link || entry.paused || !entry.available || entry.pending.size >= limit ||
        !Array.isArray(required) || !required.includes('command') ||
        !required.every(kind => barriers.includes(kind))) return null;
    const operation = randomUUID();
    entry.pending.set(operation, new Set(required));
    entry.submitted++;
    this.#changed(id);
    return { service_id: this.cluster.serviceId, target_id: id, generation: String(entry.generation), operation };
  }

  complete(binding, kind) {
    if (!binding || binding.service_id !== this.cluster.serviceId) return false;
    const entry = this.#entries.get(binding.target_id);
    if (!entry?.available || binding.generation !== String(entry.generation)) return false;
    const pending = entry.pending.get(binding.operation);
    if (!pending?.delete(kind)) return false;
    if (kind === 'command') entry.responded++;
    if (!pending.size) entry.pending.delete(binding.operation);
    if (entry.paused && !entry.pending.size) entry.generation++;
    this.#changed(binding.target_id);
    return true;
  }

  // Only internal tests can simulate loss of the Host adapter. No HTTP,
  // WebSocket or executable selection can change the adapter.
  availability(id, available) {
    const entry = this.#entries.get(id);
    if (!entry?.link || typeof available !== 'boolean') throw new Error('无此模拟 Host 端点');
    if (entry.available === available) return;
    entry.available = available;
    this.#changed(id);
  }

  paused(id, enabled) {
    const entry = this.#entries.get(id);
    if (!entry || typeof enabled !== 'boolean') throw new Error('无此模拟维护目标');
    if (entry.paused !== enabled) {
      entry.paused = enabled;
      // Cancelling an incomplete drain must preserve outstanding callbacks.
      if (!entry.pending.size) entry.generation++;
      this.#changed(id);
    }
    return this.inspect(id);
  }

  // Only the in-process Host test double controls this policy. Having no
  // inflight work is necessary for a handoff, but is not permission to resume.
  allowAdmission(id, enabled) {
    const entry = this.#entries.get(id);
    if (!entry?.link || typeof enabled !== 'boolean') throw new Error('无此模拟 Host 端点');
    entry.allowAdmission = enabled;
  }

  admission(id) {
    const entry = this.#entries.get(id);
    if (!this.ready(id)) return 'HOST_PENDING';
    if (!entry.link) return 'UNMANAGED';
    return entry.allowAdmission ? 'OK' : 'HOST_DENIED';
  }

  ready(id) {
    return this.inspect(id)?.state === 'maintenance';
  }

  sample(id, values) {
    const entry = this.#entries.get(id);
    if (!entry?.link || !entry.available || entry.paused || this.cluster.get(id).maintenance) return false;
    // A normal simulated heartbeat does not constitute a dispatch or ACK.
    // Only the active GEMV node models a completed synchronous command here.
    if (values.state === 'RUNNING' && !entry.pending.size) {
      entry.submitted++;
      entry.responded++;
    }
    this.#changed(id, false);
    this.cluster.observe(id, 'host', values);
    return true;
  }
}
