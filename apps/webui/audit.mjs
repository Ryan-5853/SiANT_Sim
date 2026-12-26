const $ = selector => document.querySelector(selector);
const phases = {
  selecting: '请求选路', held: '已核验', releasing: '停止访问', released: '已断开',
  isolated: '已隔离', recovering: '请求复核', recovered: '复核断开',
};
const owners = { terminal: '交互终端', poll: '只读轮询', deployment: '模拟更新' };
const base = '/routers/mock-01/';
const clock = time => new Date(time).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});
function element(tag, cls, text) {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}
function field(label, value) {
  const box = document.createElement('div');
  box.append(element('span', '', label), element('strong', '', value));
  return box;
}

export class RouteAudit {
  #request = 0;
  #report = null;
  #busy = false;
  #snapshot;
  #online = false;
  #notice = '';
  #dialog = $('#route-audit');
  #confirm = $('#audit-recovery input');

  constructor(api) {
    this.api = api;
    $('#open-audit').onclick = () => { this.#dialog.showModal(); this.#load(); };
    $('#audit-reload').onclick = () => this.#load();
    this.#confirm.onchange = () => this.#buttons();
    $('#audit-recovery').onsubmit = event => {
      event.preventDefault();
      if (!this.#authorized()) return;
      const { service_id, mode, inventory_revision, router } = this.#report;
      this.#load({ service_id, mode, inventory_revision, confirmed: true,
        revision: router.revision, generation: router.generation, target_id: router.fault.target_id });
    };
    this.#dialog.onclose = () => { this.#request++; this.#report = null; this.#busy = false; };
  }

  close() { this.#dialog.close(); }

  update(snapshot, online) {
    this.#snapshot = snapshot;
    this.#online = online;
    $('#open-audit').disabled = !online;
    if (this.#dialog.open) this.#buttons();
  }

  #current() {
    const next = this.#snapshot?.routers[0];
    return this.#report && this.#snapshot?.service_id === this.#report.service_id &&
      this.#report.inventory_revision === this.#snapshot.inventory_revision &&
      this.#report.router.revision === next?.revision && this.#report.router.generation === next.generation;
  }

  #authorized() {
    const fault = this.#report?.router.fault;
    return !!(this.#online && !this.#busy && this.#current() && this.#confirm.checked &&
      fault && fault.purpose !== 'deployment');
  }

  #buttons() {
    const current = this.#current();
    if (!this.#online || !current || this.#busy) this.#confirm.checked = false;
    this.#confirm.disabled = !this.#online || !current || this.#busy;
    $('#audit-recovery button').disabled = !this.#authorized();
    $('#audit-reload').disabled = !this.#online || this.#busy;
    $('#audit-status').textContent = !this.#online ? '连接已中断，记录可能已过期。' :
      this.#busy ? '正在核对模拟通路…' :
        this.#report && !current ? '通路状态已变化，请重读记录。' : this.#notice;
  }

  async #load(data) {
    const request = ++this.#request;
    this.#busy = true;
    this.#report = null;
    $('#audit-content').hidden = true;
    this.#buttons();
    try {
      const result = await this.api(base + (data ? 'recover' : 'audit'), data);
      if (!this.#dialog.open || request !== this.#request) return;
      this.#report = result;
      this.#notice = data ? '模拟通路已确认断开，旧会话已失效。' :
        'MockRouter · 单组互斥 · 仅模拟，未接入实体路由板';
      this.#render(result);
      $('#audit-content').hidden = false;
      $('#audit-events').scrollTop = 0;
    } catch (error) {
      if (request === this.#request) this.#notice = (error.message || '请求未成功') + '。请重读记录。';
    } finally {
      if (request === this.#request) { this.#busy = false; this.#buttons(); }
    }
  }

  #render({ entries, router, service_id }) {
    const fault = router.fault;
    const target = id => this.#snapshot.targets.find(item => item.target_id === id)?.name ?? id ?? '无';
    const owner = owners[router.owner] ?? (fault ? '已隔离' : router.waiting_job ? '更新预约' : '空闲');
    $('#audit-details').replaceChildren(field('共享组', router.resource_group), field('状态', owner),
      field('选择代次', router.generation),
      field('回读 / 断开能力', router.available && router.can_readback && router.can_disconnect ? '模拟支持' : '未就绪'),
      field('请求目标', target(router.requested_target)),
      field('核验目标', router.confirmed_target ? target(router.confirmed_target) : fault ? '未知' : '无'));
    $('#audit-fault').hidden = !fault;
    if (fault) {
      const job = fault.purpose === 'deployment';
      $('#audit-reason').textContent = fault.message + (job ? '。请在原更新任务中复核。' : '。不会重放先前操作。');
      $('#audit-identity').textContent = `预期 ${fault.expected_uid ?? '未知'} · 观测 ${fault.actual_uid ?? '未知'} · ${fault.code}`;
      $('#audit-recovery').hidden = job;
    }
    $('#audit-count').textContent = entries.length ? `最近 ${entries.length} 条记录` : '尚无调试访问记录';
    $('#audit-events').replaceChildren(...entries.map(row => {
      const line = element('div', 'audit-event', '');
      const purpose = owners[row.purpose] ?? '通路';
      const marker = row.service_id === service_id ? '' : ' · 早前服务';
      const stamp = element('time', '', clock(row.at_ms));
      stamp.dateTime = new Date(row.at_ms).toISOString();
      line.append(stamp, element('b', '', `${target(row.target_id)} · ${purpose}`),
        element('span', '', `代次 ${row.generation}${marker}`),
        element('strong', row.phase, phases[row.phase]));
      return line;
    }));
  }
}
