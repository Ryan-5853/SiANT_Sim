import { randomUUID } from 'node:crypto';
import { isUtf8 } from 'node:buffer';
import { EventEmitter } from 'node:events';
import { Problem } from '../cluster.mjs';
import { reportProbe, mockReport, decodeReport } from '../isa.mjs';
import { MockRouter, routes } from './mock-router.mjs';

const conflict = (code, message) => new Problem(409, code, message);
const bad = message => new Problem(400, 'INVALID_MESSAGE', message);
const MAX_LOG = 64;
const LEASE_MS = 20000;
const POLL_MS = 6000;

function sameBinding(a, b) {
  return a && b && a.session_id === b.session_id && a.generation === b.generation &&
    a.target_id === b.target_id;
}

function content(input, target) {
  if (target.uart_role === 'siant') {
    if (input.format !== 'report' || input.length !== 52 || input.hex !== undefined) {
      throw bad('命令口仅允许无副作用的 REPORT 探测');
    }
    return reportProbe(target.endpoint);
  }
  if (!['text', 'hex'].includes(input.format) || typeof input.hex !== 'string' ||
      !/^(?:[0-9a-fA-F]{2}){1,512}$/.test(input.hex) || input.hex.length !== input.length * 2 ||
      !Number.isInteger(input.length)) throw bad('字节格式或长度错误，每次允许 1–512 B');
  const bytes = Buffer.from(input.hex, 'hex');
  if (input.format === 'text' && !isUtf8(bytes)) throw bad('文本必须为有效 UTF-8');
  return bytes;
}

// All operations on this one mock resource group are synchronous. No await can
// split a check from a write. A hardware adapter would also need a drain barrier.
export class Arbiter extends EventEmitter {
  #session = null;
  #generation = 0n;
  #revision = 0n;
  #fault = null;
  #pending = null;
  #reservation = null;
  #pollAt = null;
  #interval = null;
  #lastChange = null;

  constructor(cluster, adapter = new MockRouter(cluster.targets.values())) {
    super();
    this.cluster = cluster;
    this.adapter = adapter;
    this.due = cluster.clock() + POLL_MS;
    this.pollTarget = [...cluster.targets.values()].find(t => t.safe_probe)?.target_id;
    this.cluster.routers = [this.status()];
  }

  status() {
    const active = this.#session;
    return {
      ...this.adapter.capabilities(), revision: String(this.#revision),
      generation: String(this.#generation), changed_at_ms: this.#lastChange,
      requested_target: active?.binding.target_id ?? this.#fault?.target_id ?? null,
      confirmed_target: active?.binding.target_id ?? null,
      owner: active?.purpose ?? null, fault: this.#fault,
      waiting_job: this.#reservation,
      poll: {
        target_id: this.pollTarget, period_ms: POLL_MS, measured_ms: this.#interval,
        last_at_ms: this.#pollAt, paused: !!(active || this.#fault || this.#reservation),
        pending: this.#pending?.target_id ?? null,
      },
    };
  }

  #changed(targetId) {
    this.#revision++;
    this.#lastChange = this.cluster.clock();
    const state = this.status();
    this.cluster.routers = [state];
    this.cluster.publish('router.changed', targetId, state);
  }

  isolate(targetId, message, actualUid) {
    try { this.#quarantine(targetId, message, actualUid); }
    catch (error) { if (error.code !== 'QUARANTINED') throw error; }
  }

  #quarantine(targetId, message, actualUid) {
    this.#session = null;
    const actual = this.adapter.inspect().selected;
    this.#fault = {
      target_id: targetId, message, actual: actual?.target_id ?? null,
      expected_uid: this.cluster.targets.get(targetId)?.expected_uid ?? null,
      actual_uid: actualUid ?? actual?.uid ?? null,
    };
    this.#changed(targetId);
    throw conflict('QUARANTINED', message);
  }

  recover() {
    if (!this.#fault || this.#session) throw conflict('NOT_ISOLATED', '不在可恢复的隔离状态');
    const result = this.adapter.recover();
    if (!result.known || result.selected) throw conflict('UNKNOWN', '模拟路径尚未断开');
    const targetId = this.#fault.target_id;
    this.#fault = null;
    this.#changed(targetId);
  }

  #verify() {
    const session = this.#session;
    const { binding, mapping, role } = session;
    const id = binding.target_id;
    const target = this.cluster.targets.get(id);
    const deployment = session.purpose === 'deployment';
    if (!target || target.mapping_revision !== mapping || this.cluster.revision !== mapping ||
        target.mode !== 'mock' || target.endpoint !== session.endpoint ||
        target.uart_role !== role || (!deployment && target.terminal_reason) ||
        target.maintenance !== deployment || (!deployment && role === 'siant' && !target.safe_probe)) {
      this.#quarantine(id, '目标映射、权限或串口用途发生变化');
    }
    const { known, selected } = this.adapter.inspect();
    if (!known || selected?.target_id !== id || selected.operationId !== binding.session_id ||
        !target.expected_uid || selected.uid !== target.expected_uid ||
        selected.board_revision !== target.board_revision || selected.part !== target.part) {
      this.#quarantine(id, '模拟路由或 UID 核验失败，已隔离共享组');
    }
    return target;
  }

  #checkConsole(target) {
    if (target.uart_role !== 'console') return;
    const health = target.fields.communication;
    if (!health || health.value !== 'online' || this.cluster.clock() - health.received_at_ms >= health.ttl_ms) {
      throw conflict('STALE_OBSERVATION', '通信观测不可用或已过期，请先刷新状态');
    }
  }

  reserve(jobId, id) {
    if (!jobId && !this.#reservation) return;
    if (this.#reservation?.job_id === jobId && this.#reservation?.target_id === id) return;
    this.#reservation = jobId ? { job_id: jobId, target_id: id } : null;
    this.#changed(id);
  }

  hold(jobId, id) {
    if (this.#reservation?.job_id !== jobId || this.#reservation?.target_id !== id) {
      throw conflict('NOT_RESERVED', '此任务尚未预约共享通路');
    }
    return this.#acquire(id, this.cluster.get(id).uart_role, 'deployment');
  }

  assertHeld(session) {
    if (!sameBinding(session, this.#session?.binding) || this.#session.purpose !== 'deployment' ||
        session.token !== this.#session.token) throw conflict('STALE_SESSION', '作业已失去通路');
    return this.#verify();
  }

  finish(session) {
    this.assertHeld(session);
    this.#release();
  }

  acquire(id, role, purpose = 'terminal') {
    if (this.#reservation) throw conflict('BUSY', '模拟更新作业已预约共享通路');
    if (!['terminal', 'poll'].includes(purpose)) throw conflict('UNSUPPORTED', '未授权的会话用途');
    return this.#acquire(id, role, purpose);
  }

  #acquire(id, role, purpose) {
    const target = this.cluster.get(id);
    this.#expire();
    if (this.#fault) throw conflict('QUARANTINED', this.#fault.message);
    if (this.#session) throw conflict('BUSY', '共享通路正由另一会话独占');
    const deployment = purpose === 'deployment';
    const unsafePort = target.terminal_reason || !['siant', 'console'].includes(role) ||
      (role === 'siant' && !target.safe_probe) || (purpose === 'poll' && role !== 'siant');
    if (target.mode !== 'mock' || target.mapping_revision !== this.cluster.revision ||
        target.maintenance !== deployment || target.uart_role !== role || (!deployment && unsafePort)) {
      throw conflict('UNSUPPORTED', target.terminal_reason ?? '此目标或模式无法申请调试');
    }
    if (!deployment) this.#checkConsole(target);
    const binding = { session_id: randomUUID(), target_id: id, generation: String(++this.#generation) };
    const session = {
      binding, role, purpose, endpoint: target.endpoint, mapping: target.mapping_revision, token: randomUUID(),
      expires: this.cluster.clock() + LEASE_MS, frames: [], sequence: 0, messages: new Map(),
    };
    this.#session = session;
    try {
      this.adapter.select(routes.get(id), binding.session_id);
    } catch (error) {
      this.#quarantine(id, error.message);
    }
    this.#verify();
    this.#changed(id);
    return {
      ...binding, role, token: session.token, confirmed_target: id,
      lease_ms: LEASE_MS, mapping_revision: session.mapping,
      baud: role === 'console' ? 115200 : 3000000, framing: '8N1',
    };
  }

  #authorized(binding, token) {
    this.#expire();
    const session = this.#session;
    if (!session || session.purpose === 'deployment' || !sameBinding(session.binding, binding)) {
      throw conflict('STALE_SESSION', '会话、目标或选路代次已失效');
    }
    if (session.token !== token) throw new Problem(403, 'FORBIDDEN', '仅本会话持有者可操作');
    this.#verify();
    return session;
  }

  renew(binding, token) {
    const session = this.#authorized(binding, token);
    session.expires = this.cluster.clock() + LEASE_MS;
    return { ...session.binding, lease_ms: LEASE_MS };
  }

  #expire() {
    if (this.#session && this.#session.purpose !== 'deployment' &&
        this.#session.expires <= this.cluster.clock()) this.#release();
  }

  #release() {
    this.#verify();
    const { binding } = this.#session;
    this.#session = null;
    try {
      const result = this.adapter.disconnect(binding.session_id);
      if (!result.known || result.selected) throw new Error('断开状态未知');
    } catch (error) {
      this.#quarantine(binding.target_id, error.message);
    }
    this.#changed(binding.target_id);
  }

  release(binding, token) {
    this.#authorized(binding, token);
    this.#release();
    return { released: true };
  }

  #frame(direction, bytes, messageId, report) {
    const session = this.#session;
    const event = {
      event_type: 'terminal.frame', service_id: this.cluster.serviceId, ...session.binding,
      frame_seq: ++session.sequence, observed_at_ms: this.cluster.clock(),
      direction, client_message_id: messageId, length: bytes.length, hex: bytes.toString('hex'), report,
    };
    session.frames.push(event);
    if (session.frames.length > MAX_LOG) session.frames.shift();
    this.emit('frame', event);
  }

  // The full binding travels with a callback, never just the reopened serial reference.
  receive(binding, bytes, messageId) {
    this.#expire();
    if (this.#session?.purpose === 'deployment' || !sameBinding(this.#session?.binding, binding)) return false;
    const target = this.#verify();
    let report;
    if (target.uart_role === 'siant') {
      report = decodeReport(bytes, target.endpoint);
      if (report.epoch !== 0 || report.seq !== 0) throw bad('探测应答不匹配');
      this.cluster.observe(target.target_id, 'report', {
        state: report.state, epoch: report.current_epoch, next_seq: report.next_seq,
        axi: report.axi_bytes, dtcm: report.dtcm_bytes, communication: 'online',
      });
    }
    this.#frame('rx', bytes, messageId, report);
    return true;
  }

  exchange(binding, token, input) {
    const session = this.#authorized(binding, token);
    const target = this.cluster.get(binding.target_id);
    this.#checkConsole(target);
    const id = input.client_message_id;
    if (typeof id !== 'string' || !/^[\w-]{1,64}$/.test(id)) throw bad('缺少有效的客户端消息 ID');
    const bytes = content(input, target);
    const key = input.format + ':' + bytes.toString('hex');
    const accepted = { client_message_id: id, length: bytes.length, status: 'sent' };
    if (session.messages.has(id)) {
      if (session.messages.get(id) !== key) throw conflict('ID_REUSED', '同一消息 ID 对应了不同字节');
      return { ...accepted, duplicate: true };
    }
    if (session.messages.size >= 1024) throw conflict('LIMIT', '本次会话已满，请释放后重新申请');
    session.messages.set(id, key);
    this.#frame('tx', bytes, id);
    // The mock console echoes the exact bytes. REPORT gets a separate encoded
    // reply. Neither operation opens a serial port or invokes external tools.
    const reply = session.role === 'console' ? bytes : mockReport(target.endpoint, 'READY', 1, 2);
    this.receive(binding, reply, id);
    return { ...accepted, duplicate: false };
  }

  subscribe(binding, token, after) {
    const session = this.#authorized(binding, token);
    if (!Number.isSafeInteger(after) || after < 0 || after > session.sequence) throw bad('非法终端游标');
    const first = session.frames[0]?.frame_seq ?? 1;
    return {
      event_type: 'terminal.subscribed', ...session.binding,
      gap: first > after + 1 ? [after + 1, first - 1] : null,
      frames: session.frames.filter(event => event.frame_seq > after),
    };
  }

  refresh(id) {
    const target = this.cluster.get(id);
    if (!target.safe_probe) return this.cluster.refresh(id);
    if (target.terminal_reason || target.maintenance || id !== this.pollTarget) {
      throw conflict('UNSAFE_QUERY', '此目标当前不允许探测');
    }
    if (this.#fault) throw conflict('QUARANTINED', this.#fault.message);
    this.#pending ??= { request_id: randomUUID(), target_id: id };
    const request = this.#pending;
    if (this.#session || this.#reservation) {
      this.#changed(id);
      return { ...request, queued: true, reason: '通路独占中，已合并排队，释放后刷新' };
    }
    this.tick();
    return { ...request, queued: false, reason: '已收到模拟 REPORT' };
  }

  // Exactly one timer per service, independent of the number of observers.
  tick() {
    this.#expire();
    if (this.#session || this.#reservation || this.#fault || !this.pollTarget) return;
    const now = this.cluster.clock();
    if (!this.#pending && now < this.due) return;
    const target = this.cluster.get(this.pollTarget);
    if (!target.safe_probe || target.terminal_reason || target.maintenance) return;
    const session = this.acquire(this.pollTarget, 'siant', 'poll');
    try {
      this.exchange(session, session.token, {
        client_message_id: 'poll', format: 'report', length: 52,
      });
      this.#interval = this.#pollAt === null ? null : now - this.#pollAt;
      this.#pollAt = now;
      this.due = now + POLL_MS;
      this.#pending = null;
    } finally {
      if (this.#session) this.release(session, session.token);
    }
  }
}
