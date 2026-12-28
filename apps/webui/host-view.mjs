const byId = id => document.getElementById(id);
const number = n => n == null ? '—' : n.toLocaleString('en-US');
const stamp = ms => ms == null ? '—' : new Date(ms).toLocaleString('zh-CN', { hour12: false });
const states = {
  absent: '无记录', waiting: '等待首条记录', missing: '来源不全', stale: '观测已过期',
  partial: '末行待写完', finishing: '等待关闭记录', observed: '已收到进度',
  unavailable: '来源已断开', closed: '全程已关闭', invalid: '记录不一致',
  interrupted: '进程异常退出', clock: '来源时间异常',
};
const labels = {
  pending: '尚无记录', invalid: '记录不一致', missing: '缺少文件', closed: '完整关闭',
  aborted: '异常退出', no_peer: 'C 来源不全', absent: '未附核对报告',
};
const heading = row => (row.mode === 'hal' ? 'M7 · RX' + row.rx : '宿主 C') + '  /  ' +
  row.precision.toUpperCase() + ' · ' + (row.schedule === 'paired' ? '配对' : '流水');

function node(tag, value, name) {
  const element = document.createElement(tag);
  if (value != null) element.textContent = value;
  if (name) element.className = name;
  return element;
}

// A cross-page link refers to a particular pair of archives. Browser
// history must not silently reinterpret a session tag after a restart.
const joint = /^#\/(host|feedback)\/(steady[48]x)\/([a-f0-9]{64})\/([a-f0-9]{64})$/;
export const reviewPage = () => location.hash.match(joint)?.[1] ??
  location.hash.match(/^#\/(host|feedback|simulation)$/)?.[1];

export function reviewTarget(archive) {
  const match = location.hash.match(joint);
  if (!match) return null;
  const [, , tag, manifest, review] = match;
  if (archive?.manifest_sha256 !== manifest || archive.hal_review_sha256 !== review) return false;
  return archive.continuous?.find(row => row.tag === tag) ?? false;
}

export function reviewLink(to, archive, run) {
  const link = node('a', to === 'host' ? '查看 Host 会话 ' + run.tag : '查看生成核查中的整程连跑', 'text hs-link');
  link.href = ['#', to, run.tag, archive.manifest_sha256, archive.hal_review_sha256].join('/');
  const text = node('p', 'M7 配对 RX' + run.rx + ' · 整程报告、' + run.positions + ' 个位置与 ' +
    run.generated + ' 次选词一致。');
  text.append(link);
  return text;
}

function metric(title, value, text) {
  const box = node('div');
  box.append(node('dt', title), node('dd', value), node('small', text));
  return box;
}

function progress(row, archive) {
  const line = node('section', null, 'panel hs-progress');
  const head = node('div', null, 'hs-line');
  const badge = node('span', states[row.state], 'hs-badge');
  badge.dataset.state = row.state;
  head.append(node('h2', heading(row)), badge);
  const p = row.progress, saved = row.saved, review = row.receipt;
  const chart = node('div', null, 'hs-chart');
  for (const [title, value, style] of [['日志已记录', p?.positions, 'position'], ['快照已落盘', saved?.positions, 'snapshot']]) {
    const bar = node('progress');
    bar.max = 512;
    bar.value = value ?? 0;
    bar.setAttribute('aria-label', title);
    bar.setAttribute('aria-valuetext', value == null ? '未知' : value + ' / 512');
    const group = node('div', null, 'hs-line ' + style);
    group.append(node('span', title), bar, node('strong', number(value) + ' / 512'));
    chart.append(group);
  }
  const stage = node('dl', null, 'hs-metrics');
  const last = !p ? '—' : '位置 ' + p.position;
  stage.append(
    metric('最新日志 · 从 0 计', last, p ? '本步 ' + number(p.last_batches) + ' 批' : '无完整位置'),
    metric('累计工作批次', number(p?.batches), '不含 16 个启动帧'),
    metric('已选词元', p ? p.generated + ' / 508' : '—',
      p ? (p.position < 4 ? '首选参考 ' : '最近选中 ') + p.top1 : '等待日志'),
    metric(row.mode === 'hal' ? '关联 C 对照记录' : '独立核对记录',
      review ? review.positions + ' 步' : labels[row.review],
      review ? number(review.verified_binary32) + ' 项记录' : '未作数值结论'));
  line.append(head, chart, stage);
  const note = node('p', null, 'hs-footnote');
  note.append(node('span', archive ? '归档记录截止 ' + stamp(row.ended_ms) : '日志更新时间 ' + stamp(p?.modified_ms)),
    node('span', '', 'hs-age'));
  line.append(note);
  return line;
}

function notices(row) {
  const lines = [];
  if (row.log === 'invalid') lines.push('来源或事件无效，无法确认进度。');
  if (row.log === 'partial') lines.push('末行未写完，仅显示已有完整位置。');
  if (row.state === 'stale') lines.push('10 分钟未见新位置。当前运行状态未知，不据此推断节点故障。');
  if (row.state === 'clock') lines.push('来源时间晚于管理服务，无法确认时效。');
  if (row.state === 'unavailable' || row.state === 'missing') lines.push('运行目录或必需文件不可读，相关观测已撤下。');
  if (row.snapshot === 'invalid') lines.push('快照与日志或累计计数不符，已撤下节点数据。');
  if (row.closure === 'aborted') lines.push('退出码 ' + row.exit_code + '，没有完整关闭记录。');
  if (row.closure === 'invalid') lines.push('退出记录与整程报告不一致，无法确认关闭。');
  if (row.state === 'absent') lines.push('本机已无该会话记录。');
  if (row.review === 'invalid') lines.push('核对报告未能与本次记录绑定，已撤下相应结论。');
  if (row.peer === 'different') lines.push('与配对调度的 ' + row.precision.toUpperCase() + ' 宿主 C 记录不符，不能外推。');
  const fragment = document.createDocumentFragment();
  if (lines.length) fragment.append(node('p', lines.join(' '), 'hs-warn'));
  return fragment;
}

function nodes(row) {
  const card = node('section', null, 'panel hs-nodes'), saved = row.saved;
  const top = node('div', null, 'hs-line');
  top.append(node('h2', '四节点累计观测'), node('span',
    saved ? '位置 0–' + (saved.positions - 1) : '暂无快照', 'hs-tag'));
  card.append(top);
  const lag = (row.progress?.positions ?? 0) - (saved?.positions ?? 0);
  if (lag > 0) card.append(node('p', '日志另有 ' + lag + ' 步未计入下表。快照每 16 步发布一次。'));
  const list = node('div', null, 'hs-table');
  for (let i = 0; i < 4; i++) {
    const item = saved?.nodes[i];
    const line = node('div');
    line.append(node('strong', '节点 0' + i), node('span', '端点 ' + i + ' / ' + (i+128)));
    const values = node('dl');
    for (const [key,label] of [['frames','节点帧'],['control','控制帧'],['dma_commits','DMA 提交'],
      ['dma_segments','DMA 分段'],['load_bytes','读取（B）'],['store_bytes','写入（B）']]) {
      values.append(node('dt', label), node('dd', number(item?.[key])));
    }
    line.append(values);
    list.append(line);
  }
  card.append(list, node('p', (row.mode === 'hal' ?
    '四个 M7 软件实例，RX' + row.rx + ' 与外设页模拟。' : '四个宿主 C 固件实例。') +
    '节点帧来自逻辑端点 0–3，控制帧来自 128–131。计数来自同一快照，无法判断当前占用、温度或通信健康。'));
  return card;
}

function source(row, archive) {
  const section = node('section', null, 'panel hs-source');
  section.append(node('h2', '来源与边界'));
  const dl = node('dl');
  const pair = (name,value) => dl.append(node('dt', name), node('dd', value));
  if (archive) {
    const info = node('p', null, 'hs-archive');
    info.append(node('strong', archive.expected_matched ? '清单与指定摘要一致' : '归档内部一致，未指定外部摘要'),
      node('span',' · SHA-256'), node('code', archive.manifest_sha256));
    section.append(info);
    pair('模型', 'SmolLM2-135M · ' + row.name);
  }
  const run = archive?.continuous?.find(r => r.tag === row.tag && r.report_sha256 === row.report_sha256);
  if (run) section.append(reviewLink('feedback', archive, run));
  pair('会话', row.tag + ' · 流式归一化');
  pair('开始', stamp(row.began_ms));
  pair('进程关闭', labels[row.closure] + (row.ended_ms ? ' · ' + stamp(row.ended_ms) : ''));
  if (row.mode === 'hal') {
    pair('本机逐步对照', row.peer === 'aligned' ? '与 ' + row.precision.toUpperCase() +
      (row.saved ? ' 配对 C 的位置及对应快照一致' : ' 配对 C 的位置日志一致') :
      row.peer === 'different' ? '记录不一致' : '未取得可比的 C 记录');
  }
  section.append(dl, node('p', '日志的前 5 步读取提示，第 5 步首次选词，最后一次选词不回送。' +
    '关闭要求 512 步、32 份快照、完整报告和正常退出。'));
  const details = node('details');
  details.append(node('summary', '查看关联摘要 · SHA-256'));
  for (const [key, digest] of [['运行来源',row.origin_sha256],['映像',row.image_sha256],
    ['最新位置',row.progress?.sha256],['累计回读',row.saved?.checkpoints_sha256],
    ['整程报告',row.report_sha256],['核对报告',row.receipt?.sha256],
    ['HAL 审核索引', run && archive.hal_review_sha256]]) {
    if (digest) details.append(node('span', key),node('code', digest));
  }
  if (row.origin_sha256) section.append(details);
  const origin = archive ? '启动时校验并固定八路记录，未复读原始回读字节。' :
    '本机动态文件，未登记外部摘要，未复读原始回读字节。';
  section.append(node('p', origin +
    '核对项数来自独立报告，墙钟时间用于判断新旧，不代表实板性能或验收通过。'));
  return section;
}

let previous, service;
export function showHost(snapshot, online, now) {
  const rows = snapshot.host_sessions, selector = byId('host-select');
  const archive = snapshot.host_archive;
  byId('host-scope').textContent = archive ?
    'SmolLM2-135M · 八路闭合归档 · 软件模拟 · 未接实板' : '四节点软件运行 · 仅观察 · 未接实板';
  const content = byId('host-content'), warning = byId('host-offline');
  warning.hidden = online;
  warning.textContent = '管理服务已断开，仅保留上次收到的记录。';
  const target = reviewTarget(archive);
  if (target === false) {
    if (content.querySelector('.hs-mismatch')) return;
    byId('host-picker').hidden = true;
    byId('host-revision').textContent = '';
    content.replaceChildren(node('p', '当前未载入链接对应的联合归档。请从导航重新打开 Host 会话。', 'panel hs-warn hs-mismatch'));
    previous = service = null;
    return;
  }
  byId('host-picker').hidden = !rows;
  if (!rows) {
    if (service !== snapshot.service_id || previous) {
      const empty = node('section', null, 'panel hs-empty');
      empty.append(node('h2', '未载入 Host 会话'), node('p', '在 Linux 启动管理服务时指定本地稳态会话目录。'),
        node('code', 'node apps/manager/server.mjs --host-session <会话根目录>'),
        node('p', '查看已关闭的八路归档时，可另选静态入口。'),
        node('code', 'node apps/manager/server.mjs --host-archive <归档目录>'));
      content.replaceChildren(empty);
      byId('host-revision').textContent = '';
      service = snapshot.service_id;
      previous = null;
    }
    return;
  }
  const choices = rows.filter(r => r.state !== 'absent' || r.tag === selector.value);
  byId('host-picker').hidden = !choices.length;
  if (!choices.length) {
    if (service !== snapshot.service_id || previous) {
      content.replaceChildren(node('section', '尚未发现已登记的会话。', 'panel hs-empty'));
      byId('host-revision').textContent = '';
    }
    service = snapshot.service_id;
    previous = null;
    return;
  }
  if (service !== snapshot.service_id || !previous || (target && selector.value !== target.tag) ||
      selector.options.length !== choices.length ||
      choices.some((row,i) => selector.options[i].value !== row.tag)) {
    const selected = target?.tag ?? selector.value;
    selector.replaceChildren(...choices.map(r => new Option(heading(r),r.tag)));
    selector.value = choices.find(r => r.tag === selected)?.tag ?? choices[0].tag;
    service = snapshot.service_id;
    previous = null;
  }
  const row = rows.find(r => r.tag === selector.value);
  selector.onchange = () => {
    if (target) history.replaceState(null, '', '#/host');
    showHost(snapshot, online, now);
  };
  if (previous !== row) {
    const view = node('div', null, 'hs-grid');
    view.append(nodes(row), source(row, archive));
    const same = previous?.tag === row.tag;
    const expanded = same && content.querySelector('details')?.open;
    const focused = same && document.activeElement === content.querySelector('summary');
    content.replaceChildren(progress(row, archive), notices(row), view);
    const details = content.querySelector('details');
    if (expanded && details) details.open = true;
    if (focused) (details?.querySelector('summary') ?? selector).focus({ preventScroll: true });
    byId('host-revision').textContent = '服务 ' + service.slice(0,8) + ' · 会话修订 ' + row.revision;
    previous = row;
  }
  const badge = content.querySelector('.hs-badge');
  badge.dataset.state = online ? row.state : 'offline';
  badge.textContent = online ? states[row.state] : '离线保留';
  const age = now - row.progress?.modified_ms;
  content.querySelector('.hs-age').textContent = !online ? '离线保留' :
    row.state === 'closed' ? '已结束日志' : age >= 0 ? Math.floor(age / 1000) + ' 秒前' : '时效未知';
}
