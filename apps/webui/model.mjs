const phases = { prefill: '预填充', decode: '解码', forced: '固定前缀' };
const stops = {
  max_new_tokens: '达到输出上限', prefix_complete: '前缀结束', eos: '遇到 EOS',
  probe: '探测失败', reset: '复位失败', error: '运行中断',
};
const num = x => x == null ? '未知' : x.toLocaleString('en-US');
const bytes = x => x == null ? '未知' : num(x) + ' B';
const ms = x => x == null ? '未知' : (x / 1e6).toFixed(3) + ' ms';
const sci = x => x == null ? '未知' : x === 0 ? '0' : x.toExponential(3);
function el(tag, cls, text) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (text != null) item.textContent = text;
  return item;
}
function heading(title, note) {
  const head = el('div', 'run-heading');
  head.append(el('h2', '', title), el('span', '', note));
  return head;
}
function stat(label, value, hint = '') {
  const item = el('div', 'model-stat');
  item.append(el('span', '', label), el('b', '', value));
  if (hint) item.append(el('small', '', hint));
  return item;
}

function tokens(label, values) {
  const row = el('div', 'model-tokens');
  row.append(el('span', '', label));
  const list = el('div');
  const visible = values.length > 16 ? [...values.slice(0,8), '…', ...values.slice(-4)] : values;
  for (const id of visible) list.append(el('b', '', id));
  if (values.length > 16) list.append(el('span', '', '共 ' + values.length + ' 项'));
  if (!values.length) list.append(el('span', '', '无'));
  row.append(list);
  return row;
}

function inference(r) {
  const panel = el('section', 'panel model-info');
  const timing = r.mode === 'timing';
  const ids = timing ? r.replayed_ids : r.generated_ids;
  const model = r.model;
  const name = timing ? '时序回放' : r.stop_reason === 'prefix_complete' ? '固定前缀验证' : '模型推理';
  panel.id = 'sim-model';
  panel.append(heading(name, [model.layers + ' 层', model.heads + ' 个注意力头', model.kv_heads + ' 个 KV 头',
    '上下文 ' + num(model.context)].join(' · ')));
  if (model.model_id) {
    const identity = el('details', 'model-id');
    const variant = model.row_fit ? ' · W4 逐行拟合 v1' : model.channel_balance ? ' · 通道均衡 v1' : '';
    identity.append(el('summary', '', `${model.model_id} · ${num(r.batch_count)} 个批次${variant}`),
      el('p', 'mono', '模型修订 ' + model.revision),
      el('p', 'mono', '映像 SHA-256 ' + model.image_sha256),
      el('p', '', '映像 ' + bytes(model.image_bytes) + ' · DDR 已分配 ' + bytes(r.ddr_allocated_bytes)));
    if (model.channel_balance || model.row_fit) {
      const b = model.channel_balance ?? model.row_fit;
      const details = el('div', 'model-conversion');
      const title = model.row_fit ? 'W4 逐行裁剪与拟合' : '按 2 的幂缩放通道';
      details.append(el('strong', '', title + ' · ' + model.converter));
      if (model.row_fit) details.append(el('p', 'mono', model.quantization));
      details.append(el('p', '', '以下 SHA-256 来自归档清单。网页未读取权重、语料或缩放参数。'));
      if (r.validation?.independent) details.append(el('p', '',
        '独立参考与清单中的转换参数一致。数值校验仅覆盖当前量化映像。'));
      const parameters = model.row_fit ? ['拟合步长', b.steps_sha256] : ['缩放指数', b.powers_sha256];
      for (const [label, value] of [['校准语料', b.corpus_sha256], parameters,
        ['F32 源映像', b.source_f32_sha256]]) {
        const row = el('div', '');
        row.append(el('span', '', label), el('code', '', value));
        details.append(row);
      }
      identity.append(details);
    }
    panel.append(identity);
  }
  const stats = el('div', 'model-metrics');
  stats.append(stat('已提交位置', num(r.past) + ' / ' + num(model.context), stops[r.stop_reason]),
    stat('KV 读取', bytes(r.kv_read_bytes), '写入 ' + bytes(r.kv_write_bytes)),
    stat('KV 容量', bytes(r.kv_capacity_bytes), '每块 ' + num(r.kv_block) + ' 个位置'),
    stat('Host 读取', bytes(r.host_ddr_read_bytes), r.host_read_ns == null ? '' : num(r.host_read_ns) + ' ns'));
  panel.append(stats);
  const strip = el('div', 'model-strip');
  strip.append(tokens('输入 ID', r.input_ids));
  if (timing) strip.append(tokens('回放 ID', ids));
  else if (ids.length) strip.append(tokens('生成 ID', ids));
  if (!ids.length) strip.append(el('span', '', timing ? '无回放输出，未计吞吐。' : '无生成输出，未计吞吐。'));
  panel.append(strip);
  if (ids.length) {
    const output = el('details', 'model-output');
    const gaps = r.token_times_ns.slice(1).map((n, i) => n - r.token_times_ns[i]).sort((a, b) => a - b);
    const percentile = q => ms((q === .5 ? r.token_interval_median_ns : r.token_interval_p95_ns) ??
      gaps[Math.ceil(gaps.length * q) - 1]);
    const tail = gaps.length ? ` · 间隔 P50 ${percentile(.5)} · P95 ${percentile(.95)}` : '';
    output.append(el('summary', '', `${timing ? '回放' : '生成'} ${ids.length} 个 token${tail}`));
    const list = el('div');
    ids.forEach((id, i) => {
      const end = r.token_times_ns[i];
      const label = i ? '间隔 ' + ms(end - r.token_times_ns[i-1]) : '首个 token';
      list.append(stat(`#${i+1} · ID ${id}`, num(end) + ' ns', label));
    });
    output.append(list);
    panel.append(output);
  }
  if (r.weight_read_bytes != null || r.cpu_busy_max_over_mean != null) {
    const more = el('details', 'model-output');
    const rate = x => x == null ? '未知' : x.toFixed(3) + ' ×';
    more.append(el('summary', '', '权重流量与 CPU 负载'));
    const traffic = el('div');
    traffic.append(stat('读取权重', bytes(r.weight_read_bytes)),
      stat('权重去重后', bytes(r.distinct_weight_bytes)),
      stat('读取倍数', rate(r.weight_read_factor), '读取量 / 去重后大小'),
      stat('CPU 忙时比', rate(r.cpu_busy_max_over_mean), '最忙节点 / 节点均值'));
    more.append(traffic);
    if (r.submitted_batches != null) {
      more.firstChild.textContent = '调度开销、权重流量与 CPU 负载';
      traffic.append(stat('已提交批次', num(r.submitted_batches), '共 ' + num(r.batch_count) + ' 个批次'),
        stat('MCU 请求帧', num(r.mcu_request_frames), num(r.mcu_instructions) + ' 条指令'),
        stat('控制请求帧', num(r.control_request_frames), num(r.control_instructions) + ' 条指令'),
        stat('各节点累计重叠', ms(r.overlap_ns), '等待 DMA ' + ms(r.wait_ns)));
    }
    panel.append(more);
  }
  if (r.schedule === 'paired') {
    panel.append(el('p', 'run-note',
      `成对并行将 K / V、门控 / 上投影分别交给两组节点。每组 ${r.node_count / 2} 个节点，每节点两个窗口。`));
  }
  if (r.norm_policy) {
    const labels = { resident: '节点驻留', distributed: '分布驻留', stream: '流式读取' };
    const details = el('details', 'model-output');
    const stats = el('div');
    stats.append(stat('实际读取', bytes(r.norm_read_bytes)), stat('复用字节', bytes(r.norm_reused_bytes)),
      stat('每节点预留', bytes(r.norm_reserved_bytes_per_node)));
    details.append(el('summary', '', '归一化权重 · ' + labels[r.norm_policy]), stats);
    panel.append(details);
  }
  if (r.ledger) {
    const record = el('details', 'model-output batch-ledger');
    const state = r.frame_replayable ? '完整记录' : '仅摘要';
    record.append(el('summary', '', `批次记录 · ${state} · ${bytes(r.batches_bytes)}`),
      el('p', '', r.frame_replayable ? '仿真器标记可回放，网页未核验原始记录是否仍保留。' :
        '只保存计划批次的摘要，未保留可回放的原始帧。'),
      el('p', '', '按计划批次计算，不含启动探测。网页未读取日志正文。'),
      el('p', 'mono', 'SHA-256 ' + r.batches_sha256));
    panel.append(record);
  }
  const sample = r.host_sample_ns === 0 ? '采样成本设为 0' : '采样成本 ' + ms(r.host_sample_ns);
  panel.append(el('p', 'run-note',
    `从已加载的模型开始计时，含共享 DDR 和模拟 Host 读取，${sample}，不含分词。` +
    (timing ? '按预设 ID 回放，不推断新 token。' : '')));
  return panel;
}

function layerTable(step) {
  const table = el('table', 'model-layers');
  const row = table.createTHead().insertRow();
  for (const text of ['层', '数值校验', '最大绝对误差', '生产批次']) row.append(el('th', '', text));
  const body = table.createTBody();
  for (const layer of step.layers) {
    const line = body.insertRow();
    line.insertCell().textContent = layer.layer;
    line.insertCell().append(el('strong', layer.valid ? 'run-ok' : 'run-error', layer.valid ? '通过' : '未通过'));
    line.insertCell().textContent = sci(layer.max_abs_error);
    line.insertCell().textContent = num(layer.producer_batch);
  }
  return table;
}

function referenceDetails(step) {
  const area = el('div', 'reference-details');
  const ref = step.reference;
  if (ref) {
    area.append(el('p', 'position-error',
      `${num(ref.elements)} 项 · binary32 不同 ${num(ref.differing_binary32)} 项 · 位置校验${ref.numeric_valid ? '通过' : '未通过'}`));
    if (ref.greedy && ref.reference_greedy) area.append(el('p', 'position-error',
      `最高分 ID ${ref.greedy.id} · 参考 ID ${ref.reference_greedy.id} · 前两项分差 ${sci(ref.greedy.margin)}`));
    const errors = el('div', 'reference-errors');
    for (const [key, value] of Object.entries(ref.max_abs_by_field)) errors.append(stat(key, sci(value)));
    area.append(el('p', 'position-error', '各字段最大绝对误差'), errors);
  } else area.append(el('p', 'position-skip', step.layers.length ?
    '此位置无独立参考记录，以下仅列出每层结果的生产批次。' : '此位置未提供逐层校验。'));
  if (step.batches_sha256) {
    const record = el('details', 'reference-batches position-ledger');
    record.append(el('summary', '', `计划批次 ${num(step.first_batch)}–${num(step.last_batch)} · ${bytes(step.batches_bytes)}`),
      el('p', 'mono', 'SHA-256 ' + step.batches_sha256));
    area.append(record);
  }
  if (step.layers.length) {
    const production = el('details', 'reference-batches');
    production.append(el('summary', '', `逐层生产批次 · ${step.layers.length} 层`));
    const grid = el('div', 'reference-grid');
    for (const item of step.layers) grid.append(stat('层 ' + item.layer, '#' + num(item.producer_batch)));
    production.append(grid);
    area.append(production);
  }
  return area;
}

function mismatchText(m) {
  return [
    ['位置', m.position], ['层', m.layer], ['字段', m.field], ['索引', m.index], ['头', m.head],
    ['期望', m.expected], ['实际', m.actual], ['绝对误差', m.absolute_error], ['生产批次', m.producer_batch],
  ].filter(([, value]) => value != null).map(([key, value]) => key + ' ' + value).join(' · ');
}

function contextNavigation(index, go) {
  const section = el('div', 'context-nav');
  const { page_size: size, page_mean_ns: means, count, peak_position: peak } = index;
  const low = Math.min(...means), high = Math.max(...means);
  const strip = el('div', 'context-trend');
  const legend = el('div');
  legend.append(el('strong', '', '各页平均耗时'), el('span', 'mono', ms(low) + ' – ' + ms(high)));
  const svg = tag => document.createElementNS('http://www.w3.org/2000/svg', tag);
  const graph = svg('svg');
  graph.setAttribute('viewBox', '0 0 640 52');
  graph.setAttribute('preserveAspectRatio', 'none');
  graph.setAttribute('aria-hidden', 'true');
  const x = i => (i + .5) * 640 / means.length;
  const y = i => high === low ? 26 : 46 - (means[i] - low) * 40 / (high - low);
  const line = svg('polyline');
  line.setAttribute('points', means.map((_, i) => [x(i),y(i)].join(',')).join(' '));
  const highlight = svg('rect');
  highlight.setAttribute('width', 640 / means.length);
  highlight.setAttribute('height', 52);
  graph.append(highlight, line);
  strip.append(legend, graph);
  const controls = el('div', 'context-controls');
  const previous = el('button', 'button', '上一页');
  const next = el('button', 'button', '下一页');
  const choices = el('select');
  choices.setAttribute('aria-label', '位置范围');
  means.forEach((avg, i) => {
    const start = i * size;
    const option = new Option('位置 ' + start + '–' + (Math.min(count, start + size) - 1), String(i));
    option.title = '平均耗时 ' + ms(avg);
    choices.append(option);
  });
  const jump = el('button', 'text', '最慢位置 ' + peak + ' · ' + ms(index.peak_ns));
  previous.onclick = () => go(Number(choices.value) - 1);
  next.onclick = () => go(Number(choices.value) + 1);
  choices.onchange = () => go(Number(choices.value));
  jump.onclick = () => go(Math.floor(peak / size), peak);
  controls.append(previous, choices, next, jump);
  section.append(strip, controls);
  return {
    section, update(page, busy = false) {
      choices.value = String(page);
      choices.disabled = jump.disabled = busy;
      previous.disabled = busy || page === 0;
      next.disabled = busy || page === means.length - 1;
      highlight.setAttribute('x', x(page) - 320 / means.length);
    },
  };
}

function positions(api, run, path) {
  const root = el('section', 'panel model-steps');
  const review = run.validation, index = run.position_index;
  const count = index?.count ?? run.positions.length;
  const first = review.first_mismatch;
  root.id = 'sim-steps';
  root.append(heading('位置耗时', count + ' 个输入位置 · 按虚拟时钟比较'));
  if (!count) {
    root.append(el('p', 'run-note', '没有可用的位置记录。'));
    return root;
  }
  if (first) root.append(el('p', 'run-failure', '首个差异 · ' + mismatchText(first)));
  const nav = index ? contextNavigation(index, go) : null;
  if (nav) root.append(nav.section);
  const body = el('div', 'model-split');
  const plot = el('div', 'position-chart');
  const detail = el('div', 'position-detail');
  detail.setAttribute('aria-live', 'polite');
  body.append(plot, detail);
  root.append(body);
  const length = p => p.end_ns - p.start_ns;
  const max = Math.max(1, index?.peak_ns ?? Math.max(...run.positions.map(length)));
  let revision = 0;

  async function select(p) {
    const id = ++revision;
    for (const button of plot.children) button.setAttribute('aria-pressed', String(button.dataset.position === String(p.position)));
    const title = el('div', 'position-title');
    title.append(el('h3', '', `位置 ${p.position} · ID ${p.input_id}`),
      el('span', '', p.past_after <= p.position ? '未提交' : '提交后长度 ' + p.past_after));
    const host = p.host_start_ns == null ? '未知' : num(p.end_ns - p.host_start_ns) + ' ns';
    const timing = el('p', 'position-range', `${num(p.start_ns)} – ${num(p.end_ns)} ns · Host 读取 ${host}`);
    const layers = el('div', 'layer-area');
    detail.replaceChildren(title, timing, layers);
    if (!run.numeric_checked && !run.executed_numeric && !run.ledger) {
      layers.append(el('p', 'position-skip', run.mode === 'timing' ? '仅记录时序，未执行逐层校验。' : '本次运行未提供逐层校验。'));
      return;
    }
    layers.append(el('p', 'position-skip', '正在读取所选位置…'));
    try {
      const step = await api(path + '/validation/' + p.position);
      if (id !== revision || !detail.isConnected) return;
      if (step.read_id !== run.read_id || step.id !== run.id || step.repetition !== run.repetition ||
          !Object.entries(p).every(([key, value]) => value === step[key])) throw new Error();
      if (run.executed_numeric || run.ledger) {
        layers.replaceChildren(referenceDetails(step));
        return;
      }
      layers.replaceChildren(step.layers.length ? layerTable(step) :
        el('p', 'position-skip', '此位置无已记录的层。'));
      layers.append(el('p', 'position-error', '位置最大绝对误差 ' + sci(p.max_abs_error)));
    } catch {
      if (id === revision && detail.isConnected) layers.replaceChildren(
        el('p', 'run-failure', '无法核对层数据，请重新选择位置。'));
    }
  }

  function reveal() {
    const active = plot.querySelector('[aria-pressed=true]');
    if (active) plot.scrollTop = active.offsetTop - 47;
  }
  if (index) new ResizeObserver(reveal).observe(plot);

  function show(page, positions, selected) {
    nav?.update(page);
    plot.replaceChildren();
    for (const p of positions) {
      const button = el('button', p.phase);
      button.dataset.position = String(p.position);
      const bar = el('progress');
      bar.max = max;
      bar.value = length(p);
      bar.setAttribute('aria-hidden', 'true');
      button.append(el('b', '', p.position), el('span', '', phases[p.phase]), bar, el('b', '', ms(length(p))));
      button.title = `输入 ID ${p.input_id} · ${num(length(p))} ns`;
      button.onclick = () => select(p);
      plot.append(button);
    }
    select(positions.find(p => p.position === selected) ?? positions[0]);
    requestAnimationFrame(reveal);
  }

  async function go(page, selected) {
    if (page === index.initial) return show(page, run.positions, selected);
    const id = ++revision;
    nav.update(page, true);
    plot.replaceChildren(el('p', 'position-skip', '正在读取位置耗时…'));
    detail.replaceChildren();
    try {
      const data = await api(path + '/positions/' + page);
      if (id !== revision || !detail.isConnected) return;
      const start = page * index.page_size;
      if (data.read_id !== run.read_id || data.id !== run.id || data.repetition !== run.repetition ||
          data.page !== page || data.positions.length !== Math.min(index.page_size, count - start) ||
          data.positions.some((p, i) => p.position !== start + i || p.input_id !== run.input_ids[p.position])) {
        throw new Error();
      }
      show(page, data.positions, selected);
    } catch {
      if (id !== revision || !detail.isConnected) return;
      nav.update(page);
      const retry = el('button', 'text context-retry', '重试');
      retry.onclick = () => go(page, selected);
      plot.replaceChildren(el('p', 'run-failure', '无法核对本页数据，请重试或重读摘要。'), retry);
    }
  }

  show(index?.initial ?? 0, run.positions, first?.position);
  if (review.independent) root.append(el('p', 'run-note',
    `独立参考已核对三份摘要 · 已比较 ${review.positions_checked} / ${count} 个位置 · ${num(review.elements)} 项 · binary32 不同 ${num(review.differing_binary32)} 项。误差按位置和字段汇总。`));
  if (review.numeric_checked) root.append(el('p', 'run-note',
    `参考 ${review.reference} · 全局最大绝对误差 ${sci(review.max_abs_error)} · atol ${sci(review.atol)} · rtol ${sci(review.rtol)}`));
  return root;
}

export function modelPanels(api, run, path) {
  return [inference(run), positions(api, run, path)];
}
