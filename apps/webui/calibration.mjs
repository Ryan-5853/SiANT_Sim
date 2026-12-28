const labels = { dispatch: '指令派发', axi: 'AXI', dtcm: 'DTCM', data: '数据链路', ddr: 'DDR', control: '控制链路' };
const metrics = { mae: '平均绝对误差', p95_abs: 'P95 绝对误差', max_abs: '最大绝对误差', mape: '平均绝对百分比误差' };
const unit = key => key === 'cycles' ? '周期' : 'ns';
const number = value => value && (Math.abs(value) < 0.001 || Math.abs(value) >= 1e7) ?
  value.toExponential(3) : value.toLocaleString('en-US', { maximumFractionDigits: 3 });
const display = (value, metric) => metric === 'mape' ? number(value * 100) + '%' : number(value);
const signed = x => x > 0 ? '+' + number(x) : number(x);

function name(key, operators) {
  if (Object.hasOwn(labels, key)) return labels[key];
  const [, op, fmt] = key.split('-');
  return operators[op] + ' · ' + fmt;
}

const integer = value => BigInt(value).toLocaleString('en-US');

function linkBounds(info, trainError, el) {
  const box = el('div', 'fit-bounds');
  box.append(el('small', '', '精确匹配全部训练点的整数带宽'));
  if (info.status === 'incomplete') {
    box.append(el('strong', '', '未穷尽 · 训练条件不足'),
      el('p', '', '换向和不换向都需要训练样本，各自最长传输须至少为最短的两倍。'));
  } else if (info.status === 'no_exact') {
    box.append(el('strong', '', '无精确解 · 0 个带宽值'),
      el('p', '', '没有一组合法整数参数能同时匹配全部训练点。观测噪声可能造成偏差。'));
  } else {
    const title = info.count === 1 ? '唯一解' : '多解';
    box.append(el('strong', '', title + ' · ' + integer(info.count) + ' 个带宽值'),
      el('p', '', '预测下限 ' + integer(info.min_ns) + ' ns'),
      el('p', '', '预测上限 ' + integer(info.max_ns) + ' ns'),
      el('p', '', '按上述留出条件计算可达端点。' +
        (info.min_ns === info.max_ns ? '' : '中间时长不一定可达。')));
    if (trainError) box.append(el('p', '', '报告所选参数有训练误差，不属于上述精确解。'));
  }
  return box;
}

function chart(data, { el, operators }) {
  const panel = el('section', 'panel fit-errors');
  panel.id = 'sim-errors';
  const heading = el('div', 'run-heading');
  const select = el('select');
  select.setAttribute('aria-label', '分组误差指标');
  for (const [key, text] of Object.entries(metrics)) select.add(new Option(text, key));
  heading.append(el('h2', '', '分组误差'), select);
  const legend = el('div', 'fit-legend');
  legend.append(el('span', 'train', '训练集'), el('span', 'holdout', '留出集'),
    el('span', '', '两类单位分别缩放'));
  const root = el('div', 'fit-analysis');
  const plots = el('div', 'fit-plots');
  const detail = el('div', 'fit-detail');
  detail.id = 'fit-selection';
  detail.setAttribute('aria-live', 'polite');
  const back = el('button', 'text fit-back', '返回分组');
  back.onclick = () => {
    const selected = plots.querySelector('[aria-pressed=true]');
    selected?.focus({ preventScroll: true });
    selected?.scrollIntoView({ block: 'center' });
  };
  const buttons = new Map();
  function inspect(g) {
    for (const [key, button] of buttons) button.setAttribute('aria-pressed', String(g.key === key));
    const suffix = unit(g.unit);
    const table = el('table');
    const head = table.createTHead().insertRow();
    for (const label of ['指标 · ' + suffix, '训练', '留出']) head.append(el('th', '', label));
    const body = table.createTBody();
    const titles = { count: '样本数', mae: '平均绝对误差', p95_abs: 'P95 绝对误差', max_abs: '最大绝对误差',
      bias: '平均偏差', mape: 'MAPE' };
    for (const [key, label] of Object.entries(titles)) {
      const row = body.insertRow();
      row.classList.toggle('chosen', key === select.value);
      row.append(el('th', '', label));
      for (const split of ['train', 'holdout']) {
        const value = g[split][key];
        row.insertCell().textContent = key === 'bias' ? signed(value) : display(value, key);
      }
    }
    const point = g.worst_holdout, link = g.link_ambiguity;
    detail.replaceChildren(back, el('h3', '', name(g.key, operators) + (g.unit === 'cycles' ? ' · CPU' : '')),
      table, el('small', '', '最大绝对误差对应的留出样本'));
    if (link) detail.append(el('p', 'fit-transfer', integer(link.bytes) + ' B · ' + (link.change ? '换向' : '不换向')));
    const format = link ? integer : number;
    const error = (point.error > 0 ? '+' : '') + format(point.error);
    detail.append(el('p', '', `观测 ${format(point.observed)} · 预测 ${format(point.predicted)} · 偏差 ${error} ${suffix}`));
    if (link) detail.append(linkBounds(link, g.train.max_abs, el));
  }
  function render() {
    const selected = [...buttons].find(([, button]) => button.getAttribute('aria-pressed') === 'true')?.[0];
    plots.replaceChildren();
    buttons.clear();
    const metric = select.value;
    for (const type of ['cycles', 'ns']) {
      const groups = data.groups.filter(row => row.unit === type);
      if (!groups.length) continue;
      const group = el('div', 'fit-plot');
      const max = Math.max(...groups.flatMap(row => [row.train[metric], row.holdout[metric]]));
      const header = el('div', 'fit-axis');
      const label = type === 'cycles' ? 'CPU' : '链路';
      header.append(el('b', '', label + (metric === 'mape' ? ' · %' : ' · ' + unit(type))),
        el('small', '', '训练'), el('small', '', '留出'));
      group.append(header);
      for (const row of groups) {
        const button = el('button', 'fit-choice');
        button.dataset.group = row.key;
        const title = name(row.key, operators);
        const bars = el('div');
        button.append(el('b', '', title), bars);
        for (const split of ['train', 'holdout']) {
          const bar = el('progress', split);
          bar.max = max || 1;
          bar.value = row[split][metric];
          bar.setAttribute('aria-hidden', 'true');
          bars.append(bar);
          button.append(el('span', split, display(bar.value, metric)));
        }
        button.setAttribute('aria-label', title + '，训练 ' + display(row.train[metric], metric) +
          '，留出 ' + display(row.holdout[metric], metric));
        button.onclick = () => {
          inspect(row);
          if (matchMedia('(max-width: 1100px)').matches) {
            detail.scrollIntoView({ block: 'nearest' });
            back.focus({ preventScroll: true });
          }
        };
        buttons.set(row.key, button);
        group.append(button);
      }
      plots.append(group);
    }
    inspect(data.groups.find(row => row.key === selected) ?? data.groups[0]);
  }
  select.onchange = render;
  render();
  root.append(plots, detail);
  panel.append(heading, legend, root, el('p', 'run-note',
    '点击分组查看误差明细。偏差为预测减观测。MAPE 为平均绝对百分比误差，P95 取排序后第 95 百分位的样本。'));
  return panel;
}

function linkRates(links, el) {
  const box = el('section', 'panel fit-rates');
  box.id = 'sim-links';
  const heading = el('div', 'run-heading');
  heading.append(el('h2', '', '链路参数'), el('span', '', '仅列出有样本的链路'));
  const table = el('table', 'cost-table');
  const head = table.createTHead().insertRow();
  for (const caption of ['链路', '带宽 · B/s', '建立 · ns', '换向 · ns']) head.append(el('th', '', caption));
  const body = table.createTBody();
  for (const [key, link] of Object.entries(links)) {
    const row = body.insertRow();
    for (const value of [labels[key], link.bandwidth_Bps, link.setup_ns, link.turnaround_ns]) {
      row.insertCell().textContent = value.toLocaleString('en-US');
    }
  }
  const scroll = el('div', 'cost-scroll');
  scroll.append(table);
  box.append(heading, scroll, el('p', 'run-note', '链路拟合结果单独存档。当前报告不改变仿真器的通道参数。'));
  return box;
}

function source(data, { el, field }) {
  const box = el('section', 'panel cost-panel fit-source');
  box.id = 'sim-fit-source';
  const heading = el('div', 'run-heading');
  heading.append(el('h2', '', '输入与校验'), el('span', '', 'SHA-256 · 原始字节'));
  const values = el('div', 'cost-stats');
  for (const [key, caption] of Object.entries({ board: '板卡标签', compiler: '编译器', cache: '缓存', firmware: '固件' })) {
    values.append(field(caption, data.conditions[key] ?? '未展示'));
  }
  box.append(heading, values);
  for (const [caption, key] of [['周期配置 · 摘要已核对', 'profile'], ['样本表 · 摘要与误差已核对', 'samples'],
    [data.observations_verified ? '原始观测 · 已逐条核对' : '原始观测 · 仅报告声明', 'observations']]) {
    const line = el('div', 'fit-hash');
    line.append(el('span', '', caption), el('code', '', data[key + '_sha256']));
    box.append(line);
  }
  box.append(el('p', 'run-note', '按配置参数和样本表重算每条预测、偏差及分组统计。' + (data.observations_verified
    ? '已核对原文摘要、来源、条件和全部 ' + number(data.counts.total) + ' 条样本。未重新拟合或验证测量过程，实板性能尚未核验。'
    : '原始观测未读取，未重新拟合或验证测量过程。')));
  return box;
}

export function calibration(data, ui) {
  const { el, field, costPanel } = ui;
  const panel = el('section', 'panel fit-summary');
  const top = el('div', 'run-title');
  const title = el('div', 'run-meta');
  title.append(el('h2', '', data.id), el('span', '', number(data.conditions.clock_hz / 1e6) + ' MHz · ' +
    (data.observations_measured ? '输入标记为实测' : '合成输入')));
  top.append(title, el('strong', 'run-ok', '预测与统计已复算'));
  const stats = el('div', 'run-stats');
  stats.append(field('样本总数', data.counts.total), field('训练集', data.counts.train),
    field('留出集', data.counts.holdout), field('校准分组', data.groups.length));
  panel.append(top, stats);
  const cards = [panel, chart(data, ui), costPanel(data.cost_profile, data.cost_defaults, true)];
  if (Object.keys(data.links).length) cards.push(linkRates(data.links, el));
  cards.push(source(data, ui));
  return cards;
}
