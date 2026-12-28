import { comparison } from './comparison.mjs';
import { startupDetails, timeline } from './timeline.mjs';
import { modelPanels } from './model.mjs';
import { designChart } from './design.mjs';
import { calibration } from './calibration.mjs';
import { qwen } from './qwen.mjs';

const $ = selector => document.querySelector(selector);
const num = value => value == null ? '未知' : value.toLocaleString('en-US');
const unit = (value, suffix) => value == null ? '未知' : num(value) + ' ' + suffix;
const percent = value => value == null ? '未知' : (value * 100).toFixed(2) + '%';
const millis = value => value == null ? '未知' : (value / 1e6).toFixed(3) + ' ms';
const modeName = { timing: 'Timing', full: 'Full', functional: 'Functional' };
const scheduleName = { pipeline: '流水线调度', serial: '串行调度', 'row-sharded': '按行分片' };

function el(tag, cls, content) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (content != null) node.textContent = content;
  return node;
}

function field(label, value, note, cls) {
  const box = el('div', cls);
  box.append(el('span', null, label), el('b', null, value));
  if (note) box.append(el('small', null, note));
  return box;
}

function overview(r) {
  const panel = el('section', 'panel run-overview');
  const title = el('div', 'run-title');
  const policy = r.kind === 'model'
    ? { ...scheduleName, pipeline: '异步合帧', batched: '同步合帧', paired: '成对并行' } : scheduleName;
  const flags = [modeName[r.mode], r.precision?.toUpperCase(), policy[r.schedule], unit(r.node_count, '个虚拟节点')];
  if (r.kind === 'model' && r.windows_per_node != null) flags.push('每节点 ' + r.windows_per_node + ' 个窗口');
  if (r.rows != null && r.columns != null) flags.push(`${r.rows} × ${r.columns}`);
  const summary = el('div', 'run-meta');
  summary.append(el('h2', 'mono', r.id));
  if (r.workload !== r.id) summary.append(el('span', 'mono', r.workload));
  const success = r.status === 'OK';
  const badge = el('strong', success ? 'run-ok' : 'run-error', success ? '运行完成 · OK' : r.status);
  title.append(summary, badge);
  if (r.repetition != null) flags.push(`第 ${r.repetition} 次执行`);
  const meta = el('p', 'run-flags');
  for (const value of flags.filter(Boolean)) meta.append(el('span', '', value));
  panel.append(title, meta);
  if (!success) {
    const detail = r.startup ? startupDetails(r) : [r.failed_batch != null && '批次 ' + r.failed_batch,
      r.failed_index != null && '指令索引 ' + r.failed_index].filter(Boolean);
    panel.append(el('p', 'run-failure', '运行未成功，以下为已记录的数据。' + detail.join(' · ')));
  }
  const stats = el('div', 'run-stats');
  stats.append(field('虚拟耗时', millis(r.sim_time_ns), unit(r.sim_time_ns, 'ns'), 'run-clock'));
  if (r.mode === 'timing') {
    stats.append(field('Timing 模式', '仅时序', '未执行数值校验'));
  } else {
    const verified = r.numeric_checked && r.numeric_valid != null;
    const status = verified ? (r.numeric_valid ? '通过' : '未通过') : r.executed_numeric ? '未独立验证' :
      r.numeric_checked === false ? '未校验' : '未知';
    const note = r.executed_numeric && !verified && success ? '已执行数值运算' : modeName[r.mode] + ' 模式';
    stats.append(field(r.validation?.independent ? '独立参考校验' : '数值校验', status, note,
      verified ? (r.numeric_valid ? 'run-valid' : 'run-invalid') : null));
  }
  if (r.kind === 'model' && r.token_times_ns.length) {
    const replay = r.mode === 'timing';
    stats.append(field(replay ? '首个回放 token' : '首个 token · TTFT', millis(r.ttft_ns), unit(r.ttft_ns, 'ns')),
      field(replay ? '回放速率' : '生成速率', r.tokens_per_second == null ? '样本不足' :
        r.tokens_per_second.toFixed(2) + ' t/s', '按首末 token 间隔计算'));
  } else {
    stats.append(field('乘加次数', num(r.macs),
      r.macs_per_second == null ? '吞吐未知' : (r.macs_per_second / 1e6).toFixed(2) + ' MMAC/s'));
    stats.append(field('窗口占用率', percent(r.window_occupancy_fraction),
      r.window_count == null || r.window_bytes == null ? '窗口配置未知' :
        `${num(r.window_count)} × ${unit(r.window_bytes / 1024, 'KiB')}`));
  }
  panel.append(stats);
  return panel;
}

function meter(label, ratio, duration, cls) {
  const cell = el('div', 'run-meter ' + cls);
  const caption = el('div');
  caption.append(el('span', '', label), el('b', '', percent(ratio)));
  const track = el('div', 'run-track');
  if (ratio != null) {
    const bar = el('progress');
    bar.value = ratio;
    bar.max = 1;
    bar.setAttribute('aria-label', label + '占用率');
    track.append(bar);
  }
  cell.append(caption, track, el('small', '', millis(duration)));
  cell.title = unit(duration, 'ns');
  return cell;
}

function nodeLine(n) {
  const line = el('details', 'run-node');
  const row = el('summary');
  const name = el('div', 'run-name');
  const range = n.rows != null && n.first_row != null && n.rows > 0
    ? `行 ${n.first_row}–${n.first_row + n.rows - 1}` :
      n.gemv_calls != null ? 'GEMV × ' + num(n.gemv_calls) : '行范围未知';
  name.append(el('b', '', '节点 ' + n.node), el('small', '', range));
  const wait = field('等待 DMA', millis(n.wait_ns), null, 'run-wait');
  wait.title = unit(n.wait_ns, 'ns');
  const overlap = field('计算与 DMA 重叠', millis(n.overlap_ns), null, 'run-overlap');
  overlap.title = unit(n.overlap_ns, 'ns');
  const cue = el('span', 'run-expand', '详情');
  row.append(name, meter('CPU', n.cpu_utilization, n.cpu_busy_ns, 'cpu'),
    meter('DMA', n.dma_utilization, n.dma_busy_ns, 'dma'), wait, overlap, cue);
  const extra = el('div', 'run-extra');
  extra.append(field('乘加次数', num(n.macs)), field('指令数', num(n.instructions)),
    field('计算忙时', unit(n.compute_busy_ns, 'ns')), field('DMA 重叠占比', percent(n.overlap_fraction)),
    field('读取', unit(n.data_read_bytes, 'B')), field('写入', unit(n.data_write_bytes, 'B')),
    field('AXI 峰值', unit(n.peak_axi_bytes, 'B')), field('DTCM 峰值', unit(n.peak_dtcm_bytes, 'B')));
  if (n.uart_busy_ns != null) extra.append(field('UART 忙时', millis(n.uart_busy_ns)),
    field('DMA 排队', millis(n.dma_queue_ns)), field('最长 DMA', millis(n.longest_dma_ns)),
    field('结束时刻', millis(n.end_ns)));
  if (n.axi_valid_bytes != null || n.dtcm_valid_bytes != null) {
    extra.append(field('AXI 高水位', unit(n.axi_high_water_bytes, 'B')), field('AXI 有效', unit(n.axi_valid_bytes, 'B')),
      field('DTCM 高水位', unit(n.dtcm_high_water_bytes, 'B')), field('DTCM 有效', unit(n.dtcm_valid_bytes, 'B')));
  }
  if (n.longest_window_ns != null) extra.append(field('最长窗口', unit(n.longest_window_ns, 'ns')));
  if (n.axi_gap_bytes != null) extra.append(field('AXI 空隙', unit(n.axi_gap_bytes, 'B')));
  line.append(row, extra);
  return line;
}

function nodes(r) {
  const panel = el('section', 'panel run-nodes');
  panel.id = 'sim-nodes';
  const header = el('div', 'run-heading');
  header.append(el('h2', '', '节点占用与等待'), el('span', '', unit(r.node_count, '个虚拟节点')));
  panel.append(header);
  if (r.nodes.length) {
    for (let i = 0; i < r.node_count; i++) {
      panel.append(nodeLine(r.nodes.find(n => n.node === i) ?? { node: i }));
    }
    panel.append(el('p', 'run-note', '占用率按虚拟耗时计算。CPU 和 DMA 可并行，等待时间与 DMA 忙时可以重叠。'));
  } else {
    panel.append(el('p', 'run-note', '此报告未提供分节点统计。CPU、DMA 占用和等待时间未知。'));
  }
  return panel;
}

const causes = {
  cpu: 'CPU 运行', wait: '等待 DMA', dma: 'DMA 传输', frame_serial: '帧串行传输',
  ddr_contention: 'DDR 争用', port_busy: '端口忙', window_not_ready: '窗口未就绪',
  barrier: '同步等待', idle: '空闲',
};

function causePanel(run) {
  const root = el('section', 'panel run-causes');
  const head = el('div', 'run-heading');
  head.append(el('h2', '', '节点耗时主因'), el('span', '', '选择一行查看分项'));
  const tracks = el('div', 'cause-tracks');
  const detail = el('div', 'cause-detail');
  detail.setAttribute('aria-live', 'polite');
  const legend = el('div', 'cause-legend');
  root.append(head, tracks, detail, legend);
  function track(title, times) {
    const row = el('button', 'cause-track');
    const total = Object.values(times).reduce((n, v) => n + v, 0);
    const chart = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    chart.setAttribute('viewBox', '0 0 1000 20');
    chart.setAttribute('preserveAspectRatio', 'none');
    chart.setAttribute('aria-hidden', 'true');
    let start = 0;
    for (const key of Object.keys(causes)) {
      if (!times[key]) continue;
      const rect = document.createElementNS(chart.namespaceURI, 'rect');
      rect.classList.add('cause-' + key);
      rect.setAttribute('x', start * 1000 / total);
      rect.setAttribute('width', times[key] * 1000 / total);
      rect.setAttribute('height', 20);
      const info = document.createElementNS(chart.namespaceURI, 'title');
      info.textContent = causes[key] + ' · ' + unit(times[key], 'ns');
      rect.append(info);
      chart.append(rect);
      start += times[key];
    }
    const largest = Object.keys(causes).reduce((a, b) => times[a] >= times[b] ? a : b);
    const top = total ? causes[largest] + ' ' + percent(times[largest] / total) : '无耗时';
    row.append(el('strong', '', title), chart, el('span', '', top));
    row.onclick = () => {
      for (const button of tracks.children) button.setAttribute('aria-pressed', String(button === row));
      detail.textContent = title + ' · 合计 ' + unit(total, 'ns');
      const parts = Object.entries(causes).map(([key, label]) => {
        const line = el('div', 'cause-' + key);
        const share = times[key] / total;
        const ratio = share > 0 && share < 0.0001 ? '<0.01%' : percent(share);
        line.append(el('span', '', label), el('b', '', total ? ratio : '—'),
          el('small', '', unit(times[key], 'ns')));
        return line;
      });
      legend.replaceChildren(...parts);
    };
    tracks.append(row);
  }
  track('全体节点', run.primary_ns);
  for (const n of run.nodes) track('节点 ' + n.node, n.primary_ns);
  tracks.firstChild.click();
  root.append(el('p', 'run-note', '各主因互斥，合计为虚拟耗时 × 节点数。CPU 与 DMA 占用可重叠。Host 派发计入同步等待。'));
  return root;
}

function accountingPanel(r) {
  const panel = el('section', 'panel run-accounting');
  const title = el('div', 'run-heading');
  title.append(el('h2', '', '计算与 Host 派发'));
  const compute = el('div', 'run-extra');
  compute.append(field('有效乘加', num(r.effective_macs)), field('执行乘加', num(r.executed_macs)),
    field('有效吞吐', r.effective_macs_per_second == null ? '未知' :
      (r.effective_macs_per_second / 1e6).toFixed(3) + ' MMAC/s'),
    field('最长窗口', unit(r.longest_window_ns, 'ns')));
  if (r.kind !== 'model') {
    const multiple = n => n == null ? '未知' : n.toFixed(3) + ' ×';
    compute.append(field('读取权重', unit(r.weight_read_bytes, 'B')),
      field('去重后权重', unit(r.distinct_weight_bytes, 'B')),
      field('权重读取倍数', multiple(r.weight_read_factor)),
      field('CPU 忙时最大值 / 均值', multiple(r.cpu_busy_max_over_mean)));
  }
  panel.append(title, compute);
  const dispatch = el('div', 'run-extra dispatch');
  dispatch.append(field('单次派发设定', unit(r.dispatch_ns, 'ns')), field('派发开始', unit(r.host_dispatches, '次')),
    field('派发占用 · ' + percent(r.host_dispatch_utilization), unit(r.host_dispatch_busy_ns, 'ns')),
    field('累计排队', unit(r.host_dispatch_wait_ns, 'ns')));
  panel.append(dispatch, el('p', 'run-note', '开始次数含中途停止的派发。占用计至仿真终点，累计排队包含仍在等待的请求。实际发出的请求帧数见流量。'));
  return panel;
}

function resourcePanel(title, rows, note) {
  const panel = el('section', 'panel run-resources');
  panel.append(el('h2', '', title));
  for (const [label, value, second] of rows) {
    const line = el('div');
    line.append(el('span', '', label), el('b', '', value));
    if (second != null) line.append(el('b', '', second));
    panel.append(line);
  }
  panel.append(el('p', 'run-note', note));
  return panel;
}

function resources(r) {
  const group = el('div', 'run-bottom');
  group.id = 'sim-traffic';
  const bytes = amount => unit(amount, 'B');
  const traffic = resourcePanel('流量', [
    ['通道', '读取 / 请求', '写入 / 应答'],
    ['数据链路', bytes(r.data_read_bytes), bytes(r.data_write_bytes)],
    ['DDR', bytes(r.ddr_read_bytes), bytes(r.ddr_write_bytes)],
    ['帧字节', bytes(r.request_bytes), bytes(r.response_bytes)],
    ['帧数量', unit(r.request_frames, '帧'), unit(r.response_frames, '帧')],
  ], `MCU 命令共 ${bytes(r.command_bytes)} · 控制通道共 ${bytes(r.control_bytes)}`);
  const shared = resourcePanel('共享资源', [
    ['资源', '占用率', '等待时间'],
    ['DDR', percent(r.ddr_utilization), millis(r.ddr_wait_ns)],
    ['控制通道', percent(r.control_utilization), millis(r.control_wait_ns)],
  ], '未知表示报告未提供该项，零值保留原始含义。');
  const throughput = field('DDR 吞吐', r.ddr_Bps == null ? '未知' : (r.ddr_Bps / 1e6).toFixed(2) + ' MB/s');
  const instructions = field('总指令数', num(r.instructions));
  shared.lastElementChild.before(throughput, instructions);
  group.append(traffic, shared);
  return group;
}

const operators = {
  18: 'COPY', 19: 'FILL', 32: 'DOT', 33: 'GEMV', 34: 'GEMM', 35: 'ADD', 36: 'MUL', 37: 'SCALE',
  38: 'RMSNORM', 39: 'SOFTMAX', 40: 'SILU', 41: 'ROPE', 42: 'QUANTIZE', 43: 'DEQUANTIZE',
  44: 'ATT_STEP', 45: 'ATT_END', 46: 'UNPACK4',
};
function costPanel(profile, defaults, fit = false) {
  const rate = ppm => (ppm / 1000000).toLocaleString('en-US', { maximumFractionDigits: 6 });
  const label = row => operators[row.op] + ' · ' + row.fmt;
  const box = el('section', 'panel cost-panel');
  box.id = 'sim-cost';
  const title = el('div', 'run-heading');
  const source = profile.source === 'fitted' ? '外部拟合参数' : '外部合成参数';
  title.append(el('h2', '', 'CPU 周期模型'), el('span', '', source + ' · ' + (profile.id ?? profile.profile)));
  const stats = el('div', 'cost-stats');
  stats.append(field('自定义算子与格式', profile.ops.length + ' / ' + profile.combinations, '其余沿用合成基准'),
    field('指令派发', num(profile.dispatch_cycles), '周期 / 指令'),
    field('AXI 访问', rate(profile.axi_cycles_per_byte_ppm), '周期 / B'),
    field('DTCM 访问', rate(profile.dtcm_cycles_per_byte_ppm), '周期 / B'));
  box.append(title, stats);
  if (profile.ops.length) {
    const table = el('table', 'cost-table');
    const head = table.createTHead().insertRow();
    for (const name of ['算子 · fmt', '操作码', '算术倍率', '额外周期']) head.append(el('th', '', name));
    const body = table.createTBody();
    for (const row of profile.ops) {
      const line = body.insertRow();
      for (const value of [label(row), '0x' + row.op.toString(16).toUpperCase(), rate(row.scale_ppm) + ' ×',
        num(row.extra_cycles)]) line.insertCell().textContent = value;
    }
    const wrap = el('div', 'cost-scroll');
    wrap.append(table);
    box.append(wrap);
  }
  if (defaults.ops.length) {
    const details = el('details', 'cost-inherited');
    details.append(el('summary', '', '沿用合成基准 · ' + defaults.ops.length + ' 项'));
    const pairs = el('div');
    for (const row of defaults.ops) pairs.append(el('span', 'mono', label(row)));
    details.append(el('p', '', '算术倍率 ' + rate(defaults.scale_ppm) + ' ×，额外周期 ' + defaults.extra_cycles), pairs);
    box.append(details);
  }
  box.append(el('p', 'run-note', fit
    ? '按可配置的算子与格式统计覆盖范围。参数仅供检查，未写入仿真或设备配置。'
    : '按算子与格式统计配置覆盖范围，不表示调用次数。命令、数据、控制链路与 DDR 仍采用合成参数。所有时间均为仿真结果。'));
  return box;
}

function sourceLabel(data) {
  const fit = data?.kind === 'calibration';
  const experimental = data?.kind === 'qwen';
  const owner = experimental ? 'siant-qwen' : fit ? 'siant-fit' : 'siant-sim';
  $('#report-owner').textContent = owner;
  $('#report-foot').textContent = owner + ' · 只读报告';
  $('#source').textContent = fit ? '校准 · 只读' : '仿真 · 只读';
  $('#simulation-view h1').textContent = fit ? '成本校准' : '仿真结果';
  $('[data-scroll="simulation-view"]').textContent = fit ? '样本摘要' : '运行摘要';
  if (!data) {
    $('#simulation-view .page-heading p').textContent = '仿真归档 · 来源待核对';
    $('#side-source').textContent = 'siant-sim · 只读报告';
    return;
  }
  if (experimental) {
    $('#side-source').textContent = 'Qwen · 扩展实验';
    $('#simulation-view h1').textContent = 'Qwen 文本实验';
    $('#simulation-view .page-heading p').textContent = '离线功能验证 · 非板级实测';
    return;
  }
  if (fit) {
    const sample = data.observations_measured ? '实测输入样本' : '合成样本';
    $('#side-source').textContent = 'siant-fit · ' + sample;
    $('#simulation-view .page-heading p').textContent = sample + ' · 非整机实测';
    return;
  }
  const fitted = data.cost_profile?.source === 'fitted';
  $('#simulation-view .page-heading p').textContent = fitted
    ? 'CPU 拟合 · 链路合成 · 非硬件实测' : '合成参数 · 虚拟时钟 · 非硬件实测';
  $('#side-source').textContent = fitted ? 'siant-sim · CPU 拟合' : 'siant-sim · 合成参数';
}

function panels(api, run, path) {
  sourceLabel(run);
  const cards = [overview(run)];
  if (run.cost_profile) cards.push(costPanel(run.cost_profile, run.cost_defaults));
  if (run.kind === 'model') cards.push(...modelPanels(api, run, path));
  if (run.primary_ns) cards.push(causePanel(run));
  if (run.primary_ns || run.host_dispatches != null || run.effective_macs != null) cards.push(accountingPanel(run));
  if (run.timeline) cards.push(timeline(api, run, path));
  return [...cards, nodes(run), resources(run)];
}

function showRounds(report, data, api, current) {
  const panel = el('section', 'panel round-picker');
  const label = el('label', '', '选择执行轮次');
  const selector = el('select');
  const times = data.rounds.map(r => r.sim_time_ns).filter(Number.isFinite);
  const detail = el('div');
  detail.id = 'round-detail';
  for (const row of data.rounds) selector.add(new Option(
    `第 ${row.repetition} 次 · ${millis(row.sim_time_ns)} · ${row.status}`, row.repetition));
  selector.value = data.repetition;
  label.append(selector);
  const stats = [`共 ${data.rounds.length} 轮`];
  if (times.length) stats.push(`最短 ${unit(Math.min(...times), 'ns')}`, `最长 ${unit(Math.max(...times), 'ns')}`);
  panel.append(label, el('span', '', stats.join(' · ')));
  detail.append(...panels(api, data, '/simulation'));
  report.append(panel, detail);
  let revision = 0;
  selector.onchange = async () => {
    const request = ++revision;
    const path = '/simulation/rounds/' + selector.value;
    const alive = () => current() && detail.isConnected && request === revision;
    detail.replaceChildren(el('p', 'panel run-empty', '正在读取实验轮次…'));
    try {
      const run = await api(path);
      if (!alive()) return;
      const row = data.rounds[Number(selector.value) - 1];
      if (run.id !== data.id || run.mode !== data.mode || run.repetition !== row.repetition ||
          run.sim_time_ns !== row.sim_time_ns || run.status !== row.status) throw new Error();
      detail.replaceChildren(...panels(api, run, path));
    } catch {
      if (alive()) detail.replaceChildren(el('p', 'panel run-empty', '无法核实当前轮次，请重读摘要。'));
    }
  };
}

function showDesign(report, data, api, current) {
  const detail = el('div');
  detail.id = 'run-detail';
  let revision = 0;
  const chart = designChart(data, async row => {
    const request = ++revision;
    const path = '/simulation/runs/' + row.key;
    const alive = () => current() && detail.isConnected && request === revision;
    const label = el('h2', '', '选中实验 · ' + row.key);
    detail.replaceChildren(label, el('p', 'panel run-empty', '正在核对所选方案…'));
    try {
      const run = await api(path);
      if (!alive()) return;
      if (run.id !== row.key || run.design_key !== row.key || run.sim_time_ns !== row.sim_time_ns ||
          run.mode !== 'full' || run.numeric_valid !== true || !run.validation?.independent) throw new Error();
      const digest = el('details', 'panel design-digest');
      digest.append(el('summary', '', '批次摘要 · 仅索引记录'),
        el('p', 'mono', run.ledger_sha256),
        el('p', '', '网页仅读取汇总值，不复核原始批次文件。'));
      detail.replaceChildren(label, ...panels(api, run, path), digest);
    } catch {
      if (alive()) detail.replaceChildren(label, el('p', 'panel run-empty', '无法核实方案，请重读摘要。'));
    }
  });
  report.append(chart, detail);
}

function showComparison(report, data, api, current) {
  const detail = el('div');
  detail.id = 'run-detail';
  let revision = 0;
  const chart = comparison(data, async row => {
    const request = ++revision;
    const alive = () => current() && detail.isConnected && request === revision;
    for (const target of ['sim-nodes', 'sim-traffic']) {
      $(`[data-scroll="${target}"]`).hidden = !row.detail_available;
    }
    const label = el('h2', '', '选中实验 · ' + row.id);
    if (!row.detail_available) {
      detail.replaceChildren(label, el('p', 'panel run-empty',
        '只有对照摘要，未载入本次实验的详细报告。数值校验和分节点数据未知。'));
      return;
    }
    detail.replaceChildren(label, el('p', 'panel run-empty', '正在读取选中实验…'));
    try {
      const run = await api('/simulation/runs/' + row.id);
      if (!alive()) return;
      if (run.id !== row.id || run.sim_time_ns !== row.sim_time_ns) throw new Error();
      detail.replaceChildren(label, ...panels(api, run, '/simulation/runs/' + row.id));
    } catch {
      if (alive()) detail.replaceChildren(label,
        el('p', 'panel run-empty', '无法核实当前实验，请重读摘要。'));
    }
  });
  report.append(chart, detail);
}

let readRevision = 0;

export async function showSimulation(request, active) {
  const revision = ++readRevision;
  const current = () => revision === readRevision && active();
  const report = $('#simulation-report');
  const connection = $('#connection');
  const reload = $('#read-report');
  reload.disabled = true;
  connection.classList.remove('connected');
  connection.textContent = '读取中';
  $('#simulation-nav').hidden = true;
  report.replaceChildren();
  sourceLabel(null);
  try {
    const data = await request('/simulation');
    if (!current()) return;
    // IDs, virtual times and even interval counts can recur in unrelated runs.
    // Bind every lazy read to this index, including reads nested inside a run.
    const api = async path => {
      let result;
      try { result = await request(path); }
      catch (error) { if (error.code !== 'NO_RUN') throw error; }
      if (!current()) throw new Error();
      if (typeof data.service_id === 'string' && data.service_id && result?.service_id === data.service_id) return result;
      ++readRevision;
      const focused = report.contains(document.activeElement);
      sourceLabel(null);
      $('#simulation-nav').hidden = true;
      connection.classList.remove('connected');
      connection.textContent = '来源待核对';
      report.replaceChildren(el('p', 'panel run-empty', '无法确认详情与总览来自同一次载入，请重读摘要。'));
      if (focused) reload.focus();
      throw new Error();
    };
    sourceLabel(data);
    if (data.available) {
      $('[data-scroll="run-detail"]').hidden = !['comparison', 'design'].includes(data.kind);
      for (const target of ['sim-model', 'sim-steps']) {
        $(`[data-scroll="${target}"]`).hidden = !['model', 'design'].includes(data.kind);
      }
      const fit = data.kind === 'calibration';
      const experimental = data.kind === 'qwen';
      for (const target of ['sim-nodes', 'sim-traffic']) $(`[data-scroll="${target}"]`).hidden = fit || experimental;
      for (const target of ['qw-output', 'qw-storage', 'qw-ops']) {
        $(`[data-scroll="${target}"]`).hidden = !experimental;
      }
      for (const target of ['sim-errors', 'sim-fit-source']) $(`[data-scroll="${target}"]`).hidden = !fit;
      $('[data-scroll="sim-cost"]').hidden = !data.cost_profile;
      $('[data-scroll="sim-links"]').hidden = !fit || !Object.keys(data.links).length;
      if (experimental) report.append(qwen(data, { el, field, operators }));
      else if (fit) report.append(...calibration(data, { el, field, operators, costPanel }));
      else if (data.kind === 'design') showDesign(report, data, api, current);
      else if (data.kind === 'comparison') showComparison(report, data, api, current);
      else if (data.rounds) showRounds(report, data, api, current);
      else report.append(...panels(api, data, '/simulation'));
      $('#simulation-nav').hidden = false;
    } else {
      const empty = el('section', 'panel run-empty');
      empty.append(el('h2', '', '尚未载入仿真结果'),
        el('p', '', '请在启动管理服务时指定已有的 siant-sim 结果目录。'),
        el('code', '', 'node apps/manager/server.mjs --simulation <结果目录>'),
        el('p', '', '可载入单次运行、模型摘要、实验对照或成本校准目录。切换目录需重启服务。'));
      report.append(empty);
    }
    connection.classList.add('connected');
    connection.textContent = '读取成功';
  } catch {
    if (!current()) return;
    connection.textContent = '读取失败';
    report.replaceChildren(el('p', 'panel run-empty', '无法获取仿真摘要，请检查管理服务后重试。'));
  } finally {
    if (current()) reload.disabled = false;
  }
}
