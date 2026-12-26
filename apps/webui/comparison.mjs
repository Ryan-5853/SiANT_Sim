const name = { serial: '串行', pipeline: '流水线' };
const time = v => (v / 1e6).toFixed(3) + ' ms';
const bytes = v => (v / 1024).toLocaleString('en-US', { maximumFractionDigits: 2 }) + ' KiB';
const rate = v => (v * 100).toFixed(2) + '%';
const speed = v => v.toFixed(2) + '×';
const nodeTime = run => time(run.node_count * run.sim_time_ns);
const metrics = {
  sim_time_ns: ['虚拟耗时', time],
  speedup: ['相对加速比', speed],
  parallel_efficiency: ['并行效率', rate],
  cpu_utilization: ['平均 CPU 占用', rate],
  dma_utilization: ['平均 DMA 占用', rate],
  ddr_utilization: ['共享 DDR 占用', rate],
  ddr_wait_ns: ['DDR 累计等待', time],
  control_wait_ns: ['控制通道累计等待', time],
  window_occupancy_fraction: ['窗口占用', rate],
  max_axi_bytes: ['单节点 AXI 峰值', bytes],
  max_dtcm_bytes: ['单节点 DTCM 峰值', bytes],
};

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function selected(run, rows) {
  const pair = rows.filter(row => row.node_count === run.node_count);
  const panel = el('section', 'panel compare-cost');
  const title = el('h2', '', `${run.node_count} 节点 · 成本与占用`);
  const table = el('div', 'pair-table');
  function line(label, display) {
    const row = el('div', 'pair-line');
    row.append(el('span', '', label));
    for (const item of pair) row.append(el('b', item.id === run.id ? 'picked' : '', display(item)));
    table.append(row);
  }
  line('调度', r => name[r.schedule]);
  line('虚拟耗时', r => time(r.sim_time_ns));
  line('加速比', r => speed(r.speedup));
  line('并行效率', r => rate(r.parallel_efficiency));
  line('总节点时间', nodeTime);
  line('DDR 占用', r => rate(r.ddr_utilization));
  line('DDR 累计等待', r => time(r.ddr_wait_ns));
  line('窗口预算', r => bytes(r.window_budget_bytes));
  line('AXI 峰值', r => bytes(r.max_axi_bytes));
  line('DTCM 峰值', r => bytes(r.max_dtcm_bytes));
  panel.append(title, table);
  const change = (pair[1].sim_time_ns / pair[0].sim_time_ns - 1) * 100;
  const delta = change === 0 ? '流水线与串行耗时相同。' :
    `流水线比串行${change < 0 ? '少' : '多'}用 ${Math.abs(change).toFixed(2)}% 的虚拟时间。`;
  const note = el('p', 'pair-note', delta);
  if (pair[0].window_budget_bytes !== pair[1].window_budget_bytes) {
    note.classList.add('extra-windows');
    note.append(' 流水线占用 16 个窗口，串行占用 8 个，预算不同。');
  }
  panel.append(note);
  return panel;
}

function profile(data) {
  const card = el('section', 'panel compare-profile');
  const group = el('div');
  for (const [label, value] of [
    ['共享 DDR', data.ddr.bandwidth_Bps / 1e6 + ' MB/s'],
    ['共享控制通道', data.control.bandwidth_Bps / 1e6 + ' MB/s'],
    ['每节点数据口', data.data_per_node.bandwidth_Bps / 1e6 + ' MB/s'],
    ['每节点命令口', data.command_per_node.baud / 1e6 + ' Mbaud'],
  ]) {
    const cell = el('div');
    cell.append(el('span', '', label), el('b', '', value));
    group.append(cell);
  }
  card.append(group, el('p', 'run-note', '总节点时间为耗时乘以节点数。带宽为配置上限，功耗与货币成本未知。'));
  return card;
}

export function comparison(data, onSelect) {
  const panel = el('div', 'compare');
  const card = el('section', 'panel compare-chart');
  const heading = el('div', 'run-heading');
  const selector = el('select');
  selector.setAttribute('aria-label', '对比指标');
  for (const [key, [label]] of Object.entries(metrics)) selector.add(new Option(label, key));
  heading.append(el('h2', '', 'W8A8 · 八组对照'), selector);
  const caption = el('p', 'compare-caption', '4096 × 4096 · Full · 选择条形图中的实验查看详情');
  const chart = el('div', 'compare-plot');
  card.append(heading, caption, chart, el('p', 'run-note',
    '加速比以同一调度的单节点为基准。并行效率为加速比除以节点数。'));
  const aside = el('div');
  panel.append(card, aside, profile(data));
  let active = data.results.find(row => row.id === 'pipeline-4');
  const buttons = new Map();
  function choose(row) {
    active = row;
    for (const [id, button] of buttons) button.setAttribute('aria-pressed', String(active.id === id));
    aside.replaceChildren(selected(row, data.results));
    onSelect(row);
  }
  for (const n of [1, 2, 4, 8]) {
    const group = el('div', 'compare-group');
    group.append(el('strong', '', n + ' 节点'));
    for (const row of data.results.filter(r => r.node_count === n)) {
      const button = el('button', row.schedule);
      button.dataset.run = row.id;
      button.onclick = () => choose(row);
      const bar = el('progress');
      bar.setAttribute('aria-hidden', 'true');
      button.append(el('span', '', name[row.schedule]), bar, el('b'));
      buttons.set(row.id, button);
      group.append(button);
    }
    chart.append(group);
  }
  function draw() {
    const metric = selector.value;
    const [label, format] = metrics[metric];
    const max = Math.max(...data.results.map(row => row[metric]), format === rate ? 1 : 0);
    for (const row of data.results) {
      const button = buttons.get(row.id);
      const value = format(row[metric]);
      button.setAttribute('aria-label', `${row.node_count} 节点${name[row.schedule]}，${label} ${value}`);
      button.querySelector('b').textContent = value;
      const bar = button.querySelector('progress');
      bar.max = max || 1;
      bar.value = row[metric];
    }
  }
  selector.onchange = draw;
  draw();
  choose(active);
  return panel;
}
