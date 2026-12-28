import { reviewTarget, reviewLink } from './host-view.mjs';
import { openBoot } from './boot-review.mjs';

const $ = id => document.getElementById(id);
const fmt = n => n.toLocaleString('en-US');
const labels = { canonical: 'SmolLM2 基础', balanced: 'SmolLM2 通道均衡', fitted: 'SmolLM2 逐行拟合',
  'tiny-dense': 'Tiny Dense', 'tiny-zero': 'Tiny Zero' };
const names = ['流水', '配对'];
const paths = { direct: '直连', rx0: '原生 RX0', rx2: '原生 RX2', 'hal-rx0': 'HAL RX0', 'hal-rx2': 'HAL RX2' };
const modes = { short: '短程生成', long: '长程生成', attention: '注意力抽查' };
const model = row => labels[row.key.slice(0, row.key.lastIndexOf('-'))] + ' · ' + row.precision.toUpperCase();
const batchLabel = mode => mode === 'attention' ? 'M7 工作帧' : '工作批次';

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}
function button(text, click, cls) {
  const node = el('button', cls, text);
  node.onclick = click;
  return node;
}
function digest(container, label, value) {
  container.append(el('small', '', label), el('code', '', value));
}
function table(titles, rows, cls = '') {
  const table = el('table', cls);
  const head = table.createTHead().insertRow();
  for (const title of titles) head.append(el('th', '', title));
  const body = table.createTBody();
  for (const [title, ...values] of rows) {
    const row = body.insertRow();
    row.append(el('th', '', title));
    for (const v of values) row.insertCell().textContent = v;
  }
  return table;
}
function score(hex) {
  const bytes = Uint8Array.from(hex.match(/../g), v => parseInt(v, 16));
  return new DataView(bytes.buffer).getFloat32(0, true);
}
function delta(a, b) {
  return a === b ? '相同' : (b > a ? '+' : '−') + (Math.abs(a - b) / a * 100).toFixed(2) + '%';
}

function comparison(mode, data) {
  const group = el('section', 'panel fb-card');
  group.id = 'feedback-stats';
  const att = mode === 'attention';
  const heading = el('div', 'fb-line');
  heading.append(el('h2', '', mode === 'long' ? '宿主 C 调度对照' : '调度对照'), el('b', 'fb-agree', '两种调度读回一致'));
  group.tabIndex = -1;
  group.append(heading, el('div', 'fb-bars'));
  const fields = [
    [batchLabel(mode), att ? 'work_frames' : 'workload_batches'], ['应答帧', 'mcu_frames'],
    ['DMA 分段', 'dma_segments'], ['DMA 提交', 'dma_commits'], ['读入 B', 'load_bytes'],
    ['写回 B', 'store_bytes'], [mode === 'long' ? '模拟接收 B' : '串口接收 B', 'received'],
  ];
  const rows = fields.map(([label, key]) => {
    const [a, b] = data.schedules.map(row => row[key]);
    return [label, fmt(a), fmt(b), delta(a, b)];
  });
  group.append(table(['全程合计', ...names, '相对流水'], rows, 'fb-metrics'));
  const note = att ? '每路各跑 9 个位置，RX0 和 RX2 的计数一致。工作帧只计 M7，节点 3 仅参加初始化。' :
    '工作批次包含计算和交换控制。' + (mode === 'short' ? '五条路径按一次计算。' : '两种调度都使用流式归一化参数。');
  group.append(el('p', 'fb-footnote', note + '应答包含 8 帧初始化。批次数的变化不能换算为实板提速。'));
  return group;
}

function drawBars(group, mode, data, i) {
  const bars = group.querySelector('.fb-bars');
  const values = data.schedules.map(r => mode === 'attention' ? r.samples[i].work_frames : r.batches[i]);
  const [a, b] = values;
  const position = mode === 'attention' ? data.samples[i].position : i;
  const title = el('div', 'fb-line');
  title.append(el('span', '', '位置 ' + position + ' · ' + batchLabel(mode)),
    el('b', '', '配对 ' + delta(a, b)));
  bars.replaceChildren(title);
  values.forEach((v, j) => {
    const row = el('div', 'fb-bar');
    const chart = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    chart.setAttribute('aria-hidden', 'true');
    const fill = document.createElementNS(chart.namespaceURI, 'rect');
    fill.setAttribute('width', v / Math.max(...values) * 100 + '%');
    fill.setAttribute('height', '100%');
    fill.setAttribute('rx', '3');
    chart.append(fill);
    row.append(el('span', '', names[j]), chart, el('strong', 'mono', fmt(v)));
    bars.append(row);
  });
}

function decoder(slot, run, i) {
  const step = run.steps[i], next = run.steps[i + 1];
  const prompt = run.positions - run.generated_ids.length + 1;
  const reading = i < prompt - 1;
  const label = reading ? '读取提示' : '第 ' + (i - prompt + 2) + ' 个输出';
  const note = reading ? '提示尚未读完。首选仅供核对，下一步读取提示 ID ' + next.input_id + '。' :
    next ? '回送 ID ' + next.input_id + '，作为位置 ' + (i + 1) + ' 的输入。' :
    (run.stop_reason === 'eos' ? '遇到 EOS 结束标记。' : '达到上限，未遇到 EOS。') + '末词元直接返回，不再回送。';
  const flow = el('div', 'fb-flow');
  for (const [name, value] of [[i < prompt ? '提示输入 ID' : '回送输入 ID', step.input_id],
    [reading ? '首选 ID' : '选中输出 ID', step.top1]]) {
    const field = el('div');
    field.append(el('small', '', name), el('strong', 'mono', value));
    if (flow.childElementCount) flow.append(el('span', '', '→'));
    flow.append(field);
  }
  const a = score(step.top1_f32le), b = score(step.top2_f32le);
  const details = el('details', 'fb-hash');
  details.append(el('summary', '', '查看本位置的 SHA-256'));
  digest(details, '状态与输出', step.sha256);
  digest(details, '全部 ' + fmt(run.vocab) + ' 项 logits', step.logits_sha256);
  slot.replaceChildren(el('strong', 'fb-position', '位置 ' + i + ' · ' + label), flow, el('p', '', note),
    table(['候选', 'ID', '原始分数', 'F32 小端'], [
      ['首位', step.top1, a.toPrecision(9), step.top1_f32le],
      ['次位', step.top2, b.toPrecision(9), step.top2_f32le],
    ]), el('p', 'fb-footnote', '分差 ' + (a === b ? '0' : (a - b).toPrecision(6)) + '，同分取较小 ID。'), details);
}

// Attention is a separate subplan. Never infer a decoded token or interpolate
// an unobserved position from its nine sparse samples.
function attention(slot, run, i, state) {
  const sample = run.samples[i];
  const point = run.schedules[0].samples[i];
  const label = el('label', 'fb-line', '逐层读回 · SHA-256');
  const layers = el('select');
  layers.id = 'feedback-layer';
  sample.layers.forEach((_, n) => layers.add(new Option('层 ' + n, n)));
  layers.value = state.layer;
  label.append(layers);
  const hash = el('code');
  layers.onchange = () => {
    state.layer = Number(layers.value);
    hash.textContent = sample.layers[state.layer];
  };
  layers.onchange();
  const tiles = el('div', 'fb-tiles'), count = el('div', 'fb-counts');
  for (const [name, value] of [['读入 B', point.read_bytes], ['DMA 分段', point.dma_segments], ['输出 F32', run.ordered_elements / run.samples.length]]) {
    const cell = el('div');
    cell.append(el('small', '', name), el('b', 'mono', fmt(value)));
    count.append(cell);
  }
  for (const rows of point.blocks) tiles.append(el('b', 'mono', rows + ' 行'));
  slot.replaceChildren(el('strong', 'fb-position', '位置 ' + sample.position + ' · ' + sample.keys + ' 个键'),
    tiles, el('p', '', '30 层 × 9 个查询头 × 64 通道。四条路径逐层读回，与有序 F32 参考逐字节一致。'),
    el('p', 'fb-footnote', '当前位置 · 每路计数'), count, label, hash,
    el('p', 'fb-footnote', '此位置与稠密 F64 的最大绝对差为 ' +
      sample.dense_f64_max_abs.toPrecision(5) + '，仅用于分析舍入。'));
}

// An independent restoration never proves continuity with its neighbour.
// Each boundary test must be witnessed by a single run of this exact route.
function edges(segments, first) {
  const joined = segments.some(row => row.first <= first && row.last > first);
  const left = segments.some(row => row.last === first);
  const right = segments.some(row => row.first === first + 1);
  if (joined) return left && right ? '同段及分段' : '同一段';
  return left && right ? '分属两段' : left ? '仅 ' + first : right ? '仅 ' + (first + 1) : '无独立段';
}

const mmioModes = new Map([
  ['hooks', '常规访问钩子'], ['pages', '外设页模拟'], ['audit', '访问钩子并记录外设轨迹'],
]);

function routeDetails(label, rows, go, archive, run) {
  const reports = el('details', 'fb-hash'), selector = el('select'), info = el('div');
  const tag = el('summary', '', '记录范围与摘要 · ' + rows.length + ' 条');
  tag.setAttribute('aria-label', label + ' · ' + tag.textContent);
  const filter = el('label', 'fb-hal-filter'), only = el('input'), caption = el('span');
  only.type = 'checkbox';
  only.checked = true;
  filter.append(only, caption);
  selector.setAttribute('aria-label', label + ' · 记录范围');
  const notice = el('p', 'fb-caution');
  notice.setAttribute('role', 'status');
  reports.append(tag, filter, selector, notice, info);
  let position, selected, manual = false, visible = [];
  if (run && reviewTarget(archive)?.tag === run.tag) {
    selected = rows.find(r => r.kind === 'continuous');
    reports.open = manual = true;
  }
  const contains = r => r.first <= position && position <= r.last;

  function render() {
    const row = visible[selector.selectedIndex];
    selected = row;
    info.replaceChildren();
    notice.hidden = !!row && contains(row);
    notice.textContent = notice.hidden ? '' : row ? '这条记录不含位置 ' + position + '。' :
      '本路在位置 ' + position + ' 无记录。取消筛选可查看其他位置。';
    if (!row) return;
    const controls = el('div', 'fb-links');
    controls.append(button('定位 ' + row.first, () => go(row.first), 'text'));
    if (row.first !== row.last) controls.append(button('定位 ' + row.last, () => go(row.last), 'text'));
    const counts = el('p', 'fb-hal-summary');
    counts.append(el('span', '', '生成批次 ' + fmt(row.workload_batches)),
      el('span', '', 'MCU 生成帧 ' + fmt(row.mcu_frames)), el('span', '', '恢复帧 ' + fmt(row.restore_frames)));
    const access = row.mmio === undefined ? '未记录' : row.mmio + '（' + mmioModes.get(row.mmio) + '）';
    info.append(controls, el('p', 'fb-footnote', '外设访问 MMIO · ' + access), counts);
    digest(info, '逐位置读回合计摘要', row.steps_sha256);
    digest(info, 'HAL 测试 ELF', row.elf_sha256);
    if (row.restore_sha256) digest(info, '恢复元数据', row.restore_sha256);
    digest(info, '本次报告', row.report_sha256);
    if (run && row.kind === 'continuous') {
      digest(info, 'HAL 审核索引', archive.hal_review_sha256);
      digest(info, archive.expected_matched ? 'Host 清单 · 与指定摘要一致' : 'Host 清单 · 未指定外部摘要', archive.manifest_sha256);
      info.append(reviewLink('host', archive, run));
    }
  }
  function update(n) {
    position = n;
    const here = rows.filter(contains);
    caption.textContent = '仅看位置 ' + n + '（' + here.length + '/' + rows.length + ' 条）';
    const list = only.checked ? here : rows;
    if (visible.length !== list.length || list.some((r, i) => r !== visible[i])) {
      visible = list;
      selector.replaceChildren(...visible.map(row => new Option(range(row) +
        (row.kind === 'continuous' ? ' · 整程连跑' : row.first ? ' · 恢复段' : ' · 起始段'))));
    }
    selector.hidden = !visible.length;
    // Prefer the narrowest matching record while preserving an explicit
    // selection that is still in scope, including a continuous session.
    if (!manual || !visible.includes(selected)) {
      manual = false;
      selected = here.reduce((best, r) =>
        !best || r.last - r.first < best.last - best.first ? r : best, null) ?? visible[0];
    }
    selector.selectedIndex = visible.indexOf(selected);
    render();
  }
  selector.onchange = () => { manual = true; render(); };
  only.onchange = () => update(position);
  return { reports, update };
}

function range(r) {
  return r.first === r.last ? String(r.first) : r.first + '–' + r.last;
}

function routeCard(label, rows, go, archive, run) {
  const card = el('section', 'fb-hal-lane'), title = el('div', 'fb-line');
  const current = el('b', 'fb-source');
  card.setAttribute('aria-label', label);
  title.append(el('h3', '', label), current);
  const methods = new Map();
  for (const row of rows) {
    if ((row.mmio !== undefined && !mmioModes.has(row.mmio)) ||
        (methods.has(row.kind) && methods.get(row.kind) !== row.mmio)) throw new Error();
    methods.set(row.kind, row.mmio);
  }
  rows.sort((a, b) => a.first - b.first || a.last - b.last);
  const full = rows.some(row => row.kind === 'continuous');
  const segments = rows.filter(row => row.kind === 'segment');
  const covered = new Set();
  for (const row of segments) for (let i = row.first; i <= row.last; i++) covered.add(i);
  const summary = el('p', 'fb-hal-summary');
  summary.append(el('span', '', full ? '从 0 连跑至 511' : '无整程连跑记录'),
    el('span', '', '独立段 ' + segments.length + ' 条'), el('span', '', '去重 ' + covered.size + ' 个位置'));
  if (run) summary.append(el('span', '', '整程对应 Host · ' + run.tag));
  card.append(title, summary);
  if (segments.length) {
    const positions = segments.slice(0, 4).map(range).join('、');
    card.append(el('p', 'fb-footnote', '独立段位置 ' + positions + (segments.length > 4 ? ' 等' : '')));
  }
  const pairs = el('div', 'fb-hal-pairs');
  for (const first of [127, 255, 383, 510]) {
    const verdict = edges(segments, first);
    const node = button('', () => go(first));
    node.setAttribute('aria-label', label + ' · ' + first + '/' + (first + 1) + ' · ' + verdict + ' · 定位到 ' + first);
    node.append(el('small', 'mono', first + ' / ' + (first + 1)), el('b', '', verdict));
    node.classList.toggle('joined', verdict === '同一段' || verdict === '同段及分段');
    pairs.append(node);
  }
  if (segments.length) card.append(pairs);
  const details = rows.length ? routeDetails(label, rows, go, archive, run) : null;
  if (details) card.append(details.reports);
  return { card, update(position) {
    details?.update(position);
    const inside = covered.has(position);
    current.textContent = full ? inside ? '连跑与独立段' : '连跑' : inside ? '独立段' : '当前位置无记录';
    current.classList.toggle('absent', !full && !inside);
    return full || inside;
  } };
}

function halCoverage(index, item, go) {
  const panel = el('section', 'panel fb-card');
  panel.id = 'feedback-hal';
  panel.tabIndex = -1;
  const title = el('div', 'fb-line'), point = el('b', 'fb-source');
  title.append(el('h2', '', 'M7 HAL · 完整解码覆盖'), point);
  const slot = el('div');
  const link = button('正在读取 M7 完整解码记录…', () => {
    panel.focus({ preventScroll: true });
    panel.scrollIntoView({ block: 'start' });
  }, 'text');
  panel.append(title, el('p', '', item.key + ' · d9387a0 · Linux 上的四节点 M7 软件模型，未验实板。独立段从指定位置开始，已有 KV 由快照恢复。相邻两段不算连跑。'), slot);
  slot.append(el('p', '', '正在核对审核索引…'));
  let lanes, position = 511;
  function update(n) {
    position = n;
    if (!lanes) return;
    const count = lanes.filter(lane => lane.update(n)).length;
    point.textContent = '位置 ' + n + ' · ' + count + '/4 路有记录';
    link.textContent = 'M7 完整解码 · 当前位置 ' + count + '/4 路 ↓';
  }
  function load(data, responseHash) {
    const extra = index.hal_review;
    if (extra.schema !== 'siant-hal-segments-review-v1' || extra.revision !== 'd9387a005d8565e5448cb9ccab3fb05f0cec44b8' ||
        extra.archive !== 'd9387a0' || extra.base_archive !== index.archive ||
        extra.full_sha256 !== index.sha256.full || !/^[a-f0-9]{64}$/.test(extra.review_sha256) ||
        extra.simulated !== true || extra.complete !== true || extra.timed !== false ||
        extra.deployable !== false || extra.hardware_verified !== false ||
        !['schema','revision','base_archive','archive','full_sha256','review_sha256','simulated',
          'complete','timed','deployable','hardware_verified'].every(k => data[k] === extra[k]) ||
        data.key !== item.key || data.image_sha256 !== item.image_sha256 ||
        !Array.isArray(data.runs) || data.runs.length !== extra.records[item.key].count ||
        responseHash !== extra.records[item.key].sha256) throw new Error();
    const archive = index.host_archive;
    const session = archive?.continuous?.find(r => r.key === item.key);
    if (session && (archive.hal_review_sha256 !== extra.review_sha256 ||
        JSON.stringify(data.host_archive) !== JSON.stringify(archive) ||
        !data.runs.some(r => r.kind === 'continuous' && r.schedule === session.schedule &&
          r.rx === session.rx && r.report_sha256 === session.report_sha256))) throw new Error();
    const grid = el('div', 'fb-hal-grid');
    lanes = [];
    for (const [i, schedule] of ['pipeline','paired'].entries()) for (const rx of [0,2]) {
      const rows = data.runs.filter(r => r.schedule === schedule && r.rx === rx);
      const run = session?.schedule === schedule && session.rx === rx ? session : null;
      const lane = routeCard(names[i] + ' · RX' + rx, rows, go, archive, run);
      grid.append(lane.card);
      lanes.push(lane);
    }
    const hashes = el('details', 'fb-hash');
    hashes.append(el('summary', '', '新增审核索引与 Full 参考 · SHA-256'));
    digest(hashes, '审核索引', extra.review_sha256);
    digest(hashes, '512 位置 Full 参考', extra.full_sha256);
    slot.replaceChildren(el('p', 'fb-footnote', '下方只比较独立段。同段及分段表示既有一条记录跨两步，也有相邻两段各覆盖一步。点击可定位到首个位置。末组为 510 和 511，末次选词不再回送。'),
      grid, el('p', 'fb-footnote', '管理台核对审核索引、已登记映像、逐位置摘要与批次数。生成计数不含初始化和恢复。短程与注意力子任务另计。'), hashes);
    update(position);
    const destination = grid.querySelector('details[open] select');
    if (destination && grid.isConnected) {
      destination.focus({ preventScroll: true });
      destination.closest('.fb-hal-lane').scrollIntoView({ block: 'start' });
    }
  }
  function fail() {
    lanes = null;
    point.textContent = '未核验';
    link.textContent = 'M7 完整解码记录未核验 ↓';
    slot.replaceChildren(el('p', 'fb-caution', '未能读取相符的 HAL 审核记录，请重读归档。'));
  }
  return { panel, link, update, load, fail, endpoint: 'segments' };
}

// The experiment changes one service at a time on one immutable input.
// No positional controls or throughput selection may retarget this table.
function boardSensitivity(source, item, timing) {
  const marker = source.sensitivity, data = timing.sensitivity;
  if (item.key !== 'canonical-w4a8' || marker === undefined) {
    if (data !== undefined) throw new Error();
    return null;
  }
  const point = timing.runs.find(row => row.schedule === 'paired' && row.data_Bps === 52000000);
  const host = item.long.schedules.find(row => row.schedule === 'paired');
  const hex = v => typeof v === 'string' && /^[a-f0-9]{64}$/.test(v);
  if (marker.archive !== '0fbcf98' || marker.schema !== 'siant-board-sensitivity-1' || data.precision !== 'w4a8' ||
      marker.key !== item.key || !hex(marker.summary_sha256) ||
      !['schema','key','archive','summary_sha256'].every(k => marker[k] === data[k]) ||
      data.nodes !== 4 || data.schedule !== 'paired' || data.data_Bps !== point.data_Bps ||
      data.mode !== 'timing' || data.numeric !== false || data.norm_policy !== 'stream' ||
      data.measured_hardware !== false || data.hardware_verified !== false ||
      data.deployable !== false || data.simulated !== true || data.positions !== 512 ||
      data.service_ratio?.join('/') !== '5/4' || data.only_named_parameter_changes !== true ||
      data.firmware_sha256 !== host.report_sha256 ||
      data.timing_summary_sha256 !== source.timing_summary_sha256 || data.image_sha256 !== item.image_sha256 ||
      data.reference_sha256 !== point.result_sha256 || data.request_sha256 !== point.request_sha256 ||
      data.reply_sha256 !== point.reply_sha256 || data.totals.frames !== host.workload_batches ||
      data.totals.mcu_frames + 8 !== host.mcu_frames || data.totals.mcu_request_bytes + 416 !== host.received ||
      data.totals.reply_bytes !== data.totals.frames * 52 ||
      !['load_bytes','store_bytes','dma_segments','dma_commits'].every(k => data.totals[k] === host[k]) ||
      !Array.isArray(data.cases) || data.cases.length !== 6) throw new Error();

  const info = {
    command: ['命令口', '3 → 2.4 Mbaud', '分开记录四路 UART 的串行收发时间、处理等待和帧间空隙。'],
    payload: ['数据口', '52 → 41.6 MB/s', '按多种长度分测读写，分离每字节成本、固定开销和换向。'],
    ddr: ['共享 DDR', '320 → 256 MB/s', '含主控每位置读取的 196,608 B。需要共享服务的实测记录。'],
    gemv: ['I8 GEMV', '2 → 2.5 周期/MAC', '仅改算术项。保持缓冲与访存条件一致，派发固定为 52 周期。'],
    setup: ['DMA 启动', '2 → 2.5 μs', '每次提交计一次固定开销，不能按 4 KiB 分段重复计算。'],
  };
  const [base, ...rows] = data.cases;
  const windows = [[5,127],[128,255],[256,383],[384,511]];
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const sum = values => values.reduce((a,b) => a + b, 0);
  if (base.name !== 'baseline' || base.ttft_ns !== point.ttft_ns ||
      base.steady_ns !== point.sim_time_ns - point.ttft_ns ||
      !windows.every(([a,b], i) => base.blocks_ns[i] === sum(point.elapsed_ns.slice(a, b + 1))) ||
      Object.keys(info).some(name => !rows.some(row => row.name === name)) ||
      data.cases.some(row => !hex(row.sha256) || !positive(row.ttft_ns) || !positive(row.steady_ns) ||
        row.blocks_ns.length !== 4 || !row.blocks_ns.every(positive) || row.steady_ns !== sum(row.blocks_ns)) ||
      rows.some((r, i) => i && r.steady_ns > rows[i - 1].steady_ns)) throw new Error();

  const panel = el('details', 'fb-sensitivity');
  panel.id = 'feedback-sensitivity';
  const title = el('summary', '', '接板优先测什么');
  title.append(el('small', '', '仅基础 W4A8 · 配对 · 52 MB/s'));
  const name = row => row === base ? '基准' : info[row.name][0];
  const guide = el('p', 'fb-priority');
  guide.append('先测 ', el('strong', '', name(rows[0])), '，再测 ',
    el('strong', '', name(rows[1])), '。');
  panel.append(title, guide, el('p', 'fb-footnote',
    '四节点流式 Timing，前 5 步至首词，稳态取后 507 步。每次仅一项单位服务时间增加 25%，对传输项等价于速率下降 20%。按稳态延迟增幅排序，未实测，影响不能相加。'));
  const ranks = table(['单项变化','首词 s','词元/s','延迟增幅'], data.cases.map(row => [
    name(row), (row.ttft_ns / 1e9).toFixed(3), (507e9 / row.steady_ns).toFixed(3),
    row === base ? '—' : delta(base.steady_ns, row.steady_ns),
  ]));
  ranks.setAttribute('aria-label', '首词用时、稳态吞吐与平均延迟增幅');
  const select = el('select');
  select.setAttribute('aria-label', '选择单项服务时间变化');
  for (const row of rows) select.add(new Option(name(row) + ' · ' + info[row.name][1], row.name));
  const changes = el('div');
  changes.setAttribute('aria-live', 'polite');
  const witness = el('details', 'fb-hash');
  const { totals } = data;
  witness.append(el('summary', '', '共用工作量与来源 · SHA-256'),
    el('p', '', '每组 ' + fmt(totals.frames) + ' 个逻辑批次，含控制端口，不含 16 个初始化批次。' +
      '其中 MCU 命令帧 ' + fmt(totals.mcu_frames) + ' 个。'),
    el('p', '', '请求 ' + fmt(totals.request_bytes) + ' B，应答 ' + fmt(totals.reply_bytes) +
      ' B。数据读入 ' + fmt(totals.load_bytes) + ' B，写回 ' + fmt(totals.store_bytes) +
      ' B。共 ' + fmt(totals.macs) + ' 次乘加，' + fmt(totals.dma_commits) +
      ' 次 DMA 提交。逐步核对输入和帧摘要，排队与换向可能不同。'));
  const selected = el('div');
  witness.append(selected);
  for (const [title, field] of [['实验汇总','summary'],['实验条件','experiment'],['旧时序汇总','timing_summary'],
    ['52 MB/s 配对基准','reference'],['宿主 C','firmware'],['逻辑请求','request'],['逻辑应答','reply']]) {
    digest(witness, title, data[field + '_sha256']);
  }
  select.onchange = () => {
    const row = rows[select.selectedIndex];
    for (const [i, tr] of [...ranks.tBodies[0].rows].entries()) tr.classList.toggle('chosen', data.cases[i] === row);
    const trend = table(['位置','基准','变化后','增时'], windows.map(([a,b], i) => {
      const count = b - a + 1;
      const ms = n => (n / count / 1e6).toFixed(2);
      return [a + '–' + b, ms(base.blocks_ns[i]), ms(row.blocks_ns[i]),
        ms(row.blocks_ns[i] - base.blocks_ns[i])];
    }));
    trend.createCaption().textContent = name(row) + ' · 分段平均耗时（ms/步）';
    const change = el('div', 'fb-change');
    const increase = (row.steady_ns - base.steady_ns) / 507e6;
    change.append(el('span', '', '首词 ' + delta(base.ttft_ns, row.ttft_ns)),
      el('span', '', '稳态每步 ' + (increase > 0 ? '+' : '') + increase.toFixed(2) + ' ms'));
    changes.replaceChildren(el('p', 'fb-footnote', info[row.name][2]), change, trend);
    selected.replaceChildren();
    digest(selected, '本次基准重放', base.sha256);
    digest(selected, name(row) + '变化', row.sha256);
  };
  panel.append(ranks, select, changes, witness);
  select.onchange();
  return panel;
}

// Independent timing replay of the recorded IDs. The Host scores and the
// earlier resident-normalization counters never enter these calculations.
function streamTiming(index, item) {
  const panel = el('section', 'fb-timing');
  panel.id = 'feedback-timing';
  panel.setAttribute('aria-label', '流式 Timing 回放');
  const header = el('div', 'fb-line'), heading = el('h3');
  header.append(heading, el('b', 'fb-source', '合成参数 · 未实测'));
  const slot = el('div');
  slot.append(el('p', '', '正在核对时序归档…'));
  panel.append(header, slot);
  let position = 511, runs, grid, selector, values;
  function update(n) {
    position = n;
    heading.textContent = 'Timing · 位置 ' + n;
    if (!runs) return;
    runs.forEach((run, i) => {
      grid.tBodies[0].rows[i].cells[1].textContent = (run.elapsed_ns[n] / 1e9).toFixed(3);
    });
    const row = runs[selector.selectedIndex];
    values.textContent = '位置 ' + n + ' 用时 ' + fmt(row.elapsed_ns[n]) + ' ns，首词 ' + fmt(row.ttft_ns) +
      ' ns，后 507 个间隔合计 ' + fmt(row.sim_time_ns - row.ttft_ns) + ' ns。';
  }
  function load(data, responseHash) {
    const source = index.stream_timing;
    if (source.schema !== 'siant-stream-timing-view-v1' || source.revision !== 'f5277be95690e25094640a3f3a456d3558ae6075' ||
        source.archive !== 'f5277be' || source.base_archive !== index.archive || source.full_sha256 !== index.sha256.full ||
        source.simulated !== true || source.numeric !== false || source.hardware_verified !== false ||
        source.deployable !== false || source.mode !== 'timing' || source.norm_policy !== 'stream' ||
        source.positions !== 512 || !/^[a-f0-9]{64}$/.test(source.view_sha256) ||
        !/^[a-f0-9]{64}$/.test(source.timing_summary_sha256) ||
        !['schema','revision','archive','base_archive','full_sha256','view_sha256','timing_summary_sha256',
          'mode','numeric','norm_policy','positions','simulated','hardware_verified','deployable']
          .every(k => data[k] === source[k]) ||
        data.key !== item.key || data.image_sha256 !== item.image_sha256 || source.records[item.key].count !== 4 ||
        responseHash !== source.records[item.key].sha256 || !Array.isArray(data.runs) || data.runs.length !== 4) {
      throw new Error();
    }
    const rows = data.runs.map((r, i) => {
      if (r.schedule !== (i % 2 ? 'paired' : 'pipeline') || r.data_Bps !== (i < 2 ? 64000000 : 52000000) ||
          r.steady_intervals !== 507 || !Array.isArray(r.elapsed_ns) || r.elapsed_ns.length !== 512 ||
          !r.elapsed_ns.every(n => Number.isSafeInteger(n) && n > 0) ||
          !Number.isSafeInteger(r.sim_time_ns) || r.sim_time_ns !== r.elapsed_ns.reduce((a,b) => a + b, 0) ||
          r.ttft_ns !== r.elapsed_ns.slice(0, 5).reduce((a,b) => a + b, 0) ||
          r.steady_tokens_per_second !== 507e9 / (r.sim_time_ns - r.ttft_ns)) throw new Error();
      return [names[i % 2] + ' ' + r.data_Bps / 1e6, '', (r.ttft_ns / 1e9).toFixed(3),
        r.steady_tokens_per_second.toFixed(3)];
    });
    grid = table(['调度 · MB/s','本步 s','首词 s','稳态 词元/s'], rows);
    grid.setAttribute('aria-label', '按每秒有效载荷对照本步、首词耗时和稳态速率');
    const note = el('p', 'fb-footnote', '按已记录 ID 回放，未计算数值。流式归一化，带宽为假设有效载荷。首词含前 5 步，稳态取后 507 个间隔。');
    const details = el('details', 'fb-hash'), sourceInfo = el('div');
    selector = el('select');
    selector.setAttribute('aria-label', '时序调度及有效载荷');
    rows.forEach(row => selector.add(new Option(row[0] + ' MB/s')));
    values = el('p');
    selector.onchange = () => {
      const row = data.runs[selector.selectedIndex];
      sourceInfo.replaceChildren();
      digest(sourceInfo, '原始时序报告', row.result_sha256);
      digest(sourceInfo, '逐步交叉核查', row.comparison_sha256);
      digest(sourceInfo, '逻辑请求帧，不含启动', row.request_sha256);
      digest(sourceInfo, '逻辑应答帧，不含启动', row.reply_sha256);
      digest(sourceInfo, '时序汇总', data.timing_summary_sha256);
      digest(sourceInfo, '只读对照表 · ' + data.archive, data.view_sha256);
      digest(sourceInfo, '512 位置 Full 参考', data.full_sha256);
      update(position);
    };
    details.append(el('summary', '', '纳秒读数与来源 · SHA-256'), selector, values, sourceInfo);
    const sensitivity = boardSensitivity(source, item, data);
    slot.replaceChildren(grid, note, details);
    if (sensitivity) slot.append(sensitivity);
    runs = data.runs;
    selector.onchange();
  }
  function fail() {
    runs = null;
    slot.replaceChildren(el('p', 'fb-caution', '时序记录未核验，请重读归档。'));
  }
  return { panel, update, load, fail, endpoint: 'timing' };
}

function doubleDiagnostic(record, scope, go) {
  if (!('double_sha256' in scope)) {
    if ('double' in record || 'double_sha256' in record) throw new Error();
    return null;
  }
  const report = record.double;
  if (!/^[a-f0-9]{64}$/.test(scope.double_sha256) || report.report_sha256 !== scope.double_sha256 ||
      report.original_sha256 !== scope.report_sha256 || report.schema !== 'siant-double-diagnostic-v1' ||
      report.original_numeric_valid !== false || report.diagnostic_only !== true || report.measured_hardware !== false) {
    throw new Error();
  }
  const rows = [report.ordered, report.uncached, report.cached];
  for (const [i, r] of rows.entries()) {
    if (r.compared !== (i === 2 ? 75104256 : 75300864) || !Array.isArray(r.by_position) ||
        r.by_position.length !== 512 || !r.by_position.every((n,p) => Number.isInteger(n) &&
          n >= 0 && n <= (i === 2 && p < 4 ? 97920 : 147072)) ||
        r.by_position.reduce((a,b) => a + b, 0) !== r.outside || !Array.isArray(r.slack) ||
        r.slack.length !== 508 || !r.slack.every(x => Number.isFinite(x) && x > 0) ||
        !Number.isFinite(r.min_slack) || !Number.isInteger(r.min_position) ||
        r.slack[r.min_position - 4] !== Number(r.min_slack.toFixed(6)) ||
        Math.min(...r.slack) !== r.slack[r.min_position - 4]) throw new Error();
  }
  const panel = el('details', 'fb-hash fb-double');
  panel.id = 'feedback-double';
  const summary = el('summary'), note = el('p', 'fb-footnote'), actions = el('div', 'fb-links');
  const grid = table(['指标','有序','整段','缓存'], [
    ['全程超差', ...rows.map(r => fmt(r.outside))], ['本步超差','','',''],
    ['首选余量','','',''], ['最小余量', ...rows.map(r => r.min_slack.toFixed(6))],
  ]);
  grid.setAttribute('aria-label', '三路 F32 对双精度参考的逐值超差与首选余量');
  for (const n of new Set(rows.map(r => r.min_position))) {
    actions.append(button('查看最小首选余量 · 位置 ' + n, () => {
      go(n);
      summary.focus({ preventScroll: true });
      panel.scrollIntoView({ block: 'start' });
    }, 'text'));
  }
  panel.append(summary, el('p', '', '固定原贪心输入，用 PyTorch 双精度参考和 NumPy 双精度复核。' +
    '仅解释选词稳定性，原生 F32 逐值仍未通过。'), grid, note, actions,
    el('p', 'fb-footnote', '首选余量为双精度前两名分差减去该步最大 logits 绝对误差的两倍。' +
    '三路各 508 步余量都为正。全程有序、整段各比较 75,300,864 项，缓存比较 75,104,256 项。' +
    '超差门槛为 0.0001 + 0.001 × |双精度值|。'));
  digest(panel, '双精度诊断 · SHA-256', report.report_sha256);
  function update(n) {
    summary.textContent = '双精度诊断 · 位置 ' + n;
    rows.forEach((row, i) => {
      grid.tBodies[0].rows[1].cells[i + 1].textContent = fmt(row.by_position[n]);
      grid.tBodies[0].rows[2].cells[i + 1].textContent = n < 4 ? '—' : row.slack[n - 4].toFixed(6);
    });
    note.textContent = n < 4 ? '本步尚未选词，缓存未返回 logits，只核对层内数值。' :
      '本步首选余量为正，三路与双精度参考选中同一词元。';
  }
  return { panel, update };
}

// This is the independent native framework check, not a verdict on the
// firmware's ordered reference, nor a numeric result from Timing.
function nativeLong(index, item, go) {
  const panel = el('section', 'fb-native');
  panel.id = 'feedback-native';
  panel.tabIndex = -1;
  panel.setAttribute('aria-label', '原生 Transformers 长程核查');
  function reveal() {
    panel.focus({ preventScroll: true });
    panel.scrollIntoView({ block: 'start' });
  }
  const jump = button('正在核对原生 F32…', reveal, 'fb-native-jump');
  panel.append(el('p', '', '正在核对原生 F32 对照…'));
  const title = el('h3'), body = el('div'), points = el('div');
  let data, diagnostic, position = 511;
  function update(n) {
    position = n;
    if (!data) return;
    diagnostic?.update(n);
    title.textContent = '原生 F32 · 位置 ' + n;
    const runs = [data.uncached, data.cached], scores = runs.map(g => g.by_position);
    const top = item.long.steps[n].top1;
    const row = (label, value) => [label, ...scores.map(value)];
    jump.textContent = '原生逐值未通过 · 本步超差 ' + scores[0].outside[n] + ' 项（整段）、' +
      scores[1].outside[n] + ' 项（缓存）↓';
    const grid = table(['指标', '整段输入', '缓存生成'], [
      row('本步首选', s => s.top1[n] == null ? '无 logits' : s.top1[n] + (s.top1[n] === top ? ' 一致' : ' 不同')),
      row('本步超差', s => fmt(s.outside[n]) + ' / ' + fmt(s.top1[n] == null ? 97920 : 147072)),
      row('其中 logits', s => s.logits_outside[n] == null ? '未输出' : fmt(s.logits_outside[n])),
      row('位模式不同', s => fmt(s.differing_binary32[n])),
      ['全程超差', ...runs.map(r => fmt(r.outside))],
      ['全程检查', ...runs.map(r => fmt(r.elements))],
    ]);
    grid.setAttribute('aria-label', '两种原生调用与有序 F32 对照');
    body.replaceChildren(grid, el('p', 'fb-footnote', '有序首选 ID ' + top + '。' +
      (n < 4 ? '提示尚未读完，缓存调用只核对层内数值。' : '') +
      '本步共同超差 ' + fmt(data.common_outside_by_position[n]) + ' 项。'));
    points.replaceChildren();
    runs.forEach((run, i) => {
      const bits = scores[i].top1_f32le[n], p = run.worst[n];
      const name = i ? '缓存生成' : '整段输入';
      points.append(el('p', '', name + ' · ' + (bits ? '首选分数 ' + score(bits).toPrecision(9) : '未返回 logits') +
        (p ? '。本步超差倍数最大项为' + (p.layer == null ? ' ' : '第 ' + p.layer + ' 层 ') +
          p.field + '[' + p.index + ']，原生 ' + p.native.toPrecision(8) + '，有序 ' +
          p.ordered.toPrecision(8) + '，绝对误差为门槛的 ' + p.ratio.toFixed(5) + ' 倍。' : '。本步无超差。')));
    });
  }
  function load(record, responseHash) {
    const scope = index.native_long;
    if (scope.archive !== 'd5-native-512' || scope.schema !== 'siant-d5-native-long-1' ||
        scope.base_archive !== index.archive || scope.key !== item.key || scope.full_sha256 !== index.sha256.full ||
        scope.image_sha256 !== item.image_sha256 || scope.firmware_sha256 !== item.long.checkpoints_sha256 ||
        scope.cpu_threads !== 1 || scope.positions !== 512 || scope.diagnostic_only !== true ||
        !['timed','hardware_verified','measured_hardware','deployable','numeric_valid'].every(k => scope[k] === false) ||
        !/^[0-9a-f]{64}$/.test(scope.report_sha256) || responseHash !== scope.sha256 ||
        !Object.keys(scope).every(k => k === 'sha256' || record[k] === scope[k]) ||
        record.reference !== 'ordered-binary32' || record.atol !== 0.0001 || record.rtol !== 0.001) throw new Error();
    const runs = [record.uncached, record.cached];
    for (const [i, run] of runs.entries()) {
      const p = run.by_position;
      if (run.selections !== 508 || run.selection_matches !== 508 || run.outside <= 0 ||
          run.elements !== (i ? 75104256 : 75300864) ||
          !['top1','top1_f32le','outside','differing_binary32','logits_outside'].every(k => p[k].length === 512) ||
          !p.top1.every((id, j) => i && j < 4 ?
            id === null && p.logits_outside[j] === null && p.top1_f32le[j] === null :
            Number.isSafeInteger(id) && (j < 4 || id === item.long.steps[j].top1) &&
            Number.isSafeInteger(p.logits_outside[j]) && /^[0-9a-f]{8}$/.test(p.top1_f32le[j])) ||
          p.outside.reduce((a,b) => a + b, 0) !== run.outside) throw new Error();
    }
    diagnostic = doubleDiagnostic(record, scope, go);
    data = record;
    const header = el('div', 'fb-line');
    header.append(title, el('b', '', '全程逐值未通过'));
    const about = el('p', '', 'Transformers ' + data.transformers +
      ' · CPU 单线程。与有序 F32 参考相比，两种调用各有 508 / 508 次选词一致，仍有数值超差。');
    const details = el('details', 'fb-hash'), actions = el('div', 'fb-links');
    const sum = values => values.reduce((a,b) => a + b, 0);
    const comparable = runs[0].outside - sum(runs[0].by_position.logits_outside.slice(0, 4));
    details.append(el('summary', '', '本步误差、比较范围与来源'),
      el('p', '', '逐值门槛为 0.0001 + 0.001 × |有序值|。位模式不同按项计，差异可能在门槛以内。位置、层和下标从 0 开始。'), points,
      el('p', '', '整段一次输入 512 个已记录 ID。缓存生成先读 5 个提示，再逐个回送 507 次。去掉前四步独有的 logits，两路共同检查 ' +
        fmt(runs[1].elements) + ' 项，整段超差 ' + fmt(comparable) + ' 项，缓存超差 ' +
        fmt(runs[1].outside) + ' 项，共同超差 ' + fmt(sum(data.common_outside_by_position)) + ' 项。'),
      el('p', '', '另测 7 个固定输入 [504, 3575, 282, 4649, 314, 7042, 30]，单线程超差 ' +
        data.fixed_prefix[0].outside + ' 项，双线程超差 ' + data.fixed_prefix[1].outside +
        ' 项，各检查 ' + fmt(data.fixed_prefix[1].elements) + ' 项。与长程生成分开判定。'),
      el('p', '', 'PyTorch ' + data.torch + ' · 仅核对已归档的 CPU 诊断。未在网页重跑模型或测量硬件。'));
    digest(details, '原生逐位置报告 · SHA-256', data.report_sha256);
    digest(details, 'Full 参考 · SHA-256', data.full_sha256);
    for (const n of new Set(runs.map(r => r.worst_position))) {
      actions.append(button('查看最大超差倍数 · 位置 ' + n, () => {
        go(n);
        details.open = true;
        reveal();
      }, 'text'));
    }
    actions.append(button('返回位置控件 ↑', () => go(position), 'text'));
    panel.replaceChildren(header, about, body, actions, details);
    if (diagnostic) panel.append(diagnostic.panel);
    update(position);
  }
  function fail() {
    data = null;
    jump.textContent = '原生 F32 记录未核验 ↓';
    panel.replaceChildren(el('p', 'fb-caution', '原生 F32 对照未核验，请重读归档。'));
  }
  return { panel, jump, update, load, fail, endpoint: 'native' };
}

function reader(state, activate, stats) {
  const { mode, item } = state, data = item[mode];
  const sparse = mode === 'attention', long = mode === 'long';
  const samples = item.attention?.samples.map(s => s.position) ?? [];
  const panel = el('section', 'panel fb-card');
  panel.id = 'feedback-reader';
  const input = el('input'), slider = el('input'), fast = el('div', 'fb-jumps');
  const point = el('div', 'fb-point'), links = el('div', 'fb-links');
  point.setAttribute('aria-live', 'polite');
  const title = el('div', 'fb-line');
  title.append(el('h2', '', sparse ? '注意力分块' : '逐步选词'),
    el('b', 'fb-source', long ? state.timing ? '选词 · 宿主 C' : '仅宿主 C' : 'M7 功能模拟'));
  const note = sparse ? '仅抽查 9 个位置的注意力子任务，未运行其余解码算子。' :
    long ? '四个宿主 C 节点连续生成 508 个词元。0aaad35 版 M7 短程仅核对前 7 个位置。' :
    '直连、原生串口与 HAL 串口共 5 路，每路 ' + data.positions + ' 个位置。';
  panel.append(title, el('p', '', note));
  const jump = button('', () => {
    stats.focus({ preventScroll: true });
    stats.scrollIntoView({ block: 'start' });
  }, 'fb-compare');
  const prev = button('−', () => select(state.position - 1), 'button');
  const next = button('+', () => select(state.position + 1), 'button');
  function select(position, typing = false) {
    state.position = position;
    panel.dataset.position = String(position);
    if (long) {
      slider.value = position;
      if (!typing) input.value = position;
      prev.disabled = position === 0;
      next.disabled = position === 511;
    }
    for (const key of fast.children) key.setAttribute('aria-pressed', String(Number(key.textContent) === position));
    const i = sparse ? samples.indexOf(position) : position;
    const open = point.querySelector('details')?.open;
    if (sparse) attention(point, data, i, state);
    else decoder(point, data, i);
    if (open) point.querySelector('details').open = true;
    drawBars(stats, mode, data, i);
    const unit = sparse ? ' 帧' : ' 批';
    jump.replaceChildren(...data.schedules.map((row, j) => el('b', '',
      names[j] + ' ' + fmt(sparse ? row.samples[i].work_frames : row.batches[i]) + unit)), el('span', '', '对照 ↓'));
    links.replaceChildren();
    if (!item.long) return;
    const add = (key, label) => links.append(button(label, () => activate(key, position, true), 'text'));
    if (!long) add('long', '对照宿主 C');
    if (mode !== 'short' && position < item.short.positions) add('short', '对照 M7 短程');
    if (!sparse && samples.includes(position)) add('attention', '查看 M7 注意力');
    if (long) {
      state.timing?.update(position);
      state.native?.update(position);
    }
    if (long && state.hal) {
      state.hal.update(position);
      links.append(state.hal.link);
    }
    if (!links.childElementCount) links.append(el('small', '', '这个位置没有单独的 M7 抽查记录。'));
  }
  if (long) {
    const controls = el('div', 'fb-controls');
    slider.type = 'range';
    input.type = 'number';
    input.inputMode = 'numeric';
    for (const field of [input, slider]) { field.min = 0; field.max = 511; }
    slider.setAttribute('aria-label', '滑动选择位置');
    input.setAttribute('aria-label', '位置编号，0 至 511');
    prev.setAttribute('aria-label', '上一位置');
    next.setAttribute('aria-label', '下一位置');
    input.oninput = () => { if (input.value && input.validity.valid) select(input.valueAsNumber, true); };
    input.onchange = input.onblur = () => {
      const n = input.valueAsNumber;
      const value = Number.isInteger(n) ? Math.max(0, Math.min(511, n)) : state.position;
      if (value !== state.position) select(value);
      else input.value = value;
    };
    input.onkeydown = e => { if (e.key === 'Enter') input.onchange(); };
    slider.oninput = () => select(slider.valueAsNumber);
    controls.append(prev, slider, next, input, el('small', '', '/ 511'));
    panel.append(controls);
  }
  const indices = long ? [0, 4, ...samples.slice(1)] : sparse ? samples : data.steps.map(s => s.position);
  fast.setAttribute('role', 'group');
  fast.setAttribute('aria-label', long ? '跳到关键位置' : '选择位置');
  for (const index of indices) fast.append(button(index, () => select(index)));
  panel.append(fast, jump);
  if (long && state.native) panel.append(state.native.jump);
  if (long && state.timing) panel.append(state.timing.panel);
  panel.append(point, links);
  select(state.position);
  return panel;
}

function provenance(index, item, mode) {
  const run = item[mode], att = mode === 'attention', long = mode === 'long';
  const panel = el('section', 'panel fb-card');
  panel.id = 'feedback-origin';
  const title = el('div', 'fb-line');
  title.append(el('h2', '', '核查依据'), el('small', 'mono', 'Linux · ' + index.archive));
  panel.append(title);
  const summary = long ?
    '两次宿主 C 运行的每步输入、选词、分数和读回摘要，均与 Full 档案匹配。Timing 仅回放词元，不提供数值。' :
    att ? 'M7 只执行注意力。节点 0 至 2 各处理一组 KV，节点 3 完成初始化。位置 128 另有拒绝早读和故障恢复检查。' :
      '每路对照相同的指令、传输与读回结果。HAL RX0、RX2 使用从 Linux CubeMX 工程重链接的测试映像。串口、中断和外设由软件模拟。';
  panel.append(el('p', '', summary));
  if (long) {
    const saved = run.schedules[0].workload_batches - run.resident.batches;
    panel.append(el('p', '', '原始 Full 采用常驻归一化参数，比此处的流式流水调度少 ' + fmt(saved) +
      ' 批，复用 ' + fmt(run.resident.reused_bytes) + ' B。'));
  }
  if (!att) {
    const nodes = el('details');
    nodes.append(el('summary', '', long ? '四节点工作量' : '四节点工作量与 HAL 应答'));
    const pair = el('div', 'fb-columns');
    run.schedules.forEach((s, i) => {
      const box = el('div');
      const titles = ['节点', '计算批次', '控制批次', ...(long ? ['接收 B'] : ['应答', '分段'])];
      box.append(el('strong', '', names[i]), table(titles, s.nodes.map(n =>
        [n.node, fmt(n.compute_batches), fmt(n.control_batches), ...(long ? [fmt(n.received)] : [fmt(n.frames), fmt(n.segments)])])));
      pair.append(box);
    });
    nodes.append(pair);
    panel.append(nodes);
  }
  const reports = el('details', 'fb-hash');
  reports.append(el('summary', '', long ? '核对两份宿主 C 报告' : '核对各路径的报告和测试映像'));
  const pair = el('div', 'fb-columns');
  run.schedules.forEach((s, i) => {
    const box = el('div');
    box.append(el('strong', '', names[i] + ' · SHA-256'));
    if (long) digest(box, '宿主 C 逐步记录', s.report_sha256);
    else {
      const selector = el('select');
      selector.setAttribute('aria-label', names[i] + '传输路径');
      for (const row of s.paths) selector.add(new Option(paths[row.id], row.id));
      const info = el('div');
      selector.onchange = () => {
        const row = s.paths[selector.selectedIndex];
        info.replaceChildren(el('p', '', '应答 ' + fmt(row.frames) + ' 帧，含初始化。'));
        digest(info, '测试 ELF', row.elf_sha256);
        digest(info, '归档报告', row.report_sha256);
        digest(info, '传输记录', row.transport_sha256 ?? s.transport_sha256);
      };
      selector.onchange();
      box.append(selector, info);
    }
    if (!att) {
      digest(box, '命令与期望', s.replay_sha256);
      digest(box, '实际应答', s.replies_sha256);
    }
    pair.append(box);
  });
  reports.append(pair);
  const sources = el('details', 'fb-hash');
  sources.append(el('summary', '', '查看归档和读回摘要 · SHA-256'));
  if (item.image_sha256) digest(sources, '模型映像', item.image_sha256);
  digest(sources, att ? '注意力头输出' : '整次读回', att ? run.heads_sha256 : run.checkpoints_sha256);
  digest(sources, modes[mode] + '总表', index.sha256[mode]);
  if (mode !== 'short') digest(sources, '512 位置 Full 参考', index.sha256.full);
  sources.append(el('p', '', '管理服务在启动时核对归档摘要。' +
    (att ? (index.attention_format === 'shared' ? '从共享读回与模板还原四份报告，' : '读取四份原始报告，') +
      '并核对每层输出字节。' : '未重新运行固件或加载权重。')));
  const totals = index.totals;
  sources.append(el('p', '', '整套归档含 Tiny 短程 ' + totals.tiny.routes + ' 路、SmolLM2 短程 ' +
    totals.smollm2.routes + ' 路，宿主 C 两种调度共 ' + fmt(totals.long.positions) +
    ' 个位置。注意力子任务共 ' + totals.attention.routes + ' 路，核对 ' + fmt(totals.attention.checked_f32) + ' 个 F32。'));
  if (item.key === 'canonical-f32' && index.native_f32) {
    const trace = index.native_f32;
    sources.append(el('p', 'fb-caution', '另项记录 · 原生 Transformers ' + trace.transformers +
      ' · CPU 双线程 · 固定前缀 F32 对照（' + trace.revision + '）有 ' + fmt(trace.outside) + ' / ' + fmt(trace.elements) +
      ' 项超差。该对照使用固定输入 [' + trace.input_ids.join(', ') + ']，与本页贪心生成分开判定。'));
    digest(sources, '固定前缀报告', trace.sha256);
  }
  panel.append(reports, sources);
  return panel;
}

function showCase(body, index, item, restore) {
  const state = { item, mode: null, position: null, layer: 0 };
  const groups = $('feedback-modes');
  groups.replaceChildren();
  function activate(mode, position, moveFocus = false) {
    if (state.mode === mode && position === undefined) return;
    state.mode = mode;
    state.position = position ?? (mode === 'short' ? item.short.positions - item.short.generated_ids.length : 511);
    for (const entry of groups.children) entry.setAttribute('aria-pressed', String(entry.dataset.mode === mode));
    const workspace = el('div', 'fb-workbench');
    const stats = comparison(mode, item[mode]);
    if (mode === 'long' && state.native) stats.querySelector('.fb-metrics').before(state.native.panel);
    workspace.append(reader(state, activate, stats), stats);
    const extra = state.hal && mode === 'long' ? [state.hal.panel] : [];
    body.replaceChildren(workspace, ...extra, provenance(index, item, mode));
    if (moveFocus) {
      groups.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
      $('feedback-reader').scrollIntoView({ block: 'nearest' });
    }
  }
  const counts = { short: item.short.positions, long: 512, attention: 9 };
  for (const [mode, name] of Object.entries(modes)) {
    const entry = button(name, () => activate(mode));
    entry.dataset.mode = mode;
    entry.disabled = !item[mode];
    const subtitle = el('small');
    if (entry.disabled) subtitle.textContent = '此模型无归档';
    else subtitle.append(el('span', '', mode === 'long' ? '宿主 C · ' : 'M7 · '), counts[mode] + ' 个位置');
    entry.append(subtitle);
    groups.append(entry);
  }
  const go = i => {
    activate('long', i);
    const destination = $('feedback-reader');
    destination.querySelector('input[type=range]').focus({ preventScroll: true });
    destination.scrollIntoView({ block: 'start' });
  };
  if (item.long && index.hal_review) state.hal = halCoverage(index, item, go);
  if (item.key === 'canonical-f32' && index.native_long) state.native = nativeLong(index, item, go);
  if (item.long && index.stream_timing && /^canonical-(f32|w8a8|w4a8)$/.test(item.key)) {
    state.timing = streamTiming(index, item);
  }
  const { mode, position, layer } = restore ?? {};
  const valid = Object.hasOwn(modes, mode) && item[mode] && Number.isInteger(position) && position >= 0 &&
    (mode === 'attention' ? item.attention.samples.some(s => s.position === position) : position < counts[mode]);
  if (valid && mode === 'attention' && Number.isInteger(layer) && layer >= 0 && layer < 30) state.layer = layer;
  if (valid) activate(mode, position);
  else activate(item.long ? 'long' : 'short');
  return [state.hal, state.timing, state.native].filter(Boolean);
}

// Fail closed when a service has been replaced by an older or incompatible
// build. Authoritative byte and source checks are performed by the manager.
function reviewed(record) {
  return record.archive === '0aaad35' && record.timed === false &&
    record.hardware_verified === false && record.deployable === false;
}

export async function showFeedback(api, current, reread = false) {
  const report = $('feedback-report'), connection = $('connection'), reload = $('read-feedback');
  const menu = $('feedback-nav'), boot = $('open-boot');
  boot.hidden = true;
  boot.onclick = null;
  // Retain only the requested coordinates on a same-page reread. All data,
  // selection details and previous verdicts are discarded before the request.
  const keyBefore = reread && $('feedback-case')?.value;
  let restore = keyBefore ? {
    mode: report.querySelector('#feedback-modes [aria-pressed=true]')?.dataset.mode,
    position: Number($('feedback-reader')?.dataset.position),
    layer: Number($('feedback-layer')?.value),
  } : null;
  function status(text, ok = false) {
    connection.textContent = text;
    connection.classList.toggle('connected', ok);
    menu.hidden = true;
    reload.disabled = text === '读取中';
  }
  status('读取中');
  report.replaceChildren();
  try {
    const index = await api('/feedback');
    if (!current()) return;
    const target = reviewTarget(index.host_archive);
    if (target === false) {
      report.append(el('p', 'panel run-empty', '当前未载入链接对应的联合归档。请从导航重新打开生成核查。'));
      status('归档不符');
      return;
    }
    if (index.available === false) {
      const empty = el('section', 'panel run-empty');
      empty.append(el('h2', '', '尚未载入生成归档'),
        el('p', '', '在 Linux 启动管理服务时，选择项目 runs 目录或解包后的 evidence/runs 目录。'),
        el('code', '', 'node apps/manager/server.mjs --feedback <归档目录>'),
        el('p', '', '本页只读取已登记的报告。切换目录需重启服务。'));
      report.append(empty);
      status('未载入', true);
      return;
    }
    if (index.available !== true || !reviewed(index) || index.cases.length !== 12) throw new Error();
    if (index.boot_review) {
      boot.onclick = () => openBoot(index.boot_review, api, current);
      boot.hidden = false;
    }
    const toolbar = el('section', 'panel fb-toolbar'), label = el('label', '', '选择模型');
    const select = el('select');
    select.id = 'feedback-case';
    for (const row of [...index.cases].sort((a, b) => Number(b.has_long) - Number(a.has_long))) {
      select.add(new Option(model(row), row.key));
    }
    select.value = index.cases.some(row => row.key === keyBefore) ? keyBefore : target?.key ?? 'canonical-f32';
    label.append(select);
    const modes = el('div');
    modes.id = 'feedback-modes';
    modes.setAttribute('role', 'group');
    modes.setAttribute('aria-label', '核查范围');
    toolbar.append(label, modes);
    const body = el('div', 'fb-content');
    report.append(toolbar, body);
    let request = 0;
    select.onchange = async event => {
      if (event && target) history.replaceState(null, '', '#/feedback');
      const token = ++request, key = select.value;
      const prior = key === keyBefore ? restore : null;
      restore = null;
      const active = () => current() && token === request;
      status('读取中');
      body.replaceChildren();
      modes.replaceChildren();
      try {
        const item = await api('/feedback/' + key);
        if (!active()) return;
        const row = index.cases.find(entry => entry.key === key);
        if (!reviewed(item) || !row || item.key !== key || item.short.steps.length !== row.short_positions ||
            (row.has_long && (item.long?.steps.length !== 512 || item.attention?.samples.length !== 9)) ||
            (!row.has_long && (item.long !== null || item.attention !== null))) throw new Error();
        const supplements = showCase(body, index, item, prior);
        let failed = false;
        if (supplements.length) {
          const pending = new Set(supplements);
          let retired = false;
          const disconnect = () => {
            if (!active() || retired) return;
            retired = true;
            for (const section of pending) section.fail();
            status('补充记录未核验');
            menu.hidden = false;
          };
          async function load(section) {
            try {
              const data = await api('/feedback/' + key + '/' + section.endpoint);
              if (!active() || retired) return;
              const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(data)));
              if (!active() || retired) return;
              section.load(data, [...new Uint8Array(hash)].map(v => v.toString(16).padStart(2, '0')).join(''));
            } catch {
              if (!active() || retired) return;
              failed = true;
              section.fail();
            } finally {
              pending.delete(section);
            }
          }
          window.addEventListener('offline', disconnect, { once: true });
          try {
            await Promise.all(supplements.map(load));
          } finally {
            window.removeEventListener('offline', disconnect);
          }
          if (!active() || retired) return;
        }
        status(failed ? '补充记录未核验' : '读取成功', !failed);
        menu.hidden = false;
      } catch {
        if (!active()) return;
        status('读取失败');
        body.replaceChildren(el('p', 'panel run-empty', '无法核对所选模型，请重新选择或重读归档。'));
      }
    };
    await select.onchange();
  } catch {
    if (!current()) return;
    status('读取失败');
    report.replaceChildren(el('p', 'panel run-empty', '无法获取归档目录，请检查管理服务后重试。'));
  }
}
