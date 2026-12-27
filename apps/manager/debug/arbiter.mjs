import { randomUUID } from 'node:crypto';
import { isUtf8 } from 'node:buffer';
import { EventEmitter } from 'node:events';
import { Problem } from '../cluster.mjs';
import { reportProbe, decodeReport } from '../isa.mjs';
import { mockResourceGroup, mockRouterId, MockRouter, routes } from './mock-router.mjs';
import { MockReports, ReportPolls } from './report-polls.mjs';

const conflict = (code, message) => new Problem(409, code, message);
const bad = message => new Problem(400, 'INVALID_MESSAGE', message);
const MAX_LOG = 64;
const LEASE_MS = 20000;
const SWITCH_MS = 1000;
const simulatedUid = value => typeof value === 'string' && /^DEMO-UID-[A-Z0-9-]{1,32}$/.test(value) ? value : null;

// All demo mappings are fixed for the lifetime of the service. Do not publish
// route keys or derive them from an endpoint, slot or table position.
const identityFields = [
  'target_id', 'board_id', 'parent_board_id', 'mcu_slot', 'node_id', 'endpoint',
  'part', 'board_revision', 'profile', 'expected_uid', 'router_id', 'mapping_revision', 'uart_role',
];

function idle(evidence) {
  return evidence?.known === true && evidence.selected === null &&
    evidence.busy === false && evidence.pending_selection === false;
}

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
  #reservation = null;
  #lastChange = null;
  #inventory = new Map();

  constructor(cluster, adapter = new MockRouter(cluster.targets.values(), cluster.clock), journal, pollOptions) {
    super();
    this.cluster = cluster;
    this.adapter = adapter;
    this.journal = journal;
    for (const [id, target] of cluster.targets) {
      this.#inventory.set(id, Object.freeze({
        ...Object.fromEntries(identityFields.map(field => [field, target[field]])),
        route_key: routes.get(id),
      }));
    }
    const latest = journal?.routes(1)[0];
    if (latest) {
      this.#generation = BigInt(latest.generation);
      this.#lastChange = latest.at_ms;
      if (!['released', 'recovered'].includes(latest.phase)) {
        // Old session credentials cannot be replayed. A fresh mock device can
        // appear idle even when the last process never finished its release.
        this.#fault = {
          target_id: latest.target_id, purpose: latest.purpose, job_id: latest.job_id,
          code: 'RESTART_UNKNOWN', message: '上次调试通路未确认断开，需复查',
          mapping_revision: latest.mapping_revision, actual: latest.actual,
          expected_uid: latest.expected_uid, actual_uid: latest.actual_uid,
        };
      }
    }
    this.polls = new ReportPolls(cluster, pollOptions);
    this.reports = new MockReports();
    this.cluster.routers = [this.status()];
  }

  audit() {
    return {
      service_id: this.cluster.serviceId, mode: 'mock', inventory_revision: this.cluster.revision,
      router: this.status(), entries: this.journal?.routes() ?? [],
    };
  }

  #record(phase, session = this.#session, reason = null) {
    if (!this.journal) return;
    const fault = this.#fault;
    const target_id = session?.binding.target_id ?? fault?.target_id ?? null;
    const original = this.#inventory.get(target_id);
    const expected_uid = simulatedUid(fault ? fault.expected_uid : original?.expected_uid);
    const purpose = session?.purpose ?? fault?.purpose ?? null;
    const confirmed = ['held', 'releasing'].includes(phase);
    try {
      this.journal.recordRoute({
        service_id: this.cluster.serviceId, at_ms: this.cluster.clock(), phase, target_id, purpose, reason,
        generation: String(this.#generation),
        mapping_revision: fault?.mapping_revision ?? original?.mapping_revision ?? this.cluster.revision,
        job_id: purpose === 'deployment' ? fault?.job_id ?? this.#reservation?.job_id ?? null : null,
        code: fault?.code ?? null, actual: confirmed ? target_id : fault?.actual ?? null,
        expected_uid, actual_uid: confirmed ? expected_uid : simulatedUid(fault?.actual_uid),
      });
    } catch {
      this.#session = null;
      this.#fault = {
        target_id, purpose, expected_uid, mapping_revision: original?.mapping_revision,
        code: 'AUDIT_UNAVAILABLE', message: '模拟通路审计不可用，已暂停操作',
        job_id: purpose === 'deployment' ? this.#reservation?.job_id ?? null : null,
      };
      this.#changed(target_id);
      throw conflict('AUDIT_UNAVAILABLE', this.#fault.message);
    }
  }

  #capabilities() {
    let c;
    try { c = this.adapter.capabilities(); } catch { /* Missing evidence is unavailable. */ }
    const known = c?.adapter === 'MockRouter' && c.router_id === mockRouterId &&
      c.resource_group === mockResourceGroup && c.physical === false;
    return {
      adapter: 'MockRouter', router_id: mockRouterId, resource_group: mockResourceGroup, physical: false,
      available: known && c.available === true, exclusive: known && c.exclusive === true,
      can_disconnect: known && c.can_disconnect === true,
      can_readback: known && c.can_readback === true,
      can_detect_external: known && c.can_detect_external === true,
      channels: known && Array.isArray(c.channels)
        ? ['uart', 'mock_update'].filter(channel => c.channels.includes(channel)) : [],
    };
  }

  #supports(channel) {
    const c = this.#capabilities();
    return c.available && c.exclusive && c.can_disconnect && c.can_readback && c.can_detect_external &&
      (channel === undefined || c.channels.includes(channel));
  }

  #sameMapping(id, target) {
    const original = this.#inventory.get(id);
    return target && original && target.target_id === id && target.router_id === mockRouterId &&
      target.mode === 'mock' && target.mapping_revision === this.cluster.revision &&
      simulatedUid(target.expected_uid) && original.route_key && routes.get(id) === original.route_key &&
      identityFields.every(field => target[field] === original[field]);
  }

  #readback() {
    try {
      const evidence = this.adapter.inspect();
      const age = this.cluster.clock() - evidence?.observed_at_ms;
      if (evidence?.known === true && Number.isSafeInteger(evidence.observed_at_ms) &&
          age >= 0 && age <= SWITCH_MS) return evidence;
    } catch { /* An unavailable adapter provides no usable evidence. */ }
    return { known: false, selected: null };
  }

  status() {
    const active = this.#session;
    return {
      ...this.#capabilities(), revision: String(this.#revision),
      generation: String(this.#generation), changed_at_ms: this.#lastChange,
      requested_target: active?.binding.target_id ?? this.#fault?.target_id ?? null,
      confirmed_target: active?.binding.target_id ?? null,
      owner: active?.purpose ?? null, fault: this.#fault,
      waiting_job: this.#reservation,
      poll: this.polls.status(!!(active || this.#fault || this.#reservation)),
    };
  }

  #changed(targetId, reason = 'released') {
    const prior = this.cluster.routers[0];
    this.#revision++;
    this.#lastChange = this.cluster.clock();
    const state = this.status();
    this.cluster.routers = [state];
    this.cluster.publish('router.changed', targetId, state);
    const fault = state.fault;
    if (prior?.owner === 'terminal' && state.owner !== 'terminal') {
      this.cluster.publish('session.ended', prior.confirmed_target, {
        revision: state.revision, generation: prior.generation, router_id: state.router_id,
        reason: fault ? 'isolated' : reason, code: fault?.code ?? null,
      });
    }
    if (fault && (fault.code !== prior?.fault?.code || fault.target_id !== prior?.fault?.target_id)) {
      this.cluster.publish('alert.raised', fault.target_id, {
        revision: state.revision, generation: state.generation, router_id: state.router_id,
        source: 'router', code: fault.code, job_id: fault.job_id,
      });
    }
  }

  isolate(targetId, message, actualUid, jobId) {
    // assertHeld, hold or finish may already have quarantined this exact
    // operation. Keep the failing observation, not an earlier job UID or a
    // second inspection of a selector that might have moved since the fault.
    if (jobId && !this.#session && this.#fault?.job_id === jobId &&
        this.#fault.target_id === targetId && this.#fault.code !== 'RESTART_UNKNOWN') return;
    try { this.#quarantine(targetId, message, 'REVIEW_REQUIRED', { actualUid, jobId }); }
    catch (error) { if (error.code !== 'QUARANTINED') throw error; }
  }

  #quarantine(targetId, message, code, { actualUid, jobId, observation } = {}) {
    const purpose = jobId ? 'deployment' : this.#session?.purpose ?? this.#fault?.purpose ?? null;
    this.#session = null;
    const actual = (observation ?? this.#readback()).selected;
    this.#fault = {
      target_id: targetId, message, code, purpose,
      job_id: purpose === 'deployment' ? jobId ?? this.#reservation?.job_id ?? null : null,
      actual: this.cluster.targets.has(actual?.target_id) ? actual.target_id : null,
      mapping_revision: this.#inventory.get(targetId)?.mapping_revision,
      expected_uid: simulatedUid(this.#inventory.get(targetId)?.expected_uid),
      actual_uid: simulatedUid(actualUid ?? actual?.uid),
    };
    this.#record('isolated');
    this.#changed(targetId);
    throw conflict('QUARANTINED', message);
  }

  recover(jobId) {
    if (!this.#fault || this.#session) throw conflict('NOT_ISOLATED', '不在可恢复的隔离状态');
    if (this.#fault.purpose === 'deployment' && (!jobId || jobId !== this.#fault.job_id)) {
      throw conflict('REVIEW_REQUIRED', '须在原模拟更新任务中复核');
    }
    const targetId = this.#fault.target_id;
    this.#record('recovering');
    try {
      const deadline_ms = this.cluster.clock() + SWITCH_MS;
      if (!this.#supports()) throw new Error();
      const result = this.adapter.recover({ deadline_ms });
      const observed = this.#readback();
      if (!idle(result) || result.synchronized !== true || !idle(observed) ||
          !this.#supports() || this.cluster.clock() >= deadline_ms) throw new Error();
    } catch {
      this.#record('isolated');
      this.#changed(targetId);
      throw conflict('UNKNOWN', '模拟路径尚未确认断开，保持隔离');
    }
    this.#record('recovered');
    this.#fault = null;
    this.#changed(targetId);
  }

  close() {
    // A deployment is owned by the job journal, never by the browser lease.
    if (this.#session && this.#session.purpose !== 'deployment') {
      try { this.#release('shutdown'); } catch { /* Last durable checkpoint remains isolated. */ }
    }
  }

  #interactive(id, target, role) {
    if (target.terminal_reason) return false;
    if (role === 'siant') return this.polls.ready(id);
    return role === 'console' && this.cluster.host.allowsDebug(id, role);
  }

  #verify() {
    const session = this.#session;
    const { binding, role } = session;
    const id = binding.target_id;
    const target = this.cluster.targets.get(id);
    const deployment = session.purpose === 'deployment';
    if (!this.#sameMapping(id, target) || target.maintenance !== deployment ||
        !(deployment ? this.cluster.host.ready(id) : this.#interactive(id, target, role))) {
      this.#quarantine(id, '目标映射、权限或串口用途发生变化', 'MAPPING_CHANGED');
    }
    if (!this.#supports(session.channel)) {
      this.#quarantine(id, '模拟适配器能力发生变化，已隔离共享组', 'CAPABILITY_CHANGED');
    }
    const observation = this.#readback();
    const { known, selected, busy, pending_selection } = observation;
    if (!known || busy !== true || pending_selection !== false ||
        selected?.target_id !== id || selected.operationId !== binding.session_id ||
        selected.channel !== session.channel ||
        !target.expected_uid || selected.uid !== target.expected_uid ||
        selected.board_revision !== target.board_revision || selected.part !== target.part) {
      this.#quarantine(id, '模拟路由或 UID 核验失败，已隔离共享组', 'READBACK_FAILED', { observation });
    }
    return target;
  }

  #checkConsole(target) {
    if (target.uart_role !== 'console') return;
    const health = target.fields.communication;
    const age = this.cluster.clock() - health?.received_at_ms;
    if (!health || health.value !== 'online' || !Number.isSafeInteger(health.received_at_ms) ||
        !Number.isSafeInteger(health.ttl_ms) || age < 0 || age >= health.ttl_ms) {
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
    if (target.mode !== 'mock' || target.mapping_revision !== this.cluster.revision ||
        target.maintenance !== deployment || target.uart_role !== role || (purpose === 'poll' && role !== 'siant') ||
        (!deployment && !this.#interactive(id, target, role))) {
      throw conflict('UNSUPPORTED', target.terminal_reason ?? '此目标或模式无法申请调试');
    }
    if (deployment && !this.cluster.host.ready(id)) {
      throw conflict('HOST_PENDING', '模拟 Host 未确认排空，禁止切换');
    }
    if (!deployment) this.#checkConsole(target);
    const binding = { session_id: randomUUID(), target_id: id, generation: String(++this.#generation) };
    const session = {
      binding, role, purpose, mapping: target.mapping_revision, token: randomUUID(),
      channel: deployment ? 'mock_update' : 'uart',
      expires: this.cluster.clock() + LEASE_MS, frames: [], sequence: 0, messages: new Map(),
    };
    this.#session = session;
    if (!this.#sameMapping(id, target)) {
      this.#quarantine(id, '登记映射已变化，禁止选路', 'MAPPING_CHANGED');
    }
    const observation = this.#readback();
    if (!this.#supports(session.channel) || !idle(observation)) {
      this.#quarantine(id, '模拟适配器未就绪或路径未停稳', 'NOT_IDLE', { observation });
    }
    this.#record('selecting');
    const deadline_ms = this.cluster.clock() + SWITCH_MS;
    try {
      const decision = this.adapter.select(this.#inventory.get(id).route_key, binding.session_id, {
        channel: session.channel, deadline_ms,
      });
      if (decision?.known !== true || this.cluster.clock() >= deadline_ms) throw new Error();
    } catch {
      this.#quarantine(id, '模拟选路结果未知，需复核', 'SELECT_UNKNOWN');
    }
    this.#verify();
    this.#record('held');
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
    if (!this.#session || this.#session.purpose === 'deployment') return;
    const remaining = this.#session.expires - this.cluster.clock();
    if (remaining <= 0 || remaining > LEASE_MS) this.#release('expired');
  }

  #release(reason = 'released') {
    this.#verify();
    const { binding } = this.#session;
    this.#record('releasing');
    const deadline_ms = this.cluster.clock() + SWITCH_MS;
    let observation;
    try {
      const result = this.adapter.disconnect(binding.session_id, { deadline_ms });
      observation = this.#readback();
      if (!idle(result) || !idle(observation) || !this.#supports(this.#session.channel) ||
          this.cluster.clock() >= deadline_ms) throw new Error();
    } catch {
      this.#quarantine(binding.target_id, '模拟通路断开结果未知', 'RELEASE_UNKNOWN', { observation });
    }
    this.#record('released', this.#session, reason);
    this.#session = null;
    this.#changed(binding.target_id, reason);
  }

  release(binding, token) {
    this.#authorized(binding, token);
    this.#release();
    return { released: true };
  }

  #frame(direction, bytes, messageId, report, issue) {
    const session = this.#session;
    const event = {
      event_type: 'terminal.frame', service_id: this.cluster.serviceId, ...session.binding,
      frame_seq: ++session.sequence, observed_at_ms: this.cluster.clock(),
      direction, client_message_id: messageId, length: bytes.length, hex: bytes.toString('hex'), report,
    };
    if (issue) event.report_issue = issue;
    session.frames.push(event);
    if (session.frames.length > MAX_LOG) session.frames.shift();
    this.emit('frame', event);
    return event.frame_seq;
  }

  // The full binding travels with a callback, never just the reopened serial reference.
  receive(binding, bytes, messageId) {
    this.#expire();
    if (this.#session?.purpose === 'deployment' || !sameBinding(this.#session?.binding, binding)) return false;
    const target = this.#verify();
    const receipt = this.#session.probe;
    let report;
    if (target.uart_role === 'siant') {
      // A probe has no normal ISA sequence. The adapter callback must belong
      // to this single, still open request as well as the active lease.
      if (!receipt || receipt.client_message_id !== messageId) return false;
      this.#session.probe = null;
      try {
        report = decodeReport(bytes, target.endpoint);
        if (report.epoch !== 0 || report.seq !== 0) {
          throw Object.assign(new Error('探测应答不匹配'), { report_issue: 'SEQUENCE' });
        }
      } catch (error) {
        if (!error.report_issue) throw error;
        receipt.report_issue = error.report_issue;
        // Never echo an unsolicited, oversized, wrong-endpoint or ordinary
        // command reply into this probe's private transcript.
        if (Buffer.isBuffer(bytes) && bytes.length === 52 && bytes[5] === target.endpoint &&
            bytes.readUInt32LE(0) === 0x01004153 && bytes[4] === 0x81 &&
            bytes.readUInt32LE(8) === 0 && bytes.readUInt32LE(12) === 0) {
          receipt.rx_frame_seq = this.#frame('rx', bytes, messageId, undefined, error.report_issue);
        }
        return false;
      }
      this.cluster.observe(target.target_id, 'report', {
        state: report.state, epoch: report.current_epoch, next_seq: report.next_seq,
        axi: report.axi_bytes, dtcm: report.dtcm_bytes, communication: 'online',
      });
      if (this.#session.purpose === 'terminal') {
        this.polls.successfulReport(target.target_id, this.cluster.clock());
        this.#changed(target.target_id);
      }
    }
    const seq = this.#frame('rx', bytes, messageId, report);
    if (receipt) receipt.rx_frame_seq = seq;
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
    const prior = session.messages.get(id);
    if (prior) {
      if (prior.key !== key) throw conflict('ID_REUSED', '同一消息 ID 对应了不同字节');
      return { ...prior.receipt, duplicate: true };
    }
    if (session.messages.size >= 1024) throw conflict('LIMIT', '本次会话已满，请释放后重新申请');
    const receipt = { client_message_id: id, length: bytes.length, status: 'sent', rx_frame_seq: null };
    session.messages.set(id, { key, receipt });
    receipt.tx_frame_seq = this.#frame('tx', bytes, id);
    // This synchronous mock owns one reply slot. A timeout retires that slot,
    // so neither a late packet nor a repeated message can refresh the MCU.
    if (session.role === 'siant') {
      const reply = this.reports.answer(target);
      session.probe = receipt;
      try {
        receipt.probe_error = reply === null ? 'NO_RESPONSE' :
          this.receive(binding, reply, id) ? null : 'INVALID_REPORT';
      } finally { session.probe = null; }
      this.#authorized(binding, token);
    } else if (this.receive(binding, bytes, id)) receipt.rx_frame_seq = session.sequence;
    return { ...receipt, duplicate: false };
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
    if (!this.polls.ready(id)) throw conflict('UNSAFE_QUERY', '此目标当前不允许探测');
    if (this.#fault) throw conflict('QUARANTINED', this.#fault.message);
    const request = this.polls.request(id);
    if (this.#session || this.#reservation) {
      this.#changed(id);
      return { ...request, queued: true, reason: '通路独占中，已合并排队，释放后刷新' };
    }
    const result = this.tick();
    if (result?.target_id !== id) return { ...request, queued: true, reason: '已合并排队，等待此前请求完成' };
    const reason = { NO_RESPONSE: '模拟 REPORT 未应答，保留上次观测',
      INVALID_REPORT: '模拟 REPORT 校验失败，保留上次观测' };
    return { ...request, queued: false, error: result.error, reason: reason[result.error] ?? '已收到模拟 REPORT' };
  }

  // Exactly one timer per service, independent of the number of observers.
  tick() {
    this.#expire();
    if (this.#session && this.#session.purpose !== 'deployment') this.#verify();
    if (this.#session || this.#reservation || this.#fault) return;
    const id = this.polls.next(this.cluster.clock());
    if (!id) return;
    const session = this.acquire(id, 'siant', 'poll');
    let result;
    try {
      result = this.exchange(session, session.token, { client_message_id: 'poll', format: 'report', length: 52 });
    } finally {
      if (this.#session) this.release(session, session.token);
    }
    this.polls.complete(id, this.cluster.clock(), result.probe_error);
    this.#changed(id);
    return { target_id: id, error: result.probe_error };
  }
}
