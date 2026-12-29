import { fresh, uartBlock } from './state.mjs';

const $ = selector => document.querySelector(selector);
const set = (selector, value) => {
  const node = $(selector);
  if (node.textContent !== value) node.textContent = value;
};
const bytesOf = hex => Uint8Array.from(hex.match(/../g) ?? [], pair => Number.parseInt(pair, 16));
const toHex = bytes => Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
const label = t => `${t.name} · ${t.board_id} / ${t.mcu_slot}`;
const errorText = error => error.code ? error.message : '结果未知，请先确认通路。消息不会自动重发。';

// Derive gaps from the surviving sequence numbers. A replay may evict
// old local frames and fill the whole 64-frame ring at once, so the last
// locally evicted value alone cannot describe everything missing.
export function missingFrames(frames, through) {
  const ranges = [];
  let expected = 1;
  for (const { frame_seq } of frames) {
    if (frame_seq > expected) ranges.push([expected, frame_seq - 1]);
    expected = Math.max(expected, frame_seq + 1);
  }
  if (expected <= through) ranges.push([expected, through]);
  return ranges;
}

const issues = {
  CRC: 'CRC 校验失败', HEADER: '帧头或端点不符', LENGTH: '帧长不符', PAYLOAD: '应答内容无效',
  FIELDS: '容量、运行代或序号不符', SEQUENCE: '并非本次探测的应答',
};

export function describeReport(frame) {
  if (frame.report_issue) return 'REPORT 应答 · ' +
    (issues[frame.report_issue] ?? '校验失败') + ' · 保留上次有效观测';
  const bytes = bytesOf(frame.hex);
  const view = new DataView(bytes.buffer);
  const crc = view.getUint32(48, true).toString(16).toUpperCase().padStart(8, '0');
  const endpoint = '0x' + bytes[5].toString(16).toUpperCase().padStart(2, '0');
  const report = frame.report;
  const detail = report ? `校验通过 · OK · ${report.state} · 当前代 ${report.current_epoch} · 下个序号 ${report.next_seq} · AXI ${report.axi_bytes / 1024} KiB · DTCM ${report.dtcm_bytes / 1024} KiB` : '请求';
  return `ISA ${bytes[2]}.${bytes[3]} · REPORT 0x03 · 端点 ${endpoint} · ${bytes.length} B · ` +
    `epoch ${view.getUint32(8, true)} · seq ${view.getUint32(12, true)} · CRC ${crc} · ${detail}`;
}

function sent(receipt) {
  const tx = 'TX #' + receipt.tx_frame_seq;
  const rx = receipt.rx_frame_seq ? ' · RX #' + receipt.rx_frame_seq : '';
  if (receipt.probe_error) {
    const cause = receipt.probe_error === 'NO_RESPONSE' ? '未应答' :
      issues[receipt.report_issue] ?? '校验失败';
    return tx + rx + ' · ' + cause + '，保留上次观测';
  }
  return tx + ' 已送达模拟串口 · ' + receipt.length + ' B' + rx;
}

export class Terminal {
  session = null;
  drafts = new Map();
  events = [];
  last = 0;
  busy = false;
  ready = false;
  rechecking = false;
  renewal = null;
  paused = false;

  constructor({ api, sendSubscription }) {
    this.api = api;
    this.sendSubscription = sendSubscription;
    $('#acquire').onclick = () => this.acquire();
    $('#release').onclick = () => this.release();
    $('#close-terminal').onclick = () => this.close();
    $('#terminal').oncancel = e => { e.preventDefault(); this.close(); };
    $('#terminal-target').onchange = () => this.choose($('#terminal-target').value);
    $('#send').onclick = () => this.send();
    $('#draft').oninput = $('#ending').onchange = $('#input-format').onchange = () => this.controls();
    $('#view-format').onchange = () => this.renderLog();
    $('#pause').onclick = () => {
      this.paused = !this.paused;
      $('#pause').setAttribute('aria-pressed', this.paused);
      set('#pause', this.paused ? '继续滚动' : '暂停滚动');
      if (!this.paused) this.renderLog();
    };
    $('#export').onclick = () => this.download();
    const log = $('#frames');
    new ResizeObserver(() => {
      // Rotating a phone may wrap a hex dump onto several new lines.
      if (!this.paused) log.scrollTop = log.scrollHeight;
    }).observe(log);
    setInterval(() => this.renew(), 6000);
  }

  connection(snapshot, connected) {
    this.snapshot = snapshot;
    this.connected = connected;
    this.renewal = null;
    this.rechecking = false;
    this.ready = false;
    if (!$('#terminal').open) return;
    if (connected && this.session) {
      if (this.instance !== snapshot.service_id) this.expired('服务已重启，旧会话已失效');
      else if (!this.bound()) this.expired('通路已变化，旧会话已关闭');
      else this.subscribe();
    }
  }

  bound() {
    const route = this.snapshot.routers[0];
    return this.connected && this.session && this.instance === this.snapshot.service_id &&
      this.session.target_id === this.id && this.session.role === this.target.uart_role &&
      this.session.mapping_revision === this.snapshot.inventory_revision &&
      !route.fault && route.owner === 'terminal' && route.confirmed_target === this.id &&
      route.generation === this.session.generation;
  }

  open(snapshot, focus) {
    this.snapshot = snapshot;
    const select = $('#terminal-target');
    select.replaceChildren(...snapshot.targets.map(t => new Option(label(t), t.target_id)));
    this.choose(focus);
    $('#terminal').showModal();
  }

  choose(id) {
    if (this.session) return;
    if (this.id) this.saveDraft();
    this.id = id;
    $('#terminal-target').value = id;
    const draft = this.drafts.get(id);
    $('#draft').value = draft?.value ?? '';
    $('#ending').value = draft?.ending ?? 'none';
    $('#input-format').value = draft?.format ?? 'text';
    $('#view-format').value = this.command ? 'hex' : 'text';
    this.clearLog();
    this.controls();
  }

  saveDraft() {
    this.drafts.set(this.id, {
      value: $('#draft').value, format: $('#input-format').value, ending: $('#ending').value,
    });
  }

  get target() { return this.snapshot.targets.find(t => t.target_id === this.id); }
  get command() { return this.target.uart_role === 'siant'; }
  get precondition() { return { mode: 'mock', inventory_revision: this.snapshot.inventory_revision }; }
  get binding() {
    const { session_id, generation, target_id } = this.session;
    return { session_id, generation, target_id };
  }

  request(action, payload = {}, method = 'POST') {
    return this.api(`/sessions/${this.session.session_id}${action}`,
      { ...this.precondition, ...this.binding, ...payload }, method, this.session.token);
  }

  async acquire() {
    this.busy = true;
    this.clearLog();
    this.controls();
    const service = this.snapshot.service_id;
    try {
      const session = await this.api('/sessions', {
        ...this.precondition, target_id: this.id, role: this.target.uart_role, queue: false,
      });
      if (service !== this.snapshot.service_id || session.target_id !== this.id ||
          session.confirmed_target !== this.id || session.mapping_revision !== this.snapshot.inventory_revision ||
          session.role !== this.target.uart_role) {
        return this.expired('申请结果与当前服务或目标不符，请重新核对');
      }
      this.instance = service;
      this.session = session;
      if (this.connected) this.subscribe();
    } catch (error) {
      set('#receipt', errorText(error));
    } finally {
      this.busy = false;
      this.controls();
    }
  }

  subscribe() {
    this.ready = false;
    this.sendSubscription({ action: 'subscribe', ...this.binding, token: this.session.token, after: this.last });
  }

  async renew() {
    if (!this.ready || !this.bound() || this.busy || this.renewal) return;
    const request = this.request('/renew');
    this.renewal = request;
    try { await request; }
    catch (error) {
      // A reconnect or release supersedes an outstanding HTTP receipt.
      if (this.renewal !== request) return;
      if (typeof error.code === 'string') return this.expired(error.message);
      if (!this.bound()) return this.expired('通路已变化，旧会话已关闭');
      // The WebSocket may still be healthy. Confirm the same binding and
      // cursor before enabling sends again. Never replay a terminal write.
      this.rechecking = true;
      this.subscribe();
      this.controls();
    } finally {
      if (this.renewal === request) this.renewal = null;
    }
  }

  expired(message) {
    this.renewal = null;
    this.rechecking = false;
    this.ready = false;
    this.session = null;
    set('#receipt', message);
    this.controls();
  }

  async release() {
    if (!this.session || this.busy) return;
    this.busy = true;
    this.controls();
    try {
      await this.request('', {}, 'DELETE');
      this.expired('会话已释放');
    } catch (error) {
      if (['STALE_SESSION', 'QUARANTINED'].includes(error.code)) this.expired(error.message);
      else set('#receipt', errorText(error));
    } finally {
      this.busy = false;
      this.controls();
    }
  }

  async close() {
    if (this.busy) return;
    if (this.session && this.connected) await this.release();
    if (this.session && this.connected) return;
    // A disconnected interactive lease will be reclaimed by the server. Never
    // forward the previous tab's token, pending bytes or transcript to a new tab.
    this.session = null;
    this.ready = false;
    this.saveDraft();
    this.clearLog();
    $('#terminal').close();
  }

  outgoing() {
    if (this.command) return { format: 'report', length: 52 };
    const format = $('#input-format').value;
    const input = $('#draft').value;
    const ending = { none: '', lf: '0a', crlf: '0d0a' }[$('#ending').value];
    let hex = format === 'hex' ? input.replace(/\s/g, '').toLowerCase() : toHex(new TextEncoder().encode(input));
    if (!/^(?:[0-9a-f]{2})*$/.test(hex)) return null;
    hex += ending;
    return { hex, format, length: hex.length / 2 };
  }

  async send() {
    if (!this.ready || this.busy || !this.bound()) return;
    const message = this.outgoing();
    if (!message || message.length < 1 || message.length > 512) return;
    this.busy = true;
    this.controls();
    set('#receipt', '正在提交…');
    $('#receipt').classList.remove('invalid');
    const current = this.session;
    try {
      const result = await this.request('/messages', { ...message, client_message_id: crypto.randomUUID() });
      if (current !== this.session) return;
      set('#receipt', sent(result));
      $('#receipt').classList.toggle('invalid', !!result.probe_error);
      if (!this.command) $('#draft').value = '';
    } catch (error) {
      if (current !== this.session) return;
      if (['STALE_SESSION', 'QUARANTINED'].includes(error.code)) this.expired(error.message);
      else set('#receipt', errorText(error));
    } finally {
      this.busy = false;
      this.controls();
    }
  }

  update(snapshot, time) {
    this.snapshot = snapshot;
    this.serverTime = time;
    if (!$('#terminal').open) return;
    if (this.connected && (this.ready || this.rechecking) && this.session && !this.bound()) {
      this.expired('通路已变化，旧会话已关闭');
    }
    this.controls();
  }

  controls() {
    const t = this.target, route = this.snapshot.routers[0];
    const holder = this.snapshot.targets.find(item => item.target_id === route.confirmed_target);
    const communication = t.fields.communication;
    const stale = t.uart_role === 'console' && (communication?.value !== 'online' ||
      !fresh(communication, this.serverTime));
    const blocked = !this.connected ? '服务已断开，停止收发。交互租期到期后将回收会话。' :
      this.rechecking ? '续租回执未收到，暂停发送，正在重新核验会话…' :
      stale ? '通信观测不可用或已过期，请先刷新状态' :
      route.fault?.message ?? uartBlock(t) ??
      (!this.session && route.waiting_job ? '模拟更新已预约或独占通路，请等待作业结束' : null) ??
      (!this.session && holder ? `${holder.name} 正独占调试通路，请等待释放` : '');
    const allowed = this.ready && this.bound() && !blocked;
    $('#terminal-target').disabled = !!this.session || this.busy;
    $('#acquire').hidden = !!this.session;
    $('#acquire').disabled = this.busy || !!blocked;
    $('#release').hidden = !this.session;
    $('#release').disabled = this.busy || !this.connected;
    $('#close-terminal').disabled = this.busy;
    set('#requested', t.name);
    set('#confirmed', !this.connected ? '待重连核验' : this.rechecking ? '待重新核验' :
      route.fault ? '未知 · 已隔离' : holder?.name ?? '未选路');
    set('#generation', this.connected && !this.rechecking && holder && !route.fault ? route.generation : '—');
    const port = this.command ? 'SiANT 命令口 · 3 Mbaud · 8N1' :
      t.uart_role === 'console' ? '独立控制台 · 115200 baud · 8N1' : '串口用途未知';
    const observation = t.fields.state?.value === 'RUNNING' && t.fields.task?.value
      ? t.fields.task : t.fields.state;
    const previous = !this.connected || !fresh(observation, this.serverTime);
    const value = observation?.value == null ? '无数据' : (previous ? '上次观测 ' : '') + observation.value;
    set('#uart-info', `${port} · ${value}`);
    set('#terminal-status', blocked || (allowed ?
      '已核对模拟目标 · 本页独占，后台轮询暂停' : this.session ?
        '正在核验会话…' : '通路空闲 · 申请独占后才能收发'));
    $('#terminal-status').classList.toggle('blocked', !!blocked);
    $('#console-send').hidden = this.command;
    $('#probe-info').hidden = !this.command;
    set('#send', this.command ? '读取 REPORT' : '发送');
    $('#draft').disabled = this.busy || !!t.terminal_reason;
    const message = this.outgoing();
    set('#length', message ? `${message.length} / 512 B` : '需要完整十六进制字节');
    $('#send').disabled = this.busy || !allowed || !message || !message.length || message.length > 512;
  }

  event(event) {
    const current = this.session;
    if (!current) return;
    if (event.event_type === 'terminal.denied') return this.expired('会话验证失败，请重新申请');
    if (event.session_id !== current.session_id || event.target_id !== this.id ||
        event.generation !== current.generation) return;
    if (event.event_type === 'terminal.subscribed') {
      if (!this.bound()) return this.expired('通路已变化，旧会话已关闭');
      this.rechecking = false;
      this.ready = true;
      if (event.gap) this.last = Math.max(this.last, event.gap[1]);
      for (const frame of event.frames) this.accept(frame);
      this.controls();
    } else this.accept(event);
    this.renderLog();
  }

  accept(frame) {
    if (!this.session || frame.service_id !== this.instance || frame.session_id !== this.session.session_id ||
        frame.generation !== this.session.generation || frame.target_id !== this.id ||
        !Number.isSafeInteger(frame.frame_seq) || frame.frame_seq <= this.last) return;
    this.last = frame.frame_seq;
    this.events.push(frame);
    if (this.events.length > 64) this.events.shift();
  }

  clearLog() {
    this.events = [];
    this.last = 0;
    this.paused = false;
    $('#pause').setAttribute('aria-pressed', 'false');
    set('#pause', '暂停滚动');
    set('#receipt', '');
    $('#receipt').classList.remove('invalid');
    this.renderLog();
  }

  renderLog() {
    const log = $('#frames');
    const position = log.scrollTop;
    const hex = $('#view-format').value === 'hex';
    log.replaceChildren();
    $('#export').disabled = this.events.length === 0;
    const gaps = missingFrames(this.events, this.last);
    const missing = gaps.map(([a, b]) => a === b ? String(a) : a + '–' + b).join('、');
    $('#terminal-gap').hidden = !gaps.length;
    set('#terminal-gap', gaps.length ? '缺少第 ' + missing + ' 帧 · 最多保留最近 64 帧' : '');
    if (!this.events.length) log.append('等待本次会话的收发数据…');
    for (const frame of this.events) {
      const row = document.createElement('div');
      row.className = 'frame ' + frame.direction;
      const stamp = new Date(frame.observed_at_ms).toLocaleTimeString('zh-CN', { hour12: false });
      const bytes = hex ? frame.hex.match(/../g).join(' ').toUpperCase() : new TextDecoder().decode(bytesOf(frame.hex));
      row.innerHTML = '<time></time><b></b><span></span>';
      row.children[0].textContent = stamp;
      row.children[1].textContent = frame.direction.toUpperCase() + ' #' + frame.frame_seq;
      row.children[2].textContent = this.command && !hex ? `${frame.length} B` : bytes;
      if (this.command) {
        const parsed = document.createElement('small');
        parsed.textContent = describeReport(frame);
        if (frame.report_issue) row.classList.add('invalid');
        row.append(parsed);
      }
      log.append(row);
    }
    log.scrollTop = this.paused ? position : log.scrollHeight;
  }

  download() {
    const missing_ranges = missingFrames(this.events, this.last);
    const data = {
      mode: 'mock', target_id: this.id,
      missing: missing_ranges.length === 1 ? missing_ranges[0] : null, missing_ranges, frames: this.events,
    };
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `siant-${this.id}-${Date.now()}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
}
