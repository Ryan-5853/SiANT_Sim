import { applyEvent, fresh, selectedIds, stateOf, uartBlock, versionState } from './state.mjs';
import { Terminal } from './terminal.mjs';
import { Jobs } from './jobs.mjs';
import { showHost, reviewPage } from './host-view.mjs';
import { Configuration } from './configuration.mjs';
import { showFeedback } from './feedback.mjs';
import { showSimulation } from './simulation.mjs';
import { RouteAudit } from './audit.mjs';
import { TargetHistory } from './activity.mjs';

const $ = selector => document.querySelector(selector);
const icon = id => `<svg class="icon ${id}" aria-hidden="true"><use href="/icons.svg#${id}"/></svg>`;
const text = (el, value) => { if (el.textContent !== String(value)) el.textContent = value; };
const names = { all: '全部节点', RUNNING: '运行中', READY: '就绪', FAULT: '故障', STALE: '数据过期',
  UNKNOWN: '无数据', IDLE: '空闲', HALTED: '已停机', MAINTENANCE: '维护中' };
const versions = { unknown: '运行待核验', build_only: '仅版本号相符', verified: '模拟验证通过',
  build_mismatch: '版本号不符', digest_mismatch: '摘要不符', failed: '自检失败' };
const sources = { host: 'Host 事件', report: '串口 REPORT', diagnostic: '启动诊断' };
const roles = { console: '独立控制台', siant: 'SiANT 命令口', unknown: '用途未知' };
const selected = new Set();
const selection = () => selectedIds(snapshot, [], selected);
const target = () => snapshot.targets.find(t => t.target_id === focus);
const now = () => serverAt + performance.now() - localAt;
const unreachable = t => t.fields.communication?.value === 'offline' && fresh(t.fields.communication, now());
const probeErrors = { NO_RESPONSE: '未应答', INVALID_REPORT: '应答校验失败' };
let snapshot, socket, retry, serverAt, localAt, watchdog, generation = 0;
let focus, online = false;
const refreshes = new Map();
const terminal = new Terminal({ api, sendSubscription: data => socket.send(JSON.stringify(data)) });
const jobs = new Jobs(api, () => selection().length ? selection() : [focus]);
const configuration = new Configuration(api);
const audit = new RouteAudit(api);
const activity = new TargetHistory(api, target, id => jobs.open(true, id));

const clock = time => new Date(time).toLocaleTimeString('zh-CN', { hour12: false });
function age(field) {
  if (!field) return '无数据';
  const seconds = Math.floor((now() - field.received_at_ms) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return '时间异常';
  if (seconds < 1) return '刚刚';
  if (seconds < 60) return `${seconds} 秒前`;
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒前`;
}

let hide, refreshNotice = false;
function notice(message, refresh = false) {
  refreshNotice = refresh;
  clearTimeout(hide);
  text($('#notice'), message);
  $('#notice').hidden = false;
  hide = setTimeout(() => { $('#notice').hidden = true; }, 3500);
}

// A return to the same target still shares its pending refresh. Only the
// original visit may show its receipt, and only on the same connection.
function retireRefresh() {
  const pending = refreshes.get(focus);
  if (pending) pending.retired = true;
  if (refreshNotice) $('#notice').hidden = true;
}

async function api(path, data, method = 'POST', token) {
  const opts = { signal: AbortSignal.timeout(6000) };
  if (data) Object.assign(opts, {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  });
  if (token) opts.headers.Authorization = 'Bearer ' + token;
  const response = await fetch('/api/v1' + path, opts);
  if (response.ok && path === '/firmware/preview-project') {
    if (response.headers.get('Content-Type') !== 'application/zip') throw new Error('工程归档格式不正确');
    return response.blob();
  }
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.message), { code: result.code, details: result.details });
  return result;
}

function setConnection(connected, message = '') {
  online = connected;
  if (!online) {
    retireRefresh();
    refreshes.clear();
  }
  $('#connection').classList.toggle('connected', online);
  text($('#connection'), online ? '服务已连接' : '正在重连');
  $('#warning').hidden = !message;
  text($('#warning'), message);
  if (snapshot) {
    if (!$('#host-view').hidden) showHost(snapshot, connected, now());
    terminal.connection(snapshot, connected);
    // Connection transitions invalidate live ownership even while a tab's
    // animation frames are suspended. Keep dated observations visible.
    drawRouter();
    drawDetails();
    configuration.update(snapshot.inventory_revision, online, snapshot.service_id);
  }
}

function syncTime(server_time_ms) {
  serverAt = server_time_ms;
  localAt = performance.now();
}

// A fresh snapshot supersedes the old socket, including delayed callbacks from
// a previously disconnected tab. Reconnecting a healthy log only needs replay.
async function connect(full) {
  const instance = ++generation;
  clearTimeout(retry);
  clearTimeout(watchdog);
  socket?.close();
  setConnection(false, !full && snapshot ? '正在补发断线期间的观测，保留上次数据…' : '');
  let retired = false, needSnapshot = full;
  const failed = (forceSnapshot = false) => {
    if (retired || instance !== generation) return;
    retired = true;
    clearTimeout(watchdog);
    setConnection(false, snapshot ? '管理服务已断开，保留上次观测。正在尝试恢复连接…' : '暂时无法读取设备清单，正在重试…');
    retry = setTimeout(() => connect(forceSnapshot || needSnapshot || !snapshot), 1200);
  };
  try {
    if (full) {
      const data = await api('/snapshot');
      if (instance !== generation) return;
      if (data.mode !== 'mock') throw new Error('仅支持模拟模式');
      snapshot = data;
      syncTime(data.server_time_ms);
      if (!target()) focus = snapshot.targets[0].target_id;
      buildDashboard();
      needSnapshot = false;
    }
    const params = new URLSearchParams({ service_id: snapshot.service_id, cursor: snapshot.cursor });
    const ws = socket = new WebSocket(`ws://${location.host}/api/v1/events?${params}`);
    const arm = () => {
      clearTimeout(watchdog);
      watchdog = setTimeout(() => { ws.close(); failed(); }, 9000);
    };
    arm();
    ws.onclose = ({ code }) => {
      if (retired || instance !== generation) return;
      if (code === 1013) notice('接收积压，恢复时将重新读取快照');
      failed(code === 1013);
    };
    ws.onmessage = message => {
      if (retired || instance !== generation) return;
      arm();
      let event;
      try { event = JSON.parse(message.data); }
      catch { ws.close(); return failed(true); }
      if (typeof event?.event_type === 'string' && event.event_type.startsWith('terminal.')) {
        return terminal.event(event);
      }
      const change = applyEvent(snapshot, event);
      if (change === 'gap') {
        notice(event?.reason === 'history_lost' && Array.isArray(event.missing)
          ? `事件 ${event.missing.join('–')} 已过期，重新读取快照`
          : '服务标识或事件游标已变化，重新读取快照');
        return connect(true);
      }
      if (change === 'heartbeat') return syncTime(event.server_time_ms);
      // A newly observed event can arrive ahead of the previous heartbeat's
      // estimated clock. Never turn an older replay into a new receipt.
      if (online && change === 'updated' && Number.isSafeInteger(event.observed_at_ms) &&
          event.observed_at_ms > now()) syncTime(event.observed_at_ms);
      if (online && event.event_type === 'alert.raised') {
        const label = snapshot.targets.find(t => t.target_id === event.target_id)?.name;
        notice((label ?? '共享组') + ' 告警 · ' + event.payload.code +
          (event.payload.archived === false ? '，未能归档' : ' · 见历史'));
      }
      if (change === 'ready') {
        syncTime(event.server_time_ms);
        setConnection(true);
      }
      if (change !== 'duplicate') requestDraw();
    };
  } catch { failed(); }
}

function drawer(open) {
  document.body.classList.toggle('drawer-open', open);
  $('#side').classList.toggle('open', open);
  $('#scrim').hidden = !open;
}

function clearFilters() {
  $('#query').value = '';
  $('#filter').value = 'all';
  draw();
}

function choose(id, reveal) {
  if (focus !== id) retireRefresh();
  focus = id;
  if (reveal) clearFilters();
  else draw();
  drawer(false);
  if ($('#detail').getBoundingClientRect().bottom > innerHeight) {
    $('#detail').scrollIntoView({ block: 'nearest' });
  }
}

function buildDashboard() {
  $('#dashboard').hidden = false;
  text($('#caption'), `${snapshot.boards.length} 块计算板 · ${snapshot.targets.length} 颗 MCU · 模拟观测`);
  text($('#inventory-count'), `${snapshot.boards.length} 板 / ${snapshot.targets.length} MCU`);
  $('#tree').replaceChildren();
  $('#rows').replaceChildren();
  $('#metrics').replaceChildren();
  for (const [type, symbol] of Object.entries({
    all: 'chip', RUNNING: 'pulse', READY: 'board', FAULT: 'fault', STALE: 'clock', MAINTENANCE: 'link',
  })) {
    const button = document.createElement('button');
    button.dataset.state = type;
    button.innerHTML = `<span class="symbol">${icon(symbol)}</span><span><label>${names[type]}</label><b></b></span>`;
    button.onclick = () => {
      $('#filter').value = type;
      $('#query').value = '';
      draw();
    };
    $('#metrics').append(button);
  }
  for (const board of snapshot.boards) {
    const branch = document.createElement('details');
    branch.open = true;
    branch.id = board.board_id;
    branch.innerHTML = `<summary><input type="checkbox">${icon('board')}<span></span>${icon('down')}<small></small></summary><div class="branch"></div>`;
    text(branch.querySelector('span'), board.name);
    const check = branch.querySelector('input');
    check.setAttribute('aria-label', '选择' + board.name);
    check.onchange = () => mark(selectedIds(snapshot, [board.board_id], []), check.checked);
    $('#tree').append(branch);
  }
  for (const t of snapshot.targets) {
    const branch = $(`#${t.board_id} .branch`);
    const button = document.createElement('button');
    button.id = 'tree-' + t.target_id;
    button.innerHTML = '<span class="dot"></span><span class="name"></span><small></small>';
    text(button.querySelector('.name'), t.name);
    text(button.querySelector('small'), t.mcu_slot);
    button.onclick = () => choose(t.target_id, true);
    branch.append(button);

    const row = document.createElement('tr');
    row.id = t.target_id;
    row.innerHTML = `<td><input type="checkbox"></td>
      <td><button class="node"></button><small class="slot"></small></td>
      <td><span class="badge"><i class="dot"></i><span></span></span></td>
      <td><div class="work"></div><progress max="100" aria-label="模拟任务进度" hidden></progress></td>
      <td><span class="mono firmware"></span><small class="different" hidden>待更新</small></td>
      <td class="origin"></td><td><span class="age"></span><small class="time mono"></small></td>
      <td>${icon('right')}</td>`;
    text(row.querySelector('.node'), t.name);
    text(row.querySelector('.slot'), `计算板 ${t.board_id.slice(1)} · ${t.mcu_slot}`);
    row.onclick = event => { if (!event.target.matches('input')) choose(t.target_id, false); };
    const check = row.querySelector('input');
    check.setAttribute('aria-label', '选择' + t.name);
    check.onchange = () => mark([t.target_id], check.checked);
    $('#rows').append(row);
  }
  draw();
}

function mark(ids, checked) {
  for (const id of ids) {
    if (checked) selected.add(id);
    else selected.delete(id);
  }
  draw();
}

function checkbox(box, ids) {
  const count = ids.filter(id => selected.has(id)).length;
  box.indeterminate = count > 0 && count < ids.length;
  box.checked = count > 0 && count === ids.length;
  box.disabled = !ids.length;
}

function drawRow(t, state, version) {
  const branch = $('#tree-' + t.target_id);
  branch.classList.toggle('active', focus === t.target_id);
  branch.dataset.state = state;
  branch.title = names[state];
  const row = $('#' + t.target_id);
  const part = selector => row.querySelector(selector);
  const fields = t.fields;
  row.classList.toggle('active', focus === t.target_id);
  row.dataset.state = state;
  part('input').checked = selected.has(t.target_id);
  text(part('.badge span'), t.maintenance ? '维护中' : names[state]);
  const work = part('.work');
  work.className = 'work';
  const progress = state === 'RUNNING' && !t.maintenance && fresh(fields.progress, now()) &&
    fields.progress.source === fields.state.source && Number.isFinite(fields.progress.value);
  let summary = '无活动任务';
  if (t.maintenance) summary = t.host?.state === 'draining' ? 'Host 排空中' : '模拟维护';
  else if (state === 'RUNNING') {
    work.classList.add('task');
    const task = fresh(fields.task, now()) && fields.task.source === fields.state.source ? fields.task.value : '任务未上报';
    summary = progress ? `${task} · ${fields.progress.value}%` : task + ' · 进度未知';
    if (progress) part('progress').value = fields.progress.value;
  } else if (state === 'FAULT') {
    work.classList.add('alert');
    summary = fresh(fields.fault, now()) && fields.fault.source === fields.state.source ?
      fields.fault.value : '故障原因未知';
  } else if (state === 'STALE') summary = `上次${names[fields.state.value]}`;
  else if (state === 'UNKNOWN') summary = '无数据';
  text(work, summary);
  part('progress').hidden = !progress;
  const build = fields.running_build;
  text(part('.firmware'), build?.value ? build.value + (fresh(build, now()) ? '' : ' (过期)') : '未知');
  const planned = t.pending_update;
  const label = planned ? (planned.phase === 'queued' ? '已排队' : planned.phase === 'awaiting_host' ? '待接纳' : '更新中')
    : ['build_only', 'verified'].includes(version) ? '' : versions[version];
  text(part('.different'), label);
  part('.different').hidden = !label;
  const source = sources[fields.state?.source] ?? '无数据';
  text(part('.origin'), source + (unreachable(t) ? '\n通路不可达' : ''));
  part('.origin').classList.toggle('unreachable', unreachable(t));
  text(part('.age'), age(fields.state));
  text(part('.time'), fields.state ? clock(fields.state.received_at_ms) : '—');
}

function drawDetails() {
  const t = target(), f = t.fields;
  const source = f.state && sources[f.state.source];
  const value = (key, format = String) => {
    const field = f[key];
    return field?.value != null ? format(field.value) + (fresh(field, now()) ? '' : '（过期）') : '无数据';
  };
  text($('#detail-name'), t.name + ' 详情');
  const sections = [
    [
      ['芯片型号', t.part], ['位置', `${t.board_id} · ${t.mcu_slot} · 修订 ${t.board_revision}`],
      ['端点', `0x${t.endpoint.toString(16).padStart(2, '0')} · ${roles[t.uart_role]}`],
      ['身份核验', !online ? '断线 · 待重新核验' : snapshot.routers[0]?.fault ? '通路隔离 · 未核实' :
        snapshot.routers[0]?.confirmed_target === focus ? '模拟回读通过' : '待选路核验'],
    ], [
      [online ? '通信链路' : '上次通信', value('communication', v => v === 'online' ? '可达' : v === 'offline' ? '不可达' : '未知')],
      [!online || t.maintenance || unreachable(t) ? '上次状态' : '设备状态', value('state', s => names[s] ?? names.UNKNOWN)],
      ['观测来源', f.state ? `${source} · 有效期 ${f.state.ttl_ms / 1000} 秒` : '无数据'],
      ['温度', value('temperature')],
    ], [
      ['计划固件', t.planned_build], ['最近写入', value('last_written')],
      ['运行版本', value('running_build')], ['最近自检', value('self_check')],
      [online ? '版本核对' : '上次版本核对', versions[versionState(t, now())]],
    ],
  ];
  const poll = snapshot.routers[0]?.poll;
  const observation = poll?.targets?.find(row => row.target_id === t.target_id);
  if (observation) {
    const last = observation.last_at_ms == null ? '尚未轮询' :
      clock(observation.last_at_ms) + ' · ' + (probeErrors[observation.last_error] ?? '有应答');
    sections[1].push(['上次轮询', last], ['连续失败',
      `${observation.consecutive_failures} 次 · 阈值 ${poll.failure_limit} 次`]);
    if (observation.last_valid_ms != null) sections[1].push(['有效应答', clock(observation.last_valid_ms)]);
  }
  if (t.pending_update) {
    const update = t.pending_update;
    sections[2].push(['待完成更新', `${update.count} 项 · ${update.job_id.slice(0,8)}`]);
  }
  if (f.axi) {
    sections[1].push(['容量', `AXI ${value('axi', b => b / 1024 + ' KiB')} · DTCM ${value('dtcm', b => b / 1024 + ' KiB')}`]);
  }
  if (t.host && (t.refresh === 'host' || t.maintenance)) {
    const hostState = { host: 'Host 持有', draining: '正在排空', maintenance: '已交接维护',
      unavailable: '不可用', unassigned: '未占用' };
    sections[0].push(['模拟 Host', hostState[t.host.state] + ' · 代次 ' + t.host.generation]);
    sections[1].push(['发出 / 应答', t.host.submitted + ' / ' + t.host.responded]);
    if (t.host.state === 'draining') {
      const p = t.host.pending;
      sections[2].push(['待排空', `命令 ${p.command} · DMA ${p.dma} · 窗口 ${p.window} · 依赖 ${p.dependency}`]);
    }
  }
  const properties = $('#properties');
  const key = JSON.stringify(sections);
  if (properties.dataset.key !== key) {
    properties.dataset.key = key;
    properties.replaceChildren();
    for (const fields of sections) {
      const block = document.createElement('div');
      for (const [label, content] of fields) {
        const line = document.createElement('p');
        line.innerHTML = '<span></span><b></b>';
        text(line.firstChild, label);
        text(line.lastChild, content);
        block.append(line);
      }
      properties.append(block);
    }
  }
  activity.update(snapshot, online);
  $('#open-terminal').disabled = !online;
  const blocked = t.refresh === 'report' ? uartBlock(t) : null;
  $('#refresh').disabled = !online || !t.refresh || t.maintenance || !!blocked || refreshes.has(focus);
  text($('#reason'), t.refresh_reason ?? blocked ?? '');
}

function drawRouter() {
  const router = snapshot.routers[0], poll = router.poll;
  audit.update(snapshot, online);
  const node = id => snapshot.targets.find(t => t.target_id === id)?.name;
  text($('#occupancy'), !online ? '通路状态待重连' : router.fault ? '已隔离 · ' + router.fault.message :
    router.owner ? `${node(router.confirmed_target)} · ${{ terminal: '终端独占', deployment: '更新独占', poll: '轮询中' }[router.owner]}` :
      router.waiting_job ? '更新作业已预约' : '调试通路空闲');
  $('#router').classList.toggle('faulted', !!router.fault);
  const failure = poll.targets?.find(row => row.target_id === poll.target_id)?.consecutive_failures ?? 0;
  const detail = poll.pending ? '等待刷新' : poll.paused ? '轮询暂停' : failure ?
    '连续失败 ' + failure + ' 次' : '只读轮询 ' + poll.period_ms / 1000 + ' 秒';
  text($('#poll-status'), !online ? '当前轮询未知' : poll.target_id ? node(poll.target_id) + ' · ' + detail : '无安全轮询目标');
  $('#poll-status').classList.toggle('unreachable', failure >= poll.failure_limit);
  text($('#poll-age'), poll.measured_ms === null ? '实际周期待测' : `上轮间隔 ${(poll.measured_ms / 1000).toFixed(1)} 秒`);
  const oldest = snapshot.targets.reduce((a,b) =>
    (a.fields.state?.received_at_ms ?? -Infinity) <= (b.fields.state?.received_at_ms ?? -Infinity) ? a : b);
  text($('#oldest'), `最久未刷新 · ${oldest.name} · ${age(oldest.fields.state)} ›`);
  $('#oldest').onclick = () => choose(oldest.target_id, true);
  terminal.update(snapshot, now());
  jobs.update(snapshot, online, now());
}

let scheduled = false;
function requestDraw() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => { scheduled = false; draw(); });
}

function draw() {
  if (!snapshot) return;
  if (!$('#host-view').hidden) return showHost(snapshot, online, now());
  const counts = { all: snapshot.targets.length };
  const query = $('#query').value.toLowerCase().trim();
  const filter = $('#filter').value;
  const visible = [];
  for (const t of snapshot.targets) {
    const state = t.maintenance ? 'MAINTENANCE' : stateOf(t, now());
    counts[state] = (counts[state] ?? 0) + 1;
    const version = versionState(t, now());
    const different = ['build_mismatch','digest_mismatch'].includes(version);
    const unverified = ['unknown', 'failed', 'build_only'].includes(version);
    const searchable = `${t.name} ${t.target_id} ${t.board_id} 计算板 ${t.board_id.slice(1)} ${t.mcu_slot}`;
    const match = searchable.toLowerCase().includes(query)
      && (filter === 'all' || filter === state || (filter === 'version' && different) ||
        (filter === 'unverified' && unverified) || (filter === 'pending' && !!t.pending_update) ||
        (filter === 'unreachable' && unreachable(t)));
    $('#' + t.target_id).hidden = !match;
    if (match) visible.push(t.target_id);
    drawRow(t, state, version);
  }
  const maintenance = !!counts.MAINTENANCE || filter === 'MAINTENANCE';
  $('#metrics').classList.toggle('has-maintenance', maintenance);
  for (const button of $('#metrics').children) {
    if (button.dataset.state === 'MAINTENANCE') button.hidden = !maintenance;
    text(button.querySelector('b'), counts[button.dataset.state] ?? 0);
    button.setAttribute('aria-pressed', button.dataset.state === filter);
  }
  for (const board of snapshot.boards) {
    const summary = $(`#${board.board_id} summary`);
    checkbox(summary.querySelector('input'), board.target_ids);
    const states = board.target_ids.map(id => names[$('#' + id).dataset.state]);
    const aggregate = [...new Set(states)].map(state => `${states.filter(item => item === state).length} ${state}`);
    summary.title = `${states.length} 颗 · ${aggregate.join('、')}`;
    text(summary.querySelector('small'), aggregate.join(' · '));
  }
  text($('#matches'), `${visible.length} / ${counts.all}`);
  $('#empty').hidden = !!visible.length;
  $('#selection').hidden = !selection().length;
  const labels = snapshot.targets.filter(t => selected.has(t.target_id)).map(t => t.name);
  text($('#selection span'), `已选 ${labels.length} 颗 · ${labels.join('、')}`);
  checkbox($('#select-all'), visible);
  $('#select-all').onchange = event => mark(visible, event.target.checked);
  text($('#cursor'), `清单 ${snapshot.inventory_revision} · 游标 ${snapshot.cursor}`);
  drawRouter();
  drawDetails();
}

$('#overview').onclick = () => {
  if (['simulation', 'feedback', 'host'].includes(reviewPage())) location.hash = '/';
  else { drawer(false); clearFilters(); window.scrollTo(0, 0); }
};
for (const page of ['simulation', 'feedback', 'host']) {
  $('#open-' + page).onclick = () => {
    drawer(false);
    if (location.hash === '#/' + page) window.scrollTo(0, 0);
    else location.hash = '/' + page;
  };
}
for (const button of document.querySelectorAll('#side button[data-scroll]')) {
  button.onclick = () => {
    drawer(false);
    document.getElementById(button.dataset.scroll)?.scrollIntoView();
  };
}
$('#open-side').onclick = () => drawer(true);
$('#scrim').onclick = $('#close-side').onclick = () => drawer(false);
document.addEventListener('keydown', e => { if (e.key === 'Escape') drawer(false); });
$('#query').oninput = $('#filter').onchange = draw;
$('#clear-filter').onclick = clearFilters;
$('#clear-selection').onclick = () => mark(selection(), false);
$('#snapshot').onclick = () => connect(true);
$('#open-terminal').onclick = () => terminal.open(snapshot, focus);
$('#raw').onclick = () => {
  text($('#data-dialog pre'), JSON.stringify(target(), null, 2));
  $('#data-dialog').showModal();
};
$('#refresh').onclick = async () => {
  const { target_id: id, name } = target();
  if (!online || refreshes.has(id)) return;
  retireRefresh();
  const pending = { retired: false };
  refreshes.set(id, pending);
  drawDetails();
  const report = message => {
    if (!pending.retired && refreshes.get(id) === pending) notice(name + ' · ' + message, true);
  };
  try {
    const result = await api(`/targets/${id}/refresh`, {
      mode: 'mock', inventory_revision: snapshot.inventory_revision,
    });
    report(result.target_id !== undefined && result.target_id !== id ? '刷新应答目标不符，请重试' : result.reason);
  } catch (error) { report(error.message); }
  finally {
    if (refreshes.get(id) === pending) {
      refreshes.delete(id);
      if (focus === id) drawDetails();
    }
  }
};

let redraw;
function navigate() {
  // A history change must not hide an active lease or confirmation dialog.
  const modal = document.querySelector('dialog[open]');
  if (modal) return modal.addEventListener('close', navigate, { once: true });
  const page = reviewPage();
  const feedback = page === 'feedback';
  const simulation = page === 'simulation';
  const host = page === 'host';
  const report = feedback || simulation;
  drawer(false);
  window.scrollTo(0, 0);
  document.title = (host ? 'Host 会话' : feedback ? '生成核查' : simulation ? '仿真结果' : '集群总览') + ' · SiANT 模拟管理台';
  for (const id of ['#tree', '#side > .tree-heading', '#cluster-crumb', '#cluster-view']) $(id).hidden = report || host;
  for (const id of ['#host-view', '#host-crumb']) $(id).hidden = !host;
  for (const id of ['#simulation-view', '#simulation-crumb']) $(id).hidden = !simulation;
  for (const id of ['#feedback-view', '#feedback-crumb']) $(id).hidden = !feedback;
  $('#simulation-nav').hidden = $('#feedback-nav').hidden = true;
  for (const button of document.querySelectorAll('.nav-page')) button.removeAttribute('aria-current');
  $(host ? '#open-host' : feedback ? '#open-feedback' : simulation ? '#open-simulation' : '#overview').setAttribute('aria-current', 'page');
  $('#open-side').setAttribute('aria-label', report || host ? '展开导航' : '展开设备树');
  text($('#source'), host ? 'Host · 只读' : feedback ? '归档 · 只读' : simulation ? '仿真 · 只读' : '模拟数据');
  text($('#side-source'), host ? 'Host · 软件模拟' : feedback ? '固件 · 软件模拟' : simulation ? 'siant-sim · 合成参数' : '模拟环境 · LAB-01');
  clearInterval(redraw);
  if (report) {
    audit.close();
    ++generation;
    clearTimeout(retry);
    clearTimeout(watchdog);
    socket?.close();
    setConnection(false);
    const instance = generation;
    const reload = $(feedback ? '#read-feedback' : '#read-report');
    const read = feedback ? showFeedback : showSimulation;
    const current = () => instance === generation;
    reload.onclick = () => read(api, current, feedback);
    read(api, current);
  } else {
    redraw = setInterval(requestDraw, 1000);
    connect(true);
  }
}
window.addEventListener('hashchange', navigate);
navigate();
