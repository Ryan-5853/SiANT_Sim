const $ = selector => document.querySelector(selector);
const set = (selector, value) => {
  const node = $(selector);
  if (node.textContent !== value) node.textContent = value;
};
const checked = selector => [...document.querySelectorAll(selector + ' input:checked')].map(input => input.value);
const status = {
  queued: '已排队', running: '执行中', cancelled: '已停止', needs_review: '需复查',
  awaiting_host: '待 Host 接纳', admission: 'Host 接纳', stopped: '已停止后续任务',
  completed: '已完成', failed: '失败', passed: '已通过', review: '已隔离', not_run: '未执行',
  skipped: '已跳过', identity: '核验身份', writing: '模拟写入', verify: '内容校验', reset: '模拟复位',
  startup: '启动检查', self_test: '命令自检', select: '已选路', preflight: '预检', draining: 'Host 排空',
};
export const phaseLabel = phase => status[phase] ?? phase;
const errors = {
  UID_MISMATCH: '模拟 UID 不符', SELF_TEST_FAILED: '模拟自检失败', RESTART_UNKNOWN: '重启前结果未知',
  WRITE_TIMEOUT: '模拟写入超时', HOST_TIMEOUT: '模拟 Host 排空超时，目标暂停派发',
  CLOCK_CHANGED: '服务时间异常，须重新核对观测',
  PLAN_CHANGED: '预检后已有新的更新或复核记录，原计划已停，请重新预检',
  MAPPING_CHANGED: '映射已变化', FIRMWARE_CHANGED: '固件配置已变化', MOCK_UNAVAILABLE: '离线执行器不可用',
  HOST_DENIED: 'Host 尚未同意恢复派发', HOST_ADMISSION: '目标已有待接纳任务',
  COMMAND_EVIDENCE: '命令自检、镜像或当前能力证据不一致', QUARANTINED: '模拟通路核验失败',
};
const reviewStage = { preflight: '核对计划', maintenance: '检查维护', recover: '重置通路',
  select: '选路', identity: '核验身份', release: '释放通路' };
const active = job => ['queued', 'running'].includes(job.status);
const phaseName = job => active(job) && job.cancel_requested ? '等待安全停止' : status[job.status];
const name = item => `MCU ${String(item.node_id).padStart(2, '0')} · ${item.board_id} / ${item.mcu_slot}`;
const summary = c => `${c.total}\u00a0颗 · 通过\u00a0${c.passed} · 失败\u00a0${c.failed} · 隔离\u00a0${c.review} · 跳过\u00a0${c.skipped} · 未执行\u00a0${c.not_run}` +
  (c.awaiting_host ? ` · 待接纳\u00a0${c.awaiting_host}` : '');
const short = id => id.slice(0, 8);

function el(tag, content, cls) {
  const node = document.createElement(tag);
  if (content != null) node.textContent = content;
  if (cls) node.className = cls;
  return node;
}

function chip(target, enabled = true) {
  const label = el('label', null, 'job-chip');
  const input = el('input');
  input.type = 'checkbox';
  input.checked = enabled;
  input.value = target.target_id;
  label.append(input, name(target));
  return label;
}

// The router may still be holding a deployment older than the 25 newest
// jobs on the dashboard. Its persistent ID remains a valid detail address.
export function focusedJob(snapshot) {
  const route = snapshot.routers[0];
  const id = route?.fault?.job_id ?? route?.waiting_job?.job_id;
  if (id) return snapshot.jobs.find(job => job.job_id === id) ??
    { job_id: id, status: route.fault?.job_id === id ? 'needs_review' : 'reserved' };
  return snapshot.jobs.find(job => job.status === 'needs_review') ??
    snapshot.jobs.find(job => job.status === 'awaiting_host') ??
    snapshot.jobs.find(job => job.status === 'running') ?? snapshot.jobs.findLast(active) ?? snapshot.jobs[0];
}

export class Jobs {
  version = 0;
  busy = false;
  page = 'preview';

  constructor(api, selection) {
    this.api = api;
    this.selection = selection;
    $('#open-jobs').onclick = () => this.open(false);
    $('#last-job').onclick = () => this.open(true);
    $('#close-jobs').onclick = () => $('#jobs').close();
    $('#jobs').onclose = () => { if (!$('#jobs').open) this.retire(); };
    $('#new-job').onclick = () => this.newPlan(this.selection());
    $('#history').onclick = () => this.history(this.page === 'history' ? this.current : this.latest);
    $('#job-selector').onchange = () => this.history($('#job-selector').value);
    $('#scenario').onchange = $('#pick-targets').onchange = () => this.invalidate();
    $('#preview').onclick = () => this.run(() => this.preview());
    $('#submit-plan').onclick = () => this.run(() => this.submit());
    $('#cancel-job').onclick = () => this.run(() => this.action('cancel'));
    $('#review-job').onclick = () => this.run(() => this.action('review', {
      service_id: this.snapshot.service_id, revision: this.job.revision,
      plan_digest: this.job.plan_digest, confirmed: $('#confirm-review').checked,
    }));
    $('#confirm-review').onchange = () => this.controls();
    $('#admit-host').onclick = () => this.run(() => this.action('admit', {
      service_id: this.snapshot.service_id, revision: this.job.revision, plan_digest: this.job.plan_digest,
      confirmed: $('#confirm-host').checked,
    }));
    $('#confirm-host').onchange = () => this.controls();
    $('#download-job').onclick = () => this.download();
    $('#retry-job').onclick = () => {
      if (!this.matchesSelection()) return;
      const ids = checked('#job-items');
      if (!ids.length) return this.warning('请先选择失败或未执行的目标');
      this.newPlan(ids, this.job.job_id);
    };
  }

  get precondition() { return { mode: 'mock', inventory_revision: this.snapshot.inventory_revision }; }

  // Escape may close a modal even when its close button is disabled.
  // Retire the view, never a submission the server may already have saved.
  retire() {
    this.version++;
    this.loading = this.plan = this.catalog = null;
    this.busy = false;
  }

  active(version) {
    return this.version === version && this.online && $('#jobs').open;
  }

  update(snapshot, online, serverTime) {
    const changed = this.snapshot && (snapshot.service_id !== this.snapshot.service_id ||
      snapshot.inventory_revision !== this.snapshot.inventory_revision);
    const rejoined = online && (!this.online || changed);
    if (changed || (!online && this.online)) this.retire();
    this.serverTime = serverTime;
    this.snapshot = snapshot;
    this.online = online;
    const latest = focusedJob(snapshot);
    this.latest = latest?.job_id;
    $('#last-job').hidden = !latest;
    if (latest) {
      const label = latest.status === 'reserved' ? '已预约通路' : phaseName(latest);
      const counts = latest.counts ? summary(latest.counts) + '　' : '';
      set('#last-job', `模拟任务 ${short(latest.job_id)} · ${label}　${counts}查看记录 ›`);
    }
    $('#open-jobs').disabled = $('#last-job').disabled = !online;
    if (!$('#jobs').open) return;
    if (!online) {
      $('#confirm-host').checked = $('#confirm-review').checked = false;
      $('#plan').hidden = true;
    }
    if (rejoined && this.page === 'preview') {
      return this.newPlan(checked('#pick-targets'), this.retryOf, $('#scenario').value);
    }
    this.controls();
    if (this.page === 'history' && online && !this.busy) {
      if (rejoined) return this.history(this.current);
      const record = snapshot.jobs.find(j => j.job_id === this.current);
      if (this.job && !this.loading && record && BigInt(record.revision) > BigInt(this.job.revision)) {
        // A new incident invalidates the previous confirmation immediately,
        // even while the GET for its detailed evidence is still in flight.
        this.history(record.job_id, this.job.status !== 'needs_review');
      }
    }
  }

  open(history, id) {
    this.retire();
    $('#jobs').showModal();
    if (history) this.history(id);
    else this.newPlan(this.selection());
  }

  switchPage(page) {
    this.page = page;
    this.warning('');
    $('#new-plan').hidden = page !== 'preview';
    $('#job-history').hidden = page !== 'history';
    $('#new-job').setAttribute('aria-pressed', page === 'preview');
    $('#history').setAttribute('aria-pressed', page === 'history');
    this.version++;
    this.controls();
  }

  warning(message) {
    $('#job-warning').hidden = !message;
    set('#job-warning', message);
  }

  matchesSelection() {
    if (!this.job || this.page !== 'history' || this.job.job_id !== this.current ||
        $('#job-selector').value !== this.current) return false;
    const latest = this.snapshot.jobs.find(j => j.job_id === this.current);
    return !latest || BigInt(latest.revision) <= BigInt(this.job.revision);
  }

  controls() {
    const disabled = !this.online || !!this.busy;
    $('#preview').disabled = disabled || !this.catalog || !checked('#pick-targets').length;
    $('#submit-plan').disabled = disabled || !this.plan;
    $('#new-job').disabled = disabled;
    $('#history').disabled = disabled || !this.snapshot.jobs.length;
    $('#close-jobs').disabled = !!this.busy;
    $('#scenario').disabled = disabled;
    $('#job-selector').disabled = disabled;
    for (const input of document.querySelectorAll('#pick-targets input')) input.disabled = disabled;
    const locked = disabled || !this.matchesSelection();
    $('#download-job').disabled = locked;
    for (const button of document.querySelectorAll('#job-items button')) button.disabled = locked;
    $('#cancel-job').disabled = locked || !!this.job?.cancel_requested;
    $('#confirm-review').disabled = locked;
    $('#review-job').disabled = locked || !$('#confirm-review').checked;
    $('#confirm-host').disabled = $('#admit-host').disabled = true;
    if (this.job?.status === 'awaiting_host') {
      const proof = this.job.items.find(item => item.phase === 'awaiting_host')?.admission;
      const target = this.snapshot.targets.find(t => t.target_id === proof?.target_id);
      const expired = !proof || proof.service_id !== this.snapshot.service_id ||
        proof.inventory_revision !== this.snapshot.inventory_revision || !target?.maintenance ||
        proof.host_generation !== target.host?.generation || !Number.isFinite(this.serverTime) ||
        this.serverTime < proof.observed_at_ms || this.serverTime >= proof.expires_ms;
      set('#admission-ttl', expired ? '接纳依据失效，须取得新诊断。目标保持维护。' :
        '本次依据还可用 ' + Math.ceil((proof.expires_ms - this.serverTime) / 1000) + ' 秒。');
      $('#confirm-host').disabled = locked || expired;
      $('#admit-host').disabled = locked || expired || !$('#confirm-host').checked;
    }
    $('#retry-job').disabled = locked;
  }

  async run(operation) {
    if (this.busy || !this.online || !$('#jobs').open) return;
    this.warning('');
    const request = this.busy = Symbol();
    this.loading = null; // A delayed read cannot supersede this action's response.
    this.controls();
    try { await operation(); }
    catch (error) {
      if (this.busy === request) this.warning(error.message);
    } finally {
      if (this.busy === request) { this.busy = false; this.controls(); }
    }
  }

  invalidate() {
    this.plan = null;
    $('#plan').hidden = true;
    this.warning('');
    this.controls();
  }

  async newPlan(ids, retryOf = null, scenario = 'normal') {
    this.retryOf = retryOf;
    this.catalog = null;
    this.switchPage('preview');
    const version = this.version;
    this.invalidate();
    const targets = this.snapshot.targets.filter(t => !retryOf || ids.includes(t.target_id));
    $('#pick-targets').replaceChildren(...targets.map(t => chip(t, ids.includes(t.target_id))));
    $('#scenario').value = scenario;
    set('#catalog', '正在核对离线板型…');
    try {
      const catalog = await this.api('/artifacts');
      if (!this.active(version)) return;
      this.catalog = catalog;
      const { capabilities: cap, resources } = catalog;
      $('#catalog').replaceChildren(
        el('strong', `${retryOf ? '重试 ' + short(retryOf) + ' · ' : ''}${catalog.build_id} · 命令节点 · ISA ${cap.isa}`),
        el('p', `FW1 样例 ${cap.target_id} · ${catalog.part} · ${resources.uart.instance} · ${resources.uart.actual_baud / 1e6} Mbaud · 分区 ${resources.memory.partition}`),
        el('small', '配置检查通过，未编译或验证实板。仅提供模拟命令制品，数据与推理功能不可用。'),
      );
    } catch (error) {
      if (this.active(version)) { this.warning(error.message); set('#catalog', '配置检查失败'); }
    } finally { this.controls(); }
  }

  matchesPlan(plan) {
    const ids = checked('#pick-targets');
    return this.page === 'preview' && this.catalog && plan?.mode === 'mock' && plan.profile === 'command' &&
      plan.inventory_revision === this.snapshot.inventory_revision &&
      plan.firmware_revision === this.catalog.firmware_revision &&
      plan.scenario === $('#scenario').value && plan.retry_of === this.retryOf &&
      ids.length > 0 && plan.items?.length === ids.length && plan.items.every((item, i) =>
        item.target_id === ids[i] && item.artifact?.target_id === ids[i] &&
        item.artifact.simulated === true && item.artifact.deployable === false);
  }

  async preview() {
    const { version } = this;
    this.invalidate();
    const plan = await this.api('/deployments/preview', {
      ...this.precondition, profile: 'command', target_ids: checked('#pick-targets'),
      scenario: $('#scenario').value, retry_of: this.retryOf,
    });
    if (!this.active(version)) return;
    if (!this.matchesPlan(plan)) throw new Error('预检与选择的模拟目标、场景或原任务不符，请重新预检');
    this.plan = plan;
    this.key = crypto.randomUUID();
    const title = `已冻结 ${plan.items.length} 颗 · 逐颗独占 · 失败暂停`;
    const list = $('#plan-items');
    list.replaceChildren(el('strong', title));
    if (plan.owner) list.append(el('p', '共享通路正在使用，提交后将排队。'));
    for (const item of plan.items) {
      const a = item.artifact;
      const row = el('div', null, 'job-row');
      row.append(el('strong', name(item)),
        el('span', `${item.current ?? '未知'} → ${a.build_id}`, 'mono'),
        el('b', item.skip ? '同版已通过，跳过' : '待选路核验', 'job-phase'),
        el('small', `UID ${item.expected_uid} · 应用区 0x${a.flash.origin.toString(16).padStart(8, '0')} / ${a.flash.bytes / 1024} KiB · 影响扇区 ${a.affected_sectors.join('、')}`),
        el('small', `SHA-256 ${a.image_sha256}`, 'mono'));
      if (item.current === a.build_id && !item.skip) {
        row.append(el('small', '版本号相同，但摘要或自检未通过，仍将执行模拟更新。', 'job-error'));
      }
      list.append(row);
    }
    set('#digest', `计划摘要 ${plan.plan_digest}`);
    $('#plan').hidden = false;
    $('#submit-plan').scrollIntoView({ block: 'nearest' });
  }

  async submit() {
    const { version, plan } = this;
    if (!this.matchesPlan(plan)) {
      this.invalidate();
      throw new Error('模拟目标、场景或原任务已变更，请重新预检');
    }
    const path = this.retryOf ? `/jobs/${this.retryOf}/retry` : '/deployments';
    const job = await this.api(path, {
      ...this.precondition, preview_id: plan.preview_id,
      plan_digest: plan.plan_digest, idempotency_key: this.key,
    });
    if (!this.active(version)) return;
    if (!this.matchesPlan(job) || job.preview_id !== plan.preview_id || job.plan_digest !== plan.plan_digest) {
      this.invalidate();
      throw new Error('提交回执与当前预检不符，请先核对任务记录');
    }
    this.plan = null;
    this.current = job.job_id;
    this.switchPage('history');
    this.showJob(job);
  }

  async history(id = this.latest, silent = false) {
    if (!id) return;
    if (!silent) {
      // The selector changes before its GET completes. Retire the previous
      // record immediately, including per-target download callbacks.
      this.job = null;
      this.current = id;
      this.switchPage('history');
      this.options(id);
      $('#job-items').replaceChildren();
      $('#confirm-host').checked = $('#confirm-review').checked = false;
      $('#admission-note').hidden = $('#review-note').hidden = true;
      for (const button of document.querySelectorAll('#job-history .job-controls button')) button.hidden = true;
      set('#job-summary', '正在读取任务 ' + short(id) + '…');
    }
    const version = this.version;
    const request = this.loading = Symbol();
    const current = () => this.active(version) && request === this.loading && this.current === id;
    try {
      const job = await this.api('/jobs/' + id);
      if (!current()) return;
      this.showJob(job);
    } catch (error) {
      if (!current()) return;
      if (!silent) set('#job-summary', '任务未载入，请点击“任务记录”重试。');
      this.warning(error.message);
    } finally {
      if (request === this.loading) this.loading = null;
    }
  }

  async action(action, data) {
    if (!this.online || !this.matchesSelection()) return;
    const { version, current } = this;
    if (action === 'review') $('#confirm-review').checked = false;
    try {
      const job = await this.api(`/jobs/${current}/${action}`, { ...this.precondition, ...data });
      if (this.active(version)) this.showJob(job);
    } catch (error) {
      if (!this.active(version)) return;
      // A failed read-only review can itself have committed a newer audit
      // step. Reload the report even if its event was missed while busy.
      if (action === 'review' && this.online) await this.history(current);
      throw error;
    }
  }

  options(id, job) {
    const selector = $('#job-selector');
    selector.replaceChildren(...this.snapshot.jobs.map(j => new Option(
      `${new Date(j.created_ms).toLocaleTimeString('zh-CN')} · ${short(j.job_id)} · ${phaseName(j)}`, j.job_id)));
    // A historical record may have rotated out of the 25-entry dashboard.
    if (!this.snapshot.jobs.some(j => j.job_id === id)) {
      selector.prepend(new Option(short(id) + (job ? ' · ' + phaseName(job) : ''), id));
    }
    selector.value = id;
  }

  showJob(job) {
    if (job.job_id !== this.current || job.mode !== 'mock' || job.inventory_revision !== this.snapshot.inventory_revision) {
      throw new Error('任务记录与当前选择或清单不符');
    }
    this.job = job;
    this.options(job.job_id, job);
    $('#download-job').hidden = false;
    const info = $('#job-summary');
    const totals = el('p', null, 'job-totals');
    for (const group of summary(job.counts).split(' · ')) totals.append(el('span', group));
    info.replaceChildren(el('strong', phaseName(job)), totals);
    if (job.status === 'queued') info.append(el('small', '等待共享调试通路。关闭页面后仍由服务管理。'));
    if (job.status === 'needs_review') info.append(el('small', '共享组已隔离。复核只读身份与镜像，后续目标不会自动重试。'));
    if (job.status === 'awaiting_host') info.append(el('small',
      '模拟命令自检通过。调试通路已释放，目标保留维护。未执行的目标不会自动重试。'));
    if (active(job) && job.cancel_requested) info.append(el('small', '停止后续目标，当前目标到达安全点后释放。'));
    if (job.retry_of) info.append(el('small', `原任务 ${short(job.retry_of)}`));
    const list = $('#job-items');
    list.replaceChildren();
    const retry = ['failed', 'cancelled', 'stopped'].includes(job.status);
    for (const item of job.items) {
      const row = el('div', null, 'job-row');
      const choice = retry && ['not_run', 'failed'].includes(item.phase);
      const badge = el('b', status[item.phase], 'job-phase');
      badge.dataset.phase = item.phase;
      const download = el('button', '单板报告', 'text');
      download.onclick = () => this.download(item);
      row.append(choice ? chip(item) : el('strong', name(item)), badge, download);
      const steps = item.steps.filter(step => step.code === 'OK').map(step => status[step.phase]);
      const writes = item.write_unknown ? '模拟写入结果未知' : `模拟写入 ${item.writes} 次`;
      row.append(el('small', `${steps.join(' › ') || '未执行'} · ${writes}`));
      if (item.admission?.accepted) row.append(el('small', item.admission.code === 'UNMANAGED' ?
        '此目标未由 Host 管理，已退出维护。' : '本次模拟 Host 已接纳 · 当次维护代次 ' + item.admission.host_generation));
      if (item.error) row.append(el('small', `${errors[item.error] ?? '异常'} · ${item.error}`, 'job-error'));
      const fault = item.route_fault;
      if (fault && (fault.code !== 'REVIEW_REQUIRED' || fault.actual_uid !== fault.expected_uid)) {
        row.append(el('small', `故障时回读 · 预期 ${fault.expected_uid ?? '未知'} · 观测 ${fault.actual_uid ?? '未知'} · ${fault.code}`, 'job-error'));
      }
      const attempts = item.steps.filter(s => s.phase === 'review' && s.code !== 'IDENTITY_RECHECKED');
      if (attempts.length) {
        const { code, generation, evidence } = attempts.at(-1);
        const observed = evidence.route_fault;
        const message = [`复核失败 ${attempts.length} 次`, '最近一次' + reviewStage[evidence.stage],
          generation === null ? '未重新选路' : '路由代次 ' + generation,
          observed && observed.code !== 'REVIEW_REQUIRED' ? observed.code : code];
        if (observed) message.push('预期 ' + (observed.expected_uid ?? '未知'), '观测 ' + (observed.actual_uid ?? '未知'));
        const note = el('small', null, 'job-error job-review-error');
        note.append(...message.map(text => el('span', text)));
        row.append(note);
      }
      const review = item.steps.at(-1);
      if (review?.code === 'IDENTITY_RECHECKED') {
        row.append(el('small', `仅复核身份 · 路由代次 ${review.evidence.generation} · 未重新写入` +
          (item.failed_maintenance ? '，复核后仍处于维护' : '')));
      }
      list.append(row);
    }
    $('#confirm-review').checked = false;
    $('#confirm-host').checked = false;
    $('#admission-note').hidden = $('#admit-host').hidden = job.status !== 'awaiting_host';
    $('#review-note').hidden = $('#review-job').hidden = job.status !== 'needs_review';
    $('#retry-job').hidden = !retry;
    $('#cancel-job').hidden = !active(job);
    this.controls();
  }

  download(item) {
    if (!this.online || this.busy || !this.matchesSelection() || (item && !this.job.items.includes(item))) return;
    const report = item ? { ...this.job, items: [item], report_target: item.target_id } : this.job;
    const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `mock-${short(this.job.job_id)}-${item?.target_id ?? 'all'}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
}
