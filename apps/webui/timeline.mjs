const labels = {
  host_dispatch: 'Host 派发',
  control: '共享控制口', ddr: '共享 DDR', data: 'DMA', cpu: 'CPU', uart_tx: 'UART TX',
  uart_rx: 'UART RX', wait: '等待 DMA', control_endpoint: '控制端点', mcu_endpoint: 'MCU 端点',
};
const reasons = {
  waiting_for_dma: '等待 DMA', ddr_busy: 'DDR 排队', control_busy: '共享控制口排队',
  data_busy: '数据口排队', cpu_busy: 'CPU 排队',
};
const num = value => value.toLocaleString('en-US');
const ns = value => num(value) + ' ns';
const trackName = lane => (lane.node == null ? '' : `N${lane.node} · `) +
  (labels[lane.resource] ?? '窗口 ' + lane.resource.slice(7));

function el(tag, cls, text) {
  const element = document.createElement(tag);
  if (cls) element.className = cls;
  if (text != null) element.textContent = text;
  return element;
}

function svg(name, attributes) {
  const element = document.createElementNS('http://www.w3.org/2000/svg', name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
}

function choices(title, entries) {
  const select = el('select');
  select.setAttribute('aria-label', title);
  for (const [label, value] of entries) select.add(new Option(label, value));
  return select;
}

export function startupDetails(run) {
  const { stage, batch = run.failed_batch, seq, truncated } = run.startup;
  const parts = [stage === 'probe' ? '启动探测' : '启动复位'];
  if (batch != null) parts.push('批次 ' + batch);
  if (seq != null) parts.push('序号 ' + seq);
  if (run.failed_index != null) parts.push('指令索引 ' + run.failed_index);
  if (run.instructions != null) parts.push('已完成 ' + num(run.instructions) + ' 条指令');
  if (truncated.length) parts.push(truncated.map(key => labels[key]).join('、') + ' 被超时截断');
  else if (run.timeline?.kind !== 'trace') parts.push('缺少逐段观测，无法定位中断环节');
  else if (run.status === 'TIMEOUT') parts.push('记录未标明截断环节');
  return parts;
}

function annotations(event) {
  const durations = el('div', 'event-durations');
  for (const [label, value] of [
    ['开始', event.start_ns], [event.incomplete ? '观测截止' : '结束', event.end_ns], ['持续', event.end_ns - event.start_ns],
  ]) {
    const box = el('div');
    box.append(el('span', '', label), el('b', '', ns(value)));
    durations.append(box);
  }
  const meta = el('p', 'event-info');
  const detail = [
    ['节点', event.node], ['批次', event.batch], ['块', event.block], ['指令', event.instruction],
    ['位置', event.position], ['层', event.layer], ['KV 头', event.kv_head], ['阶段', event.stage],
    ['窗口', event.window], ['代次', event.generation], ['载荷', event.bytes, ' B'], ['端点', event.endpoint],
    ['序号', event.seq], ['请求', event.request_bytes, ' B'], ['应答', event.response_bytes, ' B'],
  ].filter(([, value]) => value != null).map(([label, value, suffix = '']) => label + ' ' + num(value) + suffix);
  if (event.incomplete) detail.push('超时截断，尚未完成');
  if (event.scheduled_end_ns != null) detail.push('原计划结束 ' + ns(event.scheduled_end_ns));
  if (event.reason) detail.push(reasons[event.reason] ?? event.reason);
  if (event.ready_ns != null) detail.push('派发前等待 ' + ns(event.start_ns - event.ready_ns));
  for (const text of detail) meta.append(el('span', '', text));
  return [durations, meta];
}

function explorer(data) {
  const board = el('div', 'timeline-board');
  const toolbar = el('div', 'timeline-tools');
  const ids = [...new Set(data.tracks.map(t => t.node).filter(n => n != null))];
  const options = ids.map(n => [`节点 ${n}`, n]);
  if (data.tracks.some(t => t.resource.startsWith('window-'))) options.push(['共享窗口', 'windows']);
  options.push(['全部轨道', 'all']);
  const filter = choices('时间线范围', options);
  const zoom = choices('时间线缩放', [['全程', 1], ['4 倍', 4], ['16 倍', 16], ['64 倍', 64], ['256 倍', 256]]);
  const offset = el('input');
  offset.type = 'range';
  offset.min = 0;
  offset.max = 0;
  offset.value = 0;
  offset.setAttribute('aria-label', '视区起点（纳秒）');
  const span = el('span', 'mono');
  toolbar.append(filter, zoom, offset, span);
  const plot = el('div', 'timeline-plot');
  const info = el('div', 'event-panel');
  const title = el('div', 'event-choice');
  const label = el('b');
  const prev = el('button', 'button', '上一段');
  const next = el('button', 'button', '下一段');
  const detail = el('div', 'event-detail');
  detail.setAttribute('aria-live', 'polite');
  title.append(label, prev, next);
  info.append(title, detail);
  board.append(toolbar, plot, info, el('p', 'run-note', data.kind === 'trace'
    ? '右侧为整轮占比。选择色块查看原始纳秒区间。共享轨道同时显示各节点占用，窗口可单独查看。'
    : '仅有端点批次起止时刻。色块包含收发、排队和执行，不能据此拆分 CPU 与 DMA 忙时。'));

  let lanes, active, selected = 0;
  const duration = Math.max(data.sim_time_ns, 1);
  const width = () => Math.ceil(duration / Number(zoom.value));
  const origin = () => Number(offset.value);

  function updateEvent() {
    prev.disabled = selected === 0;
    next.disabled = selected === active.events.length - 1;
    const event = active.events[selected];
    label.textContent = `${trackName(active)} · ${event.name} · ${selected + 1} / ${active.events.length}`;
    detail.replaceChildren(...annotations(event));
  }

  function pick(lane, index, focus = false) {
    active = lane;
    selected = Math.max(0, Math.min(index, lane.events.length - 1));
    const e = lane.events[selected];
    if (e.start_ns >= origin() + width() || e.end_ns <= origin()) {
      offset.value = Math.round((e.start_ns + e.end_ns - width()) / 2);
    }
    draw();
    if (focus) plot.querySelector('.active svg').focus({ preventScroll: true });
  }
  function closest(lane, time) {
    return lane.events.reduce((best, e, i) => {
      const distance = x => Math.max(time - x.end_ns, x.start_ns - time, 0);
      return distance(e) < distance(lane.events[best]) ? i : best;
    }, 0);
  }
  function draw() {
    const start = origin(), end = start + width();
    span.textContent = `${(start / 1e6).toFixed(3)} – ${(end / 1e6).toFixed(3)} ms`;
    offset.setAttribute('aria-valuetext', ns(start));
    plot.replaceChildren();
    const axis = el('div', 'timeline-lane time-scale');
    const ticks = el('div');
    for (let i = 0; i <= 4; i++) ticks.append(el('span', '', ((start + i * width() / 4) / 1e6).toFixed(3)));
    axis.append(el('span', '', '轨道 / ms'), ticks, el('span', '', '占比'));
    plot.append(axis);
    for (const lane of lanes) {
      const row = el('div', 'timeline-lane' + (active === lane ? ' active' : ''));
      const title = trackName(lane);
      const line = svg('svg', { viewBox: '0 0 1000 24', preserveAspectRatio: 'none',
        role: 'button', tabindex: 0, 'aria-label': title + '，方向键切换区间' });
      const resource = lane.resource.startsWith('window-') ? 'window' : lane.resource;
      line.dataset.channel = resource;
      const share = lane.busy_ns / duration;
      row.append(el('span', '', title), line, el('span', '', (share * 100).toFixed(1) + '%'));
      for (const [i, event] of lane.events.entries()) {
        if (event.end_ns <= start || event.start_ns >= end) continue;
        const x = (Math.max(start, event.start_ns) - start) / width() * 1000;
        const x2 = (Math.min(end, event.end_ns) - start) / width() * 1000;
        // A cutoff at the very end of a lane can be narrower than a pixel.
        // Draw a short end marker inside the lane, keeping the exact detail.
        const tiny = event.incomplete && event.end_ns <= end && x2 - x < 16;
        const mark = svg('rect', { x: tiny ? x2 - 16 : x, y: tiny ? 8 : 3, height: tiny ? 8 : 18,
          width: tiny ? 16 : Math.max(x2 - x, 1), 'data-index': i });
        if (active === lane && selected === i) mark.classList.add('inspected');
        if (event.incomplete || event.name === 'TIMEOUT' || event.name === 'CANCELLED') mark.classList.add('interrupted');
        line.append(mark);
      }
      line.onclick = e => {
        const bounds = line.getBoundingClientRect();
        const time = start + (e.clientX - bounds.left) / bounds.width * width();
        const index = e.target.dataset.index;
        pick(lane, index == null ? closest(lane, time) : Number(index));
      };
      line.onkeydown = e => {
        if (!['ArrowLeft', 'ArrowRight', 'Enter', ' '].includes(e.key)) return;
        e.preventDefault();
        const i = active === lane ? selected : closest(lane, start);
        pick(lane, i + (e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : 0), true);
      };
      plot.append(row);
    }
    updateEvent();
  }
  function selectTracks() {
    lanes = data.tracks.filter(t => filter.value === 'all' || (t.node == null
      ? filter.value === 'windows' || !t.resource.startsWith('window-')
      : String(t.node) === filter.value));
    const lane = lanes.find(t => t.resource === 'cpu' || t.resource === 'mcu_endpoint' ||
      t.resource.startsWith('window-')) ?? lanes[0];
    pick(lane, closest(lane, origin()));
  }
  prev.onclick = () => pick(active, selected - 1);
  next.onclick = () => pick(active, selected + 1);
  filter.onchange = selectTracks;
  zoom.onchange = () => {
    const e = active.events[selected];
    offset.max = duration - width();
    offset.disabled = zoom.value === '1';
    offset.value = Math.round((e.start_ns + e.end_ns - width()) / 2);
    draw();
  };
  offset.oninput = () => {
    selected = closest(active, origin() + width() / 2);
    draw();
  };
  offset.disabled = true;
  selectTracks();
  return board;
}

export function timeline(api, run, path) {
  const root = el('details', 'panel timeline');
  root.id = 'sim-timeline';
  const { kind, track_count, interval_count } = run.timeline;
  const caption = el('summary');
  caption.append(el('h2', '', kind === 'trace' ? '资源时间线' : '端点批次时间线'),
    el('span', '', `${track_count} 条轨道 · ${num(interval_count)} 个区间`));
  root.append(caption);
  let loaded = false;
  root.ontoggle = async () => {
    if (!root.open || loaded) return;
    loaded = true;
    const status = el('p', 'run-note', '正在读取时间区间…');
    root.append(status);
    try {
      const data = await api(path + '/timeline');
      if (!root.isConnected) return;
      if (data.id !== run.id || data.mode !== run.mode || data.sim_time_ns !== run.sim_time_ns ||
          data.repetition !== run.repetition || data.interval_count !== interval_count) throw new Error();
      status.replaceWith(explorer(data));
    } catch {
      status.textContent = '无法核实时间线，请重读摘要。';
    }
  };
  return root;
}
