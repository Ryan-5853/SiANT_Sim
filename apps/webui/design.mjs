const groups = {
  scale: '节点扩展', schedule: '调度策略', window: '窗口配置', transport: '链路带宽', tile: '分块',
  precision: '量化格式', residency: '权重驻留', clock: '主频', combined: '组合参数',
};
const schedules = { 'row-sharded': '按行分片', serial: '串行', pipeline: '异步合帧', batched: '同步合帧', paired: '成对并行' };
const num = n => n.toLocaleString('en-US');
const seconds = n => (n / 1e9).toFixed(3) + ' s';
const percent = n => (100 * n).toFixed(1) + '%';
const times = n => n.toFixed(3) + '×';
const rate = n => n.toFixed(3) + ' t/s';
const units = (n, suffix) => n == null ? '未知' : num(n) + ' ' + suffix;
const metrics = {
  speedup: ['总耗时加速比', times], tokens_per_second: ['生成速率', rate], ttft_ns: ['首个 token 时间', seconds, true],
  sim_time_ns: ['虚拟耗时', seconds, true], batch_count: ['批次数', num, true],
  cpu_utilization: ['平均 CPU 占用', percent], dma_utilization: ['平均 DMA 占用', percent],
  ddr_utilization: ['DDR 占用', percent], control_utilization: ['控制通道占用', percent],
  window_occupancy_fraction: ['窗口占用', percent], max_axi_bytes: ['AXI 峰值', n => units(n, 'B'), true],
  max_dtcm_bytes: ['DTCM 峰值', n => units(n, 'B'), true],
};

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function picker(label, choices) {
  const select = el('select');
  select.setAttribute('aria-label', label);
  for (const [key, text] of choices) select.add(new Option(text, key));
  return select;
}

function parameters(row) {
  const hw = row.params;
  return [
    ['计算节点', num(row.node_count)], ['格式', row.precision.toUpperCase()],
    ['调度', schedules[row.schedule]], ['每节点窗口', num(row.windows_per_node)],
    ['窗口总数', num(row.window_count)], ['单窗口大小', units(row.window_bytes / 1024, 'KiB')],
    ['分块行数', num(row.tile_rows)], ['KV 分块', num(row.kv_block)],
    ['归一化策略', hw.norm_policy], ['时钟假设', units(hw.clock_hz / 1e6, 'MHz')],
    ['命令口假设', units(hw.baud / 1e6, 'Mbaud')], ['节点数据口', units(hw.data_Bps / 1e6, 'MB/s')],
    ['共享 DDR', units(hw.ddr_Bps / 1e6, 'MB/s')], ['控制口', units(hw.control_Bps / 1e6, 'MB/s')],
  ];
}

function selected(row, baseline) {
  const wrap = el('div', 'design-selected');
  const head = el('div', 'run-heading');
  head.append(el('h2', '', '方案对比'), el('span', '', '基线 ' + baseline.key));
  const name = el('div', 'design-name');
  name.append(el('b', 'mono', row.key), el('span', '', groups[row.group]));
  const stats = el('div', 'design-stats');
  for (const [label, value, hint] of [
    ['总耗时加速比', times(row.speedup), '基线耗时 / 当前耗时'],
    ['生成速率', rate(row.tokens_per_second), '基线 ' + rate(baseline.tokens_per_second)],
  ]) {
    const group = el('div');
    group.append(el('span', '', label), el('b', '', value), el('small', '', hint));
    stats.append(group);
  }
  const table = el('table', 'design-table');
  const header = table.createTHead().insertRow();
  for (const label of ['指标', '基线', '当前']) header.append(el('th', '', label));
  const body = table.createTBody();
  for (const key of ['sim_time_ns', 'ttft_ns', 'batch_count', 'cpu_utilization', 'dma_utilization',
    'ddr_utilization', 'window_occupancy_fraction']) {
    const [label, format] = metrics[key];
    const line = body.insertRow();
    line.insertCell().textContent = label;
    for (const r of [baseline, row]) line.insertCell().textContent = format(r[key]);
  }
  const expected = parameters(baseline);
  const actual = parameters(row);
  const changes = actual.filter(([, value], i) => expected[i][1] !== value);
  const box = el('details', 'design-changes');
  box.append(el('summary', '', '参数差异 · ' + changes.length + ' 项'));
  const grid = el('div');
  actual.forEach(([key, value], i) => {
    const initial = expected[i][1];
    const line = el('div');
    line.append(el('span', '', key), el('b', initial !== value ? 'changed' : '',
      initial !== value ? initial + ' → ' + value : value));
    grid.append(line);
  });
  box.append(grid);
  const ids = el('div', 'design-ids' + (row.same_output ? '' : ' different'));
  ids.append(el('b', '', row.same_output ? '生成 ID 与基线一致' : '生成 ID 与基线不同'),
    el('p', 'mono', row.generated_ids.join(' · ')));
  if (!row.same_output) ids.append(el('p', '', '基线 ' + baseline.generated_ids.join(' · ')));
  wrap.append(head, name, stats, table, box, ids);
  return wrap;
}

export function designChart(data, pick) {
  const root = el('section', 'design');
  const chart = el('div', 'panel design-chart');
  const panel = el('div', 'panel');
  root.append(chart, panel);
  const rows = data.results;
  const baseline = rows.find(row => row.key === data.baseline);
  const head = el('div', 'run-heading');
  head.append(el('h2', '', '解码方案比较'), el('span', '', `${rows.length} 个方案 · Full · 均有独立参考`));
  const options = Object.entries(groups).filter(([key]) => rows.some(r => r.group === key));
  const group = picker('方案分组', [['all', '全部分组'], ...options]);
  const metric = picker('比较指标', Object.entries(metrics).map(([key, [label]]) => [key, label]));
  const controls = el('div', 'design-tools');
  controls.append(group, metric);
  const list = el('div', 'design-list');
  list.setAttribute('aria-label', '按指标排列的解码方案');
  const count = el('p', 'design-count');
  const note = el('p', 'run-note', `SmolLM2-135M · 固定 ${data.prompt_ids.length} 个输入 ID，贪心生成 ${data.max_new_tokens} 个 token。` +
    '主频与带宽仅为仿真假设，未经实板确认。校验按各自格式执行，不衡量生成质量。');
  chart.append(head, controls, count, list, note);
  let current = rows.reduce((a, b) => a.speedup >= b.speedup ? a : b);
  function choose(row, reveal) {
    current = row;
    for (const button of list.children) {
      const active = button.dataset.key === row.key;
      button.setAttribute('aria-pressed', String(active));
      if (active && reveal) {
        // Align with a complete row, even when the selected metric reorders the list.
        list.scrollTop = button.previousElementSibling?.offsetTop ?? 0;
      }
    }
    panel.replaceChildren(selected(row, baseline));
    pick(row);
  }

  function render() {
    const key = metric.value;
    const [, format, reverse] = metrics[key];
    const filtered = rows.filter(row => group.value === 'all' || row.group === group.value);
    filtered.sort((a, b) => (a[key] - b[key]) * (reverse ? 1 : -1) || a.key.localeCompare(b.key));
    const max = Math.max(...filtered.map(row => row[key]), 1e-12);
    count.textContent = `${filtered.length} 个方案 · 从${reverse ? '低到高' : '高到低'}排列 · 点击查看详情`;
    list.replaceChildren(...filtered.map(row => {
      const button = el('button');
      button.dataset.key = row.key;
      const bar = el('progress');
      bar.max = max;
      bar.value = row[key];
      bar.setAttribute('aria-hidden', 'true');
      const caption = el('div');
      const labels = el('small', 'design-label');
      for (const item of [row.precision.toUpperCase(), row.node_count + ' 节点',
        schedules[row.schedule], row.windows_per_node + ' 窗']) labels.append(el('span', '', item));
      caption.append(el('b', 'mono', row.key), labels);
      button.append(caption, bar, el('strong', '', format(row[key])));
      button.onclick = () => choose(row, false);
      if (row === baseline) button.classList.add('design-base');
      return button;
    }));
    choose(filtered.includes(current) ? current : filtered[0], true);
  }

  metric.onchange = group.onchange = render;
  render();
  return root;
}
