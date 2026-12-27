import { phaseLabel } from './jobs.mjs';

const $ = selector => document.querySelector(selector);
const tabs = () => document.querySelectorAll('#activity-tabs button');
const states = { READY: '就绪', RUNNING: '运行中', FAULT: '故障', IDLE: '空闲', HALTED: '已停机' };
const names = { host: 'Host', report: 'REPORT', diagnostic: '诊断', router: '调试通路', job: '更新任务' };
const reasons = { released: '主动释放', expired: '租约到期', shutdown: '服务关闭', isolated: '通路隔离' };
const steps = { held: '已独占', released: '已断开', isolated: '已隔离', recovered: '已复核' };
const purposes = { terminal: '终端', poll: '轮询', deployment: '更新' };
const stamp = n => new Date(n).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function row(time, label, note, fault = false) {
  const line = node('div', null, 'activity-row' + (fault ? ' fault' : ''));
  const body = node('div');
  const caption = node('small');
  if (Array.isArray(note)) {
    note.forEach((part, index) => {
      if (index) caption.append(' · ');
      caption.append(node('span', part));
    });
  } else caption.textContent = note;
  body.append(node('strong', label), caption);
  line.append(node('time', stamp(time)), body);
  return line;
}

function observations(data) {
  const panel = $('#activity-content');
  panel.append(node('p', '最多 24 条字段变更或观测。按服务收到数据的时间排列，刷新此页不会轮询设备。', 'activity-caption'));
  for (const item of data.observations) {
    const summary = [];
    if (item.state) summary.push(states[item.state] ?? item.state);
    if (item.task) summary.push(item.task);
    if (item.communication) summary.push(item.communication === 'online' ? '可达' : '不可达');
    if (item.fault) summary.push(item.fault);
    if (item.epoch != null) summary.push('运行代 ' + item.epoch);
    if (item.next_seq != null) summary.push('下一序号 ' + item.next_seq);
    if ('running_build' in item) summary.push('运行版本 ' + (item.running_build ?? '未知'));
    if ('last_written' in item) summary.push('最近写入 ' + (item.last_written ?? '未知'));
    if ('self_check' in item) summary.push(item.self_check ?? '自检未知');
    const line = row(item.received_at_ms, names[item.source] + ' · ' + (summary.join(' · ') || '进度更新'),
      `修订 ${item.revision} · 当次有效期 ${item.ttl_ms / 1000} 秒`, item.state === 'FAULT');
    if (item.progress != null) {
      const value = node('div', null, 'activity-progress');
      const bar = node('progress');
      bar.max = 100;
      bar.value = item.progress;
      bar.setAttribute('aria-label', '当次任务进度');
      value.append(bar, node('span', item.progress + '%'));
      line.append(value);
    }
    panel.append(line);
  }
}

function signals(data) {
  const panel = $('#activity-content');
  panel.append(node('p', '当前服务最近 32 个任务步骤、告警与会话结束事件。不含终端正文。', 'activity-caption'));
  if (!data.events.length) panel.append(node('p', '本次服务尚无相关事件。', 'activity-empty'));
  for (const event of data.events) {
    const { payload: p, event_type: type } = event;
    const title = type === 'alert.raised' ? names[p.source] + '告警 · ' + p.code :
      type === 'job.step' ? '步骤 ' + p.step + ' · ' + (p.phase === 'review' ? '复核' : phaseLabel(p.phase)) + ' · ' + p.code :
        '终端结束 · ' + reasons[p.reason];
    const info = ['游标 ' + event.cursor];
    if (type === 'alert.raised' && p.archived === false) info.push('归档失败');
    if (p.generation != null) info.push('通路代次 ' + p.generation);
    if (p.job_id) info.push('任务 ' + p.job_id.slice(0,8));
    panel.append(row(event.observed_at_ms, title, info.join(' · '), type === 'alert.raised'));
  }
  const routes = node('details', null, 'activity-routes');
  routes.append(node('summary', '持久化通路记录 · ' + data.routes.length + ' 条'));
  for (const entry of data.routes) {
    const label = (purposes[entry.purpose] ?? '通路') + ' · ' + steps[entry.phase];
    const info = ['代次 ' + entry.generation, entry.code, entry.purpose === 'terminal' && reasons[entry.reason]];
    routes.append(row(entry.at_ms, label, info.filter(Boolean).join(' · '), entry.phase === 'isolated'));
  }
  panel.append(routes);
}

export class TargetHistory {
  version = 0;
  loading = false;
  constructor(api, selected, openJob) {
    this.api = api;
    this.openJob = openJob;
    this.view = $('#device-history');
    $('#open-activity').onclick = () => {
      this.target = selected();
      this.page = 'deployments';
      this.data = this.archive = null;
      this.error = '';
      $('#device-history-heading').textContent = this.target.name + ' · 目标历史';
      $('#activity-content').replaceChildren();
      this.view.showModal();
      this.load();
    };
    this.view.onclose = () => { this.version++; this.loading = false; };
    $('#activity-reload').onclick = () => this.load();
    for (const tab of tabs()) tab.onclick = () => {
      this.page = tab.dataset.tab;
      this.error = '';
      this.draw();
      if (this.page === 'alerts' && !this.archive && this.online) this.load();
    };
  }

  update(snapshot, online) {
    this.service = snapshot.service_id;
    this.inventory = snapshot.inventory_revision;
    this.online = online;
    $('#open-activity').disabled = !online;
    if (this.view.open) this.controls();
  }

  controls() {
    const active = this.page === 'alerts' ? this.archive : this.data;
    const changed = active && active.service_id !== this.service;
    const blocked = !this.online || this.loading || changed;
    $('#activity-reload').disabled = !this.online || this.loading;
    for (const tab of tabs()) tab.disabled = !this.data || this.loading;
    for (const button of this.view.querySelectorAll('#activity-content button')) button.disabled = blocked;
    const summary = $('#activity-summary');
    const t = this.target;
    const time = !active ? '' : ' · 读取于 ' + stamp(active.server_time_ms);
    summary.textContent = !this.online ? '服务断开，仅保留上次记录。' :
      this.loading ? '正在读取模拟记录…' : changed ? '管理服务已切换，请重新读取历史。' :
        this.error || `模拟记录 · ${t.board_id} / ${t.mcu_slot}${time}`;
  }

  async load(before) {
    const id = ++this.version;
    this.loading = true;
    this.controls();
    try {
      const target = this.target.target_id;
      const archive = this.page === 'alerts';
      const view = archive ? 'alerts' : 'history';
      const data = await this.api(`/targets/${target}/${view}` + (before ? '/' + before : ''));
      if (id !== this.version) return;
      if (data.target_id !== target || data.service_id !== this.service ||
          data.mode !== 'mock' || data.inventory_revision !== this.inventory) throw new Error();
      if (archive) this.archive = { ...data, older: !!before };
      else {
        if (!this.data && !data.deployments.length) this.page = 'observations';
        this.data = data;
      }
      this.error = '';
      this.draw();
    } catch {
      if (id === this.version) this.error = '读取失败，请重新读取。';
    } finally {
      if (id === this.version) { this.loading = false; this.controls(); }
    }
  }

  draw() {
    const data = this.data;
    const panel = $('#activity-content');
    panel.replaceChildren();
    panel.scrollTop = 0;
    for (const tab of tabs()) tab.setAttribute('aria-pressed', String(tab.dataset.tab === this.page));
    if (this.page === 'observations') observations(data);
    else if (this.page === 'events') signals(data);
    else if (this.page === 'alerts') this.alerts(panel);
    else this.deployments(data, panel);
    this.controls();
  }

  alerts(panel) {
    const data = this.archive;
    const nav = node('div', null, 'activity-pages');
    nav.append(node('span', '持久化告警 · 按接收顺序倒排'));
    panel.append(nav);
    if (!data) return;
    if (data.older) {
      const latest = node('button', '最新告警', 'text');
      latest.onclick = () => this.load();
      nav.append(latest);
    }
    if (data.next) {
      const older = node('button', '更早告警', 'text');
      older.onclick = () => this.load(data.next);
      nav.append(older);
    }
    if (data.unsaved) panel.append(node('p', '本次服务另有 ' + data.unsaved + ' 条告警未能归档。', 'activity-loss'));
    if (!data.records.length) panel.append(node('p', '此目标尚无已归档的告警。', 'activity-empty'));
    for (const event of data.records) {
      const label = names[event.source] + ' 告警 · ' + event.code;
      const info = [event.service_id === this.service ? '本次服务' : '历史服务', event.service_id.slice(0,8),
        '游标 ' + event.cursor];
      if (event.consecutive_failures) info.push('连续失败 ' + event.consecutive_failures + ' 次');
      if (event.cause) info.push(event.cause === 'NO_RESPONSE' ? '未应答' : '应答校验失败');
      if (event.generation != null) info.push('通路代次 ' + event.generation);
      if (event.phase) info.push(phaseLabel(event.phase));
      if (event.job_id) info.push('任务 ' + event.job_id.slice(0,8));
      const line = row(event.observed_at_ms, label, info, true);
      if (event.job_id) {
        const view = node('button', '查看任务', 'button');
        view.onclick = () => { this.view.close(); this.openJob(event.job_id); };
        line.append(view);
      }
      panel.append(line);
    }
  }

  deployments(data, panel) {
    if (!data.total) return panel.append(node('p', '此目标尚无模拟部署。', 'activity-empty'));
    const nav = node('div', null, 'activity-pages');
    nav.append(node('span', `第 ${data.offset + 1}–${data.offset + data.deployments.length} 条 · 共 ${data.total} 条`));
    if (data.offset) {
      const latest = node('button', '最新记录', 'text');
      latest.onclick = () => this.load();
      nav.append(latest);
    }
    if (data.next) {
      const older = node('button', '更早记录', 'text');
      older.onclick = () => this.load(data.next);
      nav.append(older);
    }
    panel.append(nav);
    for (const item of data.deployments) {
      const detail = [item.board_id + ' / ' + item.mcu_slot, item.steps + ' 步',
        item.write_unknown ? '写入结果未知' : item.writes + ' 次模拟写入', item.error];
      const line = row(item.created_ms, item.build_id + ' · ' + phaseLabel(item.phase) + ' · ' + item.job_id.slice(0,8),
        detail.filter(Boolean).join(' · '), !!item.error);
      const view = node('button', '查看任务', 'button');
      view.onclick = () => { this.view.close(); this.openJob(item.job_id); };
      line.append(view);
      panel.append(line);
    }
  }
}
