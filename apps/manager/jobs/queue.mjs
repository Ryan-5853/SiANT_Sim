import { randomUUID } from 'node:crypto';
import { Problem } from '../cluster.mjs';
import { Firmware, digest } from './firmware.mjs';
import { Journal } from './journal.mjs';
import { checkCommand, checkHandoff, checkHistory, checkPreflight, checkResult, pendingProof } from './admission.mjs';

const phases = ['identity', 'writing', 'verify', 'reset', 'startup', 'self_test'];
const DRAIN_MS = 15000;
const terminal = ['passed', 'failed', 'skipped', 'not_run', 'review'];
const conflict = (code, message) => new Problem(409, code, message);
const invalid = message => new Problem(400, 'INVALID_PLAN', message);

function mapping(target) {
  const { target_id, board_id, mcu_slot, node_id, endpoint, part, board_revision,
    expected_uid, mapping_revision, router_id, uart_role, profile } = target;
  return { target_id, board_id, mcu_slot, node_id, endpoint, part, board_revision,
    expected_uid, mapping_revision, router_id, uart_role, profile };
}

function eligibility(target, artifact, now) {
  const observed = name => {
    const field = target.fields[name];
    if (field?.source !== 'diagnostic') return null;
    if (!Number.isSafeInteger(field.received_at_ms) || now < field.received_at_ms) {
      throw conflict('CLOCK_CHANGED', '诊断时间异常，请核对服务时间并重新观测');
    }
    return now - field.received_at_ms < field.ttl_ms ? field.value : null;
  };
  const current = observed('running_build');
  const image = observed('running_image_sha256');
  const input = observed('running_input_sha256');
  const check = observed('self_check');
  const skip = !target.maintenance && current === artifact.build_id &&
    image === artifact.image_sha256 && input === artifact.input_sha256 && check === '模拟命令自检通过';
  return {
    current, current_image_sha256: image, current_input_sha256: input, skip,
    observed_digest: digest({ current, image, input, check, maintenance: target.maintenance, skip }),
  };
}

function summary(job) {
  const { job_id, revision, status, created_ms, retry_of, scenario, cancel_requested, preview_id } = job;
  const counts = { total: job.items.length, passed: 0, failed: 0, skipped: 0, not_run: 0, review: 0 };
  for (const item of job.items) {
    if (item.phase === 'awaiting_host') counts.awaiting_host = (counts.awaiting_host ?? 0) + 1;
    else if (terminal.includes(item.phase)) counts[item.phase]++;
  }
  return { job_id, preview_id, revision, status, created_ms, retry_of, scenario, cancel_requested, counts };
}

function ensureIds(list) {
  if (!Array.isArray(list) || list.some(id => typeof id !== 'string')) throw invalid('目标必须来自设备清单');
}

function samePlan(job, data, retryOf) {
  if (job.preview_id !== data.preview_id || job.plan_digest !== data.plan_digest || job.retry_of !== retryOf) {
    throw conflict('IDEMPOTENCY_CONFLICT', '同一幂等键已用于另一个计划');
  }
}

// The queue owns each server-side job. A page, socket or terminal lease cannot
// cancel the running stage. The timer schedules demonstrations, never MCU cost.
export class Queue {
  #previews = new Map();
  #jobs = new Map();
  #unpublished = new WeakSet();
  #pending = new Map();
  #held = null;

  constructor(cluster, router, { journal = new Journal(), firmware = new Firmware() } = {}) {
    this.cluster = cluster;
    this.router = router;
    this.db = journal;
    this.cluster.saveAlert = (event, revision) => journal.recordAlert(event, revision);
    this.firmware = firmware;
    for (const job of journal.history()) {
      this.#jobs.set(job.job_id, job);
      this.#restore(job);
      this.#updatePlans(job, true, false);
    }
    this.#summarize();
    this.#reserve();
  }

  #summarize() {
    this.cluster.jobs = [...this.#jobs.values()].reverse().slice(0, 25).map(summary);
  }

  #updatePlans(job, created, notify = true) {
    for (const item of job.items) {
      const target = this.cluster.targets.get(item.target_id);
      if (!target) continue;
      if (created) {
        target.planned_build = item.artifact.build_id;
        target.planned_image_sha256 = item.artifact.image_sha256;
        target.planned_input_sha256 = item.artifact.input_sha256;
      }
      // Keep all open reservations, including jobs that have rotated off the
      // dashboard. Completing an older job must not hide its successor.
      let pending = this.#pending.get(item.target_id);
      if (!pending) this.#pending.set(item.target_id, pending = new Map());
      if (terminal.includes(item.phase)) pending.delete(job.job_id);
      else pending.set(job.job_id, item.phase);
      const current = pending.entries().next().value;
      const prior = target.pending_update;
      const next = current ? { job_id: current[0], phase: current[1], count: pending.size } : null;
      target.pending_update = next;
      if (notify && (created || prior?.job_id !== next?.job_id || prior?.phase !== next?.phase ||
          prior?.count !== next?.count)) this.cluster.planChanged(item.target_id);
    }
  }

  #save(job, item = null, key = null) {
    job.revision = String(BigInt(job.revision) + 1n);
    if (key) this.db.create(job, key);
    else this.db.save(job);
    this.#jobs.set(job.job_id, job);
    if (item?.phase === 'passed' && item.admission?.accepted) {
      // A failed journal write cannot quietly return the MCU to the Host.
      this.cluster.maintenance(item.target_id, false);
      if (item.admission.code === 'OK') {
        this.cluster.host.sample(item.target_id, { state: 'IDLE', communication: 'online' });
      }
    }
    this.#updatePlans(job, !!key);
    this.#summarize();
    this.cluster.publish('job.changed', item?.target_id ?? null, summary(job));
    // Each saved job revision can include several steps. Send their small
    // indices only after the journal commit. Keep detailed evidence in GET.
    for (const row of job.items) {
      for (const [index, step] of row.steps.entries()) {
        if (!this.#unpublished.delete(step)) continue;
        const signal = {
          job_id: job.job_id, revision: job.revision, step: index + 1, phase: step.phase,
          at_ms: step.at_ms, generation: step.generation, code: step.code,
        };
        this.cluster.publish('job.step', row.target_id, signal);
        if (step.phase !== 'review' && row.error && row.error === step.code) {
          this.cluster.publish('alert.raised', row.target_id, { ...signal, source: 'job' });
        }
      }
    }
  }

  #step(item, phase, code, evidence = {}, generation = item.generation ?? null) {
    const step = { phase, code, evidence, at_ms: this.cluster.clock(), generation };
    item.steps.push(step);
    this.#unpublished.add(step);
  }

  #restore(job) {
    // A crash between committing "writing" and receiving evidence is ambiguous.
    // Conservatively stop this group instead of blindly continuing at startup.
    const interrupted = this.router.status().fault;
    const restoredIsolation = job.status === 'needs_review' &&
      interrupted?.purpose === 'deployment' && interrupted.job_id === job.job_id;
    if (job.status === 'running' || (job.status === 'queued' && interrupted?.job_id === job.job_id)) {
      const current = job.items.find(item => phases.includes(item.phase) || item.phase === 'draining' ||
        (item.phase === 'queued' && interrupted?.job_id === job.job_id && interrupted.target_id === item.target_id));
      if (current) {
        this.#step(current, current.phase, 'RESTART_UNKNOWN');
        if (current.phase === 'writing') this.#unknownWrite(current);
        current.phase = 'review';
        current.error = 'RESTART_UNKNOWN';
        this.#stop(job, 'needs_review');
        this.#save(job, current);
      }
    }
    for (const item of job.items) {
      // Do not manufacture a new incident on every restart while the same
      // route is already quarantined for this job. A missing or mismatched
      // checkpoint still requires isolation before the queue can proceed.
      if (item.phase === 'review' && !(restoredIsolation && interrupted.target_id === item.target_id)) {
        this.router.isolate(item.target_id, '上次操作结果未知，需先复查模拟目标', item.actual_uid, job.job_id);
      }
      if (!this.cluster.targets.has(item.target_id)) continue;
      if (item.writes || item.write_unknown) this.cluster.invalidateExecution(item.target_id);
      if (item.phase === 'review' || item.phase === 'awaiting_host' || item.failed_maintenance) {
        this.cluster.maintenance(item.target_id, true);
      }
      if (item.phase === 'passed' || item.phase === 'awaiting_host') {
        try {
          this.#checkMapping(item);
          checkHistory(job, item);
        } catch (error) {
          if (!(error instanceof Problem)) throw error;
          // Preserve the journal. Discard any earlier diagnostic claim for
          // this target until a later coherent receipt supersedes this one.
          this.cluster.invalidateExecution(item.target_id);
          this.cluster.maintenance(item.target_id, true);
          const fields = this.cluster.get(item.target_id).fields;
          for (const key of ['last_written','running_build','running_image_sha256','running_input_sha256','self_check']) {
            delete fields[key];
          }
          continue;
        }
        if (item.phase === 'passed') this.cluster.maintenance(item.target_id, false);
      }
      for (const [key, field] of Object.entries(item.diagnostics ?? {})) {
        this.cluster.observe(item.target_id, 'diagnostic', { [key]: field.value }, field.at_ms, false);
      }
    }
  }

  catalog() { return this.firmware.catalog(); }

  #lookup(id) {
    const job = this.#jobs.get(id);
    if (!job) throw new Problem(404, 'NO_JOB', '没有对应的模拟任务');
    return job;
  }

  get(id) {
    const job = this.#lookup(id);
    return structuredClone({ ...job, counts: summary(job).counts });
  }

  alerts(targetId, before) {
    this.cluster.get(targetId);
    let page;
    try { page = this.db.alerts(targetId, before); }
    catch { throw new Problem(503, 'ALERT_STORE', '告警归档当前不可读取'); }
    if (!page) throw new Problem(404, 'NO_ALERT', '此目标没有对应的告警记录');
    return {
      service_id: this.cluster.serviceId, inventory_revision: this.cluster.revision, mode: 'mock',
      target_id: targetId, server_time_ms: this.cluster.clock(), unsaved: this.cluster.unsavedAlerts(targetId),
      ...page,
    };
  }

  history(targetId, before) {
    const recent = this.cluster.recent(targetId);
    const related = [...this.#jobs.values()].reverse().filter(job => job.items.some(item => item.target_id === targetId));
    const start = before ? related.findIndex(job => job.job_id === before) + 1 : 0;
    if (before && !start) throw new Problem(404, 'NO_JOB', '此目标没有对应的模拟任务');
    const deployments = related.slice(start, start + 8).map(job => {
      const row = job.items.find(item => item.target_id === targetId);
      const { job_id, created_ms, revision, status, retry_of } = job;
      const { phase, generation, error, writes, write_unknown, board_id, mcu_slot, artifact } = row;
      return {
        job_id, created_ms, revision, status, retry_of, board_id, mcu_slot, phase,
        generation: generation ?? null, error: error ?? null, writes, write_unknown: !!write_unknown,
        build_id: artifact.build_id, image_sha256: artifact.image_sha256,
        steps: row.steps.length, last_step_ms: row.steps.at(-1)?.at_ms ?? null,
      };
    });
    return {
      service_id: this.cluster.serviceId, inventory_revision: this.cluster.revision, mode: 'mock',
      target_id: targetId, cursor: String(this.cluster.cursor), server_time_ms: this.cluster.clock(),
      ...recent, deployments, total: related.length, offset: start,
      next: start + deployments.length < related.length ? deployments.at(-1).job_id : null,
      routes: this.db.routes(256).filter(row => row.target_id === targetId &&
        ['held','released','isolated','recovered'].includes(row.phase)).slice(0,16),
    };
  }

  // One shared deployment queue runs in journal insertion order. A read-only
  // review restores the route, not consent to repeat an earlier write. Bind
  // approvals to a durable outcome even if the UID, diagnostics and time repeat.
  #lastOutcome(id) {
    const latest = [...this.#jobs.values()].findLast(job => {
      const row = job.items.find(item => item.target_id === id);
      return row?.phase === 'passed' || (row?.phase === 'failed' &&
        (row.failed_maintenance || row.steps.at(-1)?.code === 'IDENTITY_RECHECKED'));
    });
    return latest?.job_id ?? null;
  }

  #superseded(item) {
    // Older plans had no binding. They remain usable only without a newer
    // outcome to acknowledge (or as a verified no-write skip at dequeue).
    return (item.observed_job_id ?? null) !== this.#lastOutcome(item.target_id);
  }

  #checkAwaiting(id) {
    if ([...this.#jobs.values()].some(job => job.status === 'awaiting_host' &&
        job.items.some(item => item.target_id === id && item.phase === 'awaiting_host'))) {
      throw conflict('HOST_ADMISSION', '已有自检通过的任务等待 Host 接纳，不允许重复写入');
    }
  }

  #targets(data) {
    const boards = data.board_ids ?? [], targets = data.target_ids ?? [];
    ensureIds(boards);
    ensureIds(targets);
    const unique = new Set(targets);
    for (const boardId of boards) {
      const board = this.cluster.boards.find(b => b.board_id === boardId);
      if (!board) throw invalid('未登记的计算板');
      for (const id of board.target_ids) unique.add(id);
    }
    if (!unique.size) throw invalid('请至少选择一颗 MCU');
    // Canonical inventory order also fixes the target of a requested fault.
    const ordered = [...this.cluster.targets.values()].filter(t => unique.has(t.target_id));
    if (ordered.length !== unique.size || ordered.some(t => t.mode !== 'mock')) {
      throw invalid('只能使用已登记的模拟目标');
    }
    if (data.retry_of) {
      const old = this.#lookup(data.retry_of);
      if (!['failed', 'cancelled', 'stopped'].includes(old.status) || ordered.some(t =>
        !old.items.some(item => item.target_id === t.target_id && ['failed', 'not_run'].includes(item.phase)))) {
        throw conflict('NOT_RETRYABLE', '仅可重试已停止任务的失败或未执行目标');
      }
    }
    return ordered;
  }

  preview(data) {
    if (data.profile !== 'command') throw invalid('仅有命令节点能力，缺少数据与推理功能集');
    const targets = this.#targets(data);
    const scenario = data.scenario ?? 'normal';
    if (!['normal', 'wrong_uid', 'self_test_failure', 'write_timeout'].includes(scenario) ||
        (scenario !== 'normal' && targets.length < 2)) throw invalid('故障演示需要至少两颗 MCU');
    if (this.router.status().fault) throw conflict('QUARANTINED', '共享组已隔离，需先复查原任务');
    const catalog = this.catalog();
    const items = targets.map(target => {
      this.#checkAwaiting(target.target_id);
      const item = mapping(target);
      if (!item.expected_uid || item.profile !== data.profile || item.mapping_revision !== this.cluster.revision) {
        throw conflict('INCOMPATIBLE', '目标身份、映射或功能集不兼容');
      }
      const result = this.firmware.stage('preflight', item, null);
      if (result.ok !== true || result.code !== 'OK') throw conflict('PREFLIGHT_FAILED', result.code);
      const planned = structuredClone({ ...item, artifact: result.artifact, preflight: result.evidence });
      checkPreflight(planned, catalog);
      return { ...planned, ...eligibility(target, result.artifact, this.cluster.clock()),
        observed_job_id: this.#lastOutcome(item.target_id) };
    });
    const plan = {
      mode: 'mock', inventory_revision: this.cluster.revision, firmware_revision: catalog.firmware_revision,
      profile: data.profile, retry_of: data.retry_of ?? null, strategy: 'pause', scenario, items,
    };
    const issued_ms = this.cluster.clock();
    const preview = {
      ...plan, preview_id: randomUUID(), plan_digest: digest(plan),
      issued_ms, expires_ms: issued_ms + 600000, owner: this.router.status().owner,
    };
    if (this.#previews.size >= 100) this.#previews.delete(this.#previews.keys().next().value);
    this.#previews.set(preview.preview_id, preview);
    return structuredClone(preview);
  }

  #checkMapping(item) {
    const target = this.cluster.get(item.target_id);
    if (target.mode !== 'mock' || target.mapping_revision !== this.cluster.revision ||
        digest(mapping(target)) !== digest(mapping(item))) {
      throw conflict('MAPPING_CHANGED', '映射已改变，请重新预检');
    }
    return target;
  }

  submit(data, retryOf = null) {
    const key = data.idempotency_key;
    if (typeof key !== 'string' || !/^[\w-]{8,80}$/.test(key)) throw invalid('需要有效幂等键');
    const existing = this.db.lookup(key);
    if (existing) {
      samePlan(existing, data, retryOf);
      return this.get(existing.job_id);
    }
    const plan = this.#previews.get(data.preview_id);
    const now = this.cluster.clock();
    if (!plan || now < plan.issued_ms || now >= plan.expires_ms) {
      throw conflict('EXPIRED', '预检已失效，请重新预检');
    }
    samePlan(plan, data, retryOf);
    if (this.router.status().fault) throw conflict('QUARANTINED', '共享组已隔离');
    const catalog = this.catalog();
    if (plan.firmware_revision !== catalog.firmware_revision) {
      throw conflict('FIRMWARE_CHANGED', '固件配置发生变化，请重新预检');
    }
    for (const item of plan.items) {
      checkPreflight(item, catalog);
      this.#checkAwaiting(item.target_id);
      const target = this.#checkMapping(item);
      const observed = eligibility(target, item.artifact, this.cluster.clock());
      if (this.#superseded(item) || observed.observed_digest !== item.observed_digest) {
        throw conflict('PLAN_CHANGED', '目标更新记录、维护状态、版本、摘要或自检已变化，请重新预检');
      }
    }
    if ([...this.#jobs.values()].some(j => j.preview_id === plan.preview_id)) {
      throw conflict('SUBMITTED', '此预检已提交');
    }
    const job = {
      ...structuredClone(plan), job_id: randomUUID(), operator: 'local-mock',
      revision: '0', created_ms: this.cluster.clock(), status: 'queued', cancel_requested: false,
    };
    for (const item of job.items) {
      item.phase = item.skip ? 'skipped' : 'queued';
      item.steps = [];
      item.writes = 0;
      this.#step(item, 'preflight', item.skip ? 'ALREADY_CURRENT' : 'OK', item.preflight);
    }
    if (job.items.every(item => item.skip)) job.status = 'completed';
    this.#save(job, null, key);
    this.#reserve();
    return this.get(job.job_id);
  }

  #active() {
    return [...this.#jobs.values()].find(j => ['queued', 'running'].includes(j.status));
  }

  #current(job) { return job.items.find(item => !terminal.includes(item.phase)); }

  #reserve() {
    const job = this.#active();
    if (this.router.status().fault) return;
    const item = job && this.#current(job);
    this.router.reserve(item ? job.job_id : null, item?.target_id ?? null);
  }

  #stop(job, status) {
    job.status = status;
    for (const item of job.items) {
      if (item.phase === 'queued') item.phase = 'not_run';
    }
  }

  cancel(id) {
    const job = this.#lookup(id);
    if (!['queued', 'running'].includes(job.status) || job.cancel_requested) return this.get(id);
    job.cancel_requested = true;
    const current = this.#current(job);
    if (current?.phase === 'queued') this.#stop(job, 'cancelled');
    else {
      // Already selected. Do not switch away until a safe end of this target.
      for (const item of job.items) if (item.phase === 'queued') item.phase = 'not_run';
    }
    this.#save(job, current);
    this.#reserve();
    return this.get(id);
  }

  #diagnose(item, values) {
    item.diagnostics ??= {};
    const at_ms = this.cluster.clock();
    for (const [key, value] of Object.entries(values)) item.diagnostics[key] = { value, at_ms };
    if (this.cluster.targets.has(item.target_id)) this.cluster.observe(item.target_id, 'diagnostic', values, at_ms);
  }

  #unknownWrite(item) {
    item.write_unknown = true;
    if (this.cluster.targets.has(item.target_id)) this.cluster.invalidateExecution(item.target_id);
    this.#diagnose(item, { last_written: null, running_build: null, self_check: null,
      running_image_sha256: null, running_input_sha256: null });
  }

  #unlock(item, isolateTarget = false) {
    if (this.#held) this.router.finish(this.#held);
    this.#held = null;
    item.failed_maintenance = isolateTarget;
    if (this.cluster.targets.has(item.target_id)) this.cluster.maintenance(item.target_id, isolateTarget);
  }

  #readbackFault(job, item, { fault, generation }) {
    if (fault?.job_id !== job.job_id || fault.target_id !== item.target_id) return;
    return { code: fault.code, generation, actual: fault.actual ?? null,
      expected_uid: fault.expected_uid, actual_uid: fault.actual_uid ?? null };
  }

  #fail(job, item, code, review) {
    if (item.phase === 'draining' && !this.#held) item.failed_maintenance = true;
    item.error = code;
    item.phase = review ? 'review' : 'failed';
    if (review) {
      this.router.isolate(item.target_id, '身份或执行结果异常，需复查模拟目标',
        code === 'UID_MISMATCH' ? item.actual_uid : undefined, job.job_id);
      // A previously successful identity step is historical. Record the
      // independent fault-time readback, including an unavailable UID.
      const fault = this.#readbackFault(job, item, this.router.status());
      if (fault) item.route_fault = fault;
      this.#held = null;
    } else if (this.#held) this.#unlock(item, !!(item.writes || item.was_maintenance));
    this.#stop(job, review ? 'needs_review' : 'failed');
  }

  #run(job, item) {
    const target = this.#checkMapping(item);
    this.#checkAwaiting(item.target_id);
    const second = job.items.indexOf(item) === 1;
    if (item.phase === 'queued' || item.phase === 'draining') {
      if (this.router.status().owner) return false;
      if (item.phase === 'draining' && job.cancel_requested) {
        this.cluster.maintenance(item.target_id, item.was_maintenance);
        item.phase = 'not_run';
        this.#step(item, 'draining', 'CANCELLED_BEFORE_SELECT');
        this.#stop(job, 'cancelled');
        return true;
      }
      const catalog = this.catalog();
      if (job.firmware_revision !== catalog.firmware_revision) {
        throw conflict('FIRMWARE_CHANGED', '执行前固件配置发生变化');
      }
      checkPreflight(item, catalog);
      if (item.phase === 'queued' && eligibility(target, item.artifact, this.cluster.clock()).skip) {
        item.phase = 'skipped';
        this.#step(item, 'preflight', 'ALREADY_CURRENT');
        if (!this.#current(job)) job.status = 'completed';
        return true;
      }
      // A fresh exact skip is safe above. No stale plan may reach a write,
      // even if that evidence expired while fetching the catalog.
      if (item.phase === 'queued' && this.#superseded(item)) {
        throw conflict('PLAN_CHANGED', '预检后目标已有新的更新或复核记录，请重新预检');
      }
      item.was_maintenance ??= target.maintenance;
      const transfer = this.cluster.maintenance(item.target_id, true);
      const elapsed = this.cluster.clock() - item.drain_started_ms;
      if (item.phase === 'draining' && (elapsed < 0 || elapsed >= DRAIN_MS)) {
        const code = elapsed < 0 ? 'CLOCK_CHANGED' : 'HOST_TIMEOUT';
        this.#step(item, 'draining', code, transfer);
        this.#fail(job, item, code, false);
        return true;
      }
      if (!this.cluster.host.ready(item.target_id)) {
        if (item.phase === 'queued') {
          item.phase = 'draining';
          job.status = 'running';
          item.drain_started_ms = this.cluster.clock();
          this.#step(item, 'draining', 'HOST_PENDING', transfer);
          return true;
        }
        return false;
      }
      this.#step(item, 'draining', 'OK', transfer);
      this.#held = this.router.hold(job.job_id, item.target_id);
      item.generation = this.#held.generation;
      item.actual_uid = second && job.scenario === 'wrong_uid' ? 'DEMO-UID-MISMATCH' : target.expected_uid;
      this.#step(item, 'select', 'OK');
      item.phase = 'identity';
      job.status = 'running';
      return true;
    }

    this.router.assertHeld(this.#held);
    if (job.cancel_requested && !item.writes) {
      this.#step(item, item.phase, 'CANCELLED_BEFORE_WRITE');
      this.#unlock(item, item.was_maintenance);
      item.phase = 'not_run';
      this.#stop(job, 'cancelled');
      return true;
    }
    const fault = second && job.scenario === 'self_test_failure' && item.phase === 'self_test'
      ? 'SELF_TEST_FAILED' : second && job.scenario === 'write_timeout' && item.phase === 'writing'
        ? 'WRITE_TIMEOUT' : null;
    const previous = item.phase === 'identity' ? item.preflight : item.steps.at(-1).evidence;
    // The executor must not be able to change the frozen plan or an
    // earlier receipt through a reference to the current job.
    const result = this.firmware.stage(item.phase, structuredClone(item), structuredClone(previous), fault);
    if (result.ok) checkResult(item, item.phase, result);
    this.#step(item, item.phase, result.code, structuredClone(result.evidence));
    if (!result.ok) {
      if (item.phase === 'self_test') this.#diagnose(item, { self_check: '模拟自检失败' });
      if (item.phase === 'writing') this.#unknownWrite(item);
      this.#fail(job, item, result.code, item.phase !== 'self_test');
      return true;
    }
    if (item.phase === 'writing') {
      item.writes++;
      this.cluster.invalidateExecution(item.target_id);
      this.#diagnose(item, { last_written: item.artifact.build_id, running_build: null, self_check: null,
        running_image_sha256: null, running_input_sha256: null });
    }
    if (item.phase === 'startup') this.#diagnose(item, {
      running_build: item.artifact.build_id, running_image_sha256: item.artifact.image_sha256,
      running_input_sha256: item.artifact.input_sha256,
    });
    if (item.phase === 'self_test') {
      const evidence = checkCommand(job, item, this.catalog());
      this.#diagnose(item, { self_check: '模拟命令自检通过' });
      item.admission = pendingProof(this.cluster, job, item, evidence);
      const code = checkHandoff(this.cluster, job, item, evidence);
      this.#unlock(item, true);
      item.admission = { ...item.admission, code, accepted: ['OK','UNMANAGED'].includes(code),
        decided_at_ms: this.cluster.clock() };
      if (!item.admission.accepted) {
        item.error = code;
        item.phase = 'awaiting_host';
        this.#step(item, 'admission', code, item.admission);
        this.#stop(job, 'awaiting_host');
        return true;
      }
      item.failed_maintenance = false;
      item.phase = 'passed';
      if (job.cancel_requested) this.#stop(job, 'cancelled');
      else if (!this.#current(job)) job.status = 'completed';
    } else item.phase = phases[phases.indexOf(item.phase) + 1];
    return true;
  }

  tick() {
    const job = this.#active();
    if (!job || this.router.status().fault) return;
    const current = this.#current(job);
    let item = current;
    try {
      if (current.phase === 'queued') {
        // Also check later targets before selecting the first one. Attribute
        // a stale plan, mapping or clock error to the affected row itself.
        for (const row of job.items) {
          if (row === current || row.phase !== 'queued' || !this.#superseded(row)) continue;
          item = row;
          if (!eligibility(this.#checkMapping(row), row.artifact, this.cluster.clock()).skip) {
            throw conflict('PLAN_CHANGED', '预检后目标已有新的更新或复核记录，请重新预检');
          }
        }
        item = current;
      }
      if (!this.#run(job, item)) return;
    } catch (error) {
      const code = error.code ?? 'EXECUTOR_ERROR';
      this.#step(item, item.phase, code);
      if (item.phase === 'writing') this.#unknownWrite(item);
      this.#fail(job, item, code, !!this.#held || !!this.router.status().fault);
    }
    this.#save(job, item);
    this.#reserve();
  }

  admit(id, data) {
    const job = structuredClone(this.#lookup(id));
    const item = job.items.find(row => row.phase === 'awaiting_host');
    if (job.status !== 'awaiting_host' || !item || data.confirmed !== true || data.plan_digest !== job.plan_digest ||
        data.revision !== job.revision || data.service_id !== this.cluster.serviceId) {
      throw conflict('STALE_ADMISSION', '任务、服务或接纳对象已改变，请重新查看记录');
    }
    this.#checkMapping(item);
    if (this.router.status().fault) throw conflict('QUARANTINED', '须先复核共享通路');
    const proof = checkCommand(job, item, this.catalog());
    const code = checkHandoff(this.cluster, job, item, proof);
    if (code !== 'OK') throw conflict(code, '模拟 Host 暂未允许重新派发，保持维护');
    item.admission = { ...item.admission, code, accepted: true, decided_at_ms: this.cluster.clock() };
    item.failed_maintenance = false;
    item.phase = 'passed';
    item.error = null;
    this.#step(item, 'admission', 'OK', item.admission);
    job.status = job.cancel_requested ? 'cancelled' : job.items.some(row => row.phase === 'not_run') ? 'stopped' : 'completed';
    this.#save(job, item);
    return this.get(id);
  }

  recoverRouter(data) {
    const state = this.router.status();
    if (state.fault?.purpose === 'deployment' ||
        [...this.#jobs.values()].some(job => job.status === 'needs_review')) {
      throw conflict('REVIEW_REQUIRED', '须在原模拟更新任务中复核');
    }
    if (!state.fault || data.confirmed !== true || data.service_id !== this.cluster.serviceId ||
        data.revision !== state.revision || data.generation !== state.generation ||
        data.target_id !== state.fault.target_id) {
      throw conflict('STALE_REVIEW', '通路状态或复核对象已变更，请重新读取');
    }
    this.router.recover();
    this.#reserve();
    return this.router.audit();
  }

  #reviewInputs(job, item) {
    const target = this.#checkMapping(item);
    const catalog = this.catalog();
    if (job.firmware_revision !== catalog.firmware_revision) {
      throw conflict('FIRMWARE_CHANGED', '模拟固件配置已改变，保持隔离');
    }
    checkPreflight(item, catalog);
    const preflight = this.firmware.stage('preflight', mapping(target), null);
    if (!preflight.ok || !preflight.artifact || digest(preflight.artifact) !== digest(item.artifact)) {
      throw conflict('FIRMWARE_CHANGED', '模拟镜像摘要不符，保持隔离');
    }
    checkResult(item, 'preflight', preflight);
    return { target, preflight };
  }

  review(id, data) {
    const job = this.#lookup(id);
    if (job.status !== 'needs_review' || data.confirmed !== true || data.plan_digest !== job.plan_digest) {
      throw conflict('REVIEW_REQUIRED', '请先核对原始计划和模拟记录');
    }
    // Legacy local clients submit just the plan. A browser confirms one
    // observed revision in one process, never a newer incident or a restart.
    const service_id = this.cluster.serviceId;
    if (('service_id' in data || 'revision' in data) &&
        (data.service_id !== service_id || data.revision !== job.revision)) {
      throw conflict('STALE_REVIEW', '任务记录或管理服务已更改，请重新核对后确认');
    }
    const item = job.items.find(row => row.phase === 'review');
    const before = this.router.status().generation;
    let stage = 'preflight';
    try {
      const { target, preflight } = this.#reviewInputs(job, item);
      stage = 'maintenance';
      if (!this.cluster.host.ready(item.target_id)) {
        throw conflict('HOST_PENDING', '模拟 Host 尚未确认排空，保持隔离');
      }
      stage = 'recover';
      this.router.recover(job.job_id);
      stage = 'select';
      this.router.reserve(job.job_id, item.target_id);
      this.#held = this.router.hold(job.job_id, item.target_id);
      stage = 'identity';
      const identity = this.firmware.stage('identity', {
        ...mapping(target), artifact: structuredClone(item.artifact),
        actual_uid: target.expected_uid, generation: this.#held.generation,
      }, preflight.evidence);
      if (!identity.ok) throw conflict('REVIEW_FAILED', '身份复核失败');
      checkResult({ ...item, generation: this.#held.generation, actual_uid: target.expected_uid },
        'identity', identity);
      const { generation } = this.#held;
      stage = 'release';
      this.#unlock(item, !!(item.writes || item.write_unknown || item.was_maintenance));
      this.#step(item, 'review', 'IDENTITY_RECHECKED', {
        service_id, actual_uid: target.expected_uid, generation, image_sha256: item.artifact.image_sha256,
      }, generation);
    } catch (error) {
      if (['select','identity','release'].includes(stage)) {
        this.router.isolate(item.target_id, '复核未完成，保持隔离', undefined, job.job_id);
        this.#held = null;
      }
      // Leave the original error, uncertainty and route evidence intact.
      // Never attribute a previous selection to a check that did not select.
      const route = this.router.status();
      const generation = route.generation === before ? null : route.generation;
      const evidence = { service_id, stage, simulated: true, hardware_verified: false };
      if (generation !== null) evidence.route_fault = this.#readbackFault(job, item, route);
      this.#step(item, 'review', error instanceof Problem ? error.code : 'EXECUTOR_ERROR', evidence, generation);
      this.#save(job, item);
      throw error;
    }
    item.phase = 'failed';
    job.status = 'failed';
    this.#save(job, item);
    this.#reserve();
    return this.get(id);
  }
}
