import { randomUUID } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { MockHost } from './host.mjs';

export class Problem extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

// The demo inventory is intentionally separate from firmware registry IDs.
// Board slot, logical endpoint and router key have different namespaces.
const fixture = [
  // id, board, slot, node, role, source, state, build observed at boot
  ['sim-a', 'B01', 'U1', 0, 'console', 'host', 'RUNNING', 'cmd.042'],
  ['sim-b', 'B01', 'U2', 1, 'console', 'host', 'READY', 'cmd.042'],
  ['sim-c', 'B02', 'U1', 2, 'siant', 'report', 'READY', 'cmd.041'],
  ['sim-d', 'B03', 'U1', 3, 'unknown', 'report', 'READY', null],
  ['sim-e', 'B04', 'U1', 4, 'siant', 'host', 'FAULT', 'cmd.042'],
];

export class Cluster extends EventEmitter {
  serviceId = randomUUID();
  revision = 'demo-v1';
  cursor = 0n;
  history = [];
  #recent = new Map();
  #unsaved = new Map();
  targets = new Map();
  boards = [];
  routers = [];
  jobs = [];
  sample = 0;

  constructor({ clock = Date.now, historySize = 128 } = {}) {
    super();
    this.clock = clock;
    this.historySize = historySize;
    for (const [id, board_id, mcu_slot, node_id, uart_role, source, state, build] of fixture) {
      let board = this.boards.find(b => b.board_id === board_id);
      if (!board) {
        board = { board_id, name: `计算板 ${board_id.slice(1)}`, target_ids: [] };
        this.boards.push(board);
      }
      board.target_ids.push(id);
      const safeProbe = id === 'sim-c';
      const target = {
        target_id: id, mode: 'mock', board_id, mcu_slot, node_id,
        name: `MCU ${String(node_id).padStart(2, '0')}`, endpoint: node_id,
        board_revision: 'A', part: 'STM32H723ZET6', profile: 'command',
        mapping_revision: this.revision, uart_role, router_id: 'mock-01',
        expected_uid: `DEMO-UID-${id.slice(-1).toUpperCase()}`,
        planned_build: 'cmd.042', planned_image_sha256: null, planned_input_sha256: null,
        pending_update: null, maintenance: false, revision: '0', fields: {},
        safe_probe: safeProbe,
        refresh: safeProbe ? 'report' : source === 'host' ? 'host' : null,
        refresh_reason: id === 'sim-d' ? '串口用途未知，未声明安全探测能力' : null,
        terminal_reason: id === 'sim-e' ? 'Host 持有命令链路，未移交控制权' :
          id === 'sim-d' ? '串口用途未知，禁止写入' : null,
      };
      this.targets.set(id, target);
      this.#recent.set(id, { observations: [], events: [] });
      const at = clock() - (id === 'sim-d' ? 96000 : 0);
      this.observe(id, source, {
        state, communication: 'online',
        ...(id === 'sim-a' ? { task: 'GEMV', progress: 16 } : {}),
        ...(id === 'sim-e' ? { fault: 'HAZARD · 源区未初始化' } : {}),
        ...(source === 'report' ? { axi: 262144, dtcm: 98304, epoch: 1, next_seq: 2 } : {}),
      }, at, false);
      // These are separate diagnostic observations. A REPORT cannot supply them.
      if (build) this.observe(id, 'diagnostic', {
        running_build: build, last_written: build, self_check: '命令节点自检通过',
      }, at - 48000, false);
    }
    this.host = new MockHost(this);
  }

  get(id) {
    const target = this.targets.get(id);
    if (!target) throw new Problem(404, 'NO_TARGET', '模拟清单中没有此目标');
    return target;
  }

  recent(id) {
    this.get(id);
    return structuredClone(this.#recent.get(id));
  }

  observe(id, source, values, received_at_ms = this.clock(), publish = true) {
    const target = this.get(id);
    const previous = target.fields.state?.value;
    const revision = String(BigInt(target.revision) + 1n);
    const ttl_ms = { host: 6000, diagnostic: 3600000, report: 18000 }[source];
    const units = { axi: 'B', dtcm: 'B', progress: '%', next_seq: 'count', epoch: 'count' };
    for (const [key, value] of Object.entries(values)) {
      target.fields[key] = {
        target_id: id, value, source, received_at_ms, device_time_ms: null,
        revision, unit: units[key] ?? null, ttl_ms,
      };
    }
    target.revision = revision;
    // Keep factual receipts independent from state refresh, maintenance and
    // route notifications. A cached field must not become a fresh sample.
    const record = {};
    for (const name of ['state', 'fault', 'communication', 'progress', 'task',
      'running_build', 'last_written', 'self_check', 'epoch', 'next_seq']) {
      if (Object.hasOwn(values, name)) record[name] = values[name];
    }
    if (Object.keys(record).length) {
      const list = this.#recent.get(id).observations;
      list.unshift({ revision, source, received_at_ms, ttl_ms, ...record });
      list.sort((a,b) => b.received_at_ms - a.received_at_ms);
      if (list.length > 24) list.pop();
    }
    if (publish) {
      this.publish('device.observed', id, target);
      if (values.state === 'FAULT' && previous !== 'FAULT') {
        this.publish('alert.raised', id, { revision, source, code: 'DEVICE_FAULT' });
      }
    }
  }

  planChanged(id) {
    const target = this.get(id);
    target.revision = String(BigInt(target.revision) + 1n);
    this.publish('device.planned', id, target);
  }

  invalidateExecution(id) {
    // Flash and reset break execution continuity. History keeps the previous
    // receipts, but a simulated heartbeat must never renew a pre-write GEMV.
    const target = this.get(id);
    for (const name of ['state','task','progress','communication','fault','epoch','next_seq','axi','dtcm']) {
      delete target.fields[name];
    }
  }

  maintenance(id, enabled) {
    this.get(id);
    return this.host.paused(id, enabled);
  }

  hostTick(onlyId) {
    const worker = this.host.inspect('sim-a');
    const fields = this.targets.get('sim-a')?.fields ?? {};
    const demoTask = fields.state?.source === 'host' && fields.state.value === 'RUNNING' &&
      fields.task?.value === 'GEMV' && fields.progress?.source === 'host';
    if (demoTask && (!onlyId || onlyId === 'sim-a') && worker?.state === 'host' &&
        Object.values(worker.pending).every(value => value === 0)) this.sample++;
    for (const target of this.targets.values()) {
      if (onlyId && onlyId !== target.target_id) continue;
      if (target.refresh !== 'host' || target.maintenance) continue;
      const values = {};
      for (const [name, field] of Object.entries(target.fields)) {
        if (field.source === 'host') values[name] = field.value;
      }
      if (target.target_id === 'sim-a' && demoTask) values.progress = (16 + this.sample * 3) % 101;
      this.host.sample(target.target_id, values);
    }
  }

  refresh(id) {
    const target = this.get(id);
    if (target.maintenance) throw new Problem(409, 'MAINTENANCE', '目标处于模拟维护中');
    if (target.refresh !== 'host') throw new Problem(409, 'UNSAFE_QUERY', target.refresh_reason);
    if (this.host.inspect(id)?.state !== 'host') throw new Problem(409, 'HOST_UNAVAILABLE', '模拟 Host 未返回观测');
    this.hostTick(id);
    return { request_id: randomUUID(), queued: false, reason: '模拟 Host 已返回观测' };
  }

  unsavedAlerts(id) {
    return this.#unsaved.get(id) ?? 0;
  }

  publish(event_type, target_id, object) {
    const event = {
      service_id: this.serviceId, cursor: String(++this.cursor), event_type,
      target_id, job_id: object.job_id, observed_at_ms: this.clock(), revision: object.revision,
      payload: structuredClone(object),
    };
    if (event_type === 'alert.raised' && this.saveAlert) {
      try {
        this.saveAlert(event, this.revision);
        event.payload.archived = true;
      } catch {
        // A degraded alert store must not mask a route quarantine. Signal
        // the failure explicitly without publishing any database diagnostics.
        this.#unsaved.set(target_id, this.unsavedAlerts(target_id) + 1);
        event.payload.archived = false;
      }
    }
    if (['session.ended', 'job.step', 'alert.raised'].includes(event_type)) {
      const list = this.#recent.get(target_id)?.events;
      if (list) {
        list.unshift(event);
        if (list.length > 32) list.pop();
      }
    }
    this.history.push(event);
    if (this.history.length > this.historySize) this.history.shift();
    this.emit('event', event);
  }

  // A decimal cursor never crosses the JS Number boundary, including after replay.
  gap(id, cursor) {
    const gap = { event_type: 'gap', service_id: this.serviceId, cursor: String(this.cursor) };
    if (id !== this.serviceId) return { ...gap, reason: 'service_changed' };
    if (typeof cursor !== 'string' || !/^(0|[1-9][0-9]{0,19})$/.test(cursor)) {
      return { ...gap, reason: 'invalid_cursor' };
    }
    const after = BigInt(cursor);
    if (after > this.cursor) return { ...gap, reason: 'cursor_ahead' };
    const boundary = this.cursor - BigInt(this.history.length);
    if (after < boundary) return { ...gap, reason: 'history_lost', missing: [String(after + 1n), String(boundary)] };
    return null;
  }

  replay(id, cursor) {
    if (this.gap(id, cursor)) return null;
    const after = BigInt(cursor);
    return this.history.filter(event => BigInt(event.cursor) > after);
  }

  snapshot() {
    return structuredClone({
      service_id: this.serviceId, cursor: String(this.cursor), mode: 'mock',
      server_time_ms: this.clock(), inventory_revision: this.revision,
      cluster_id: 'LAB-01', boards: this.boards, targets: [...this.targets.values()],
      routers: this.routers, jobs: this.jobs,
      ...(this.host_sessions && { host_sessions: this.host_sessions }),
      ...(this.host_archive && { host_archive: this.host_archive }),
    });
  }
}
