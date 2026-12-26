const path = '/firmware/cubemx-rebuild';
const phaseLabel = {
  starting: '准备私有目录', generating: 'CubeMX 生成与编译', linking: '命令工程编译与链接',
  checking: '复核归档与产物', done: '已核对',
};
const errors = {
  BUSY: '同一工作树另有生成任务，请稍后重试。', LOW_SPACE: '输出磁盘空间不足，需要至少 1 GiB 可用空间。',
  TIMEOUT: '当前阶段超过 450 秒，已终止。', STOPPED: '服务停止，当前阶段已终止。',
  UNBOUND_ARTIFACT: '报告、资源或产物未通过核对，不能确认结果。',
  TOOL_FAILED: '本机工具未完成此阶段。可在服务器任务目录查看日志。',
};
const names = {
  vendor_tree_sha256: '厂商源码', identity_sha256: '命令身份', vectors_sha256: '测试向量',
  build_id: '构建标识', bin_sha256: 'BIN', hex_sha256: 'HEX', elf_sha256: 'ELF',
  source_tree_sha256: '完整源码树', evidence_sha256: '资源报告',
};
function el(tag, value, cls) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  if (cls) node.className = cls;
  return node;
}

function comparison(result) {
  const card = el('div', null, 'rebuild-result');
  const status = el('div', null, 'rebuild-checks');
  function check(label, match) {
    const badge = el('span', label + (match ? ' 一致' : ' 有差异'));
    badge.classList.toggle('different', !match);
    status.append(badge);
  }
  check('资源', result.resources_match);
  for (const row of result.fingerprints) if (row.required) check(names[row.key], row.match);
  const details = el('details', null, 'rebuild-files');
  details.append(el('summary', '查看摘要对比 · SHA-256'),
    el('p', '左为归档，右为此次输出。完整源码树、资源报告和 ELF 可受目录影响，不计入一致性结论。'));
  const grid = el('div');
  grid.append(el('b', '项目'), el('b', '归档'), el('b', '此次重建'));
  for (const row of result.fingerprints) {
    const caption = el('span', names[row.key]);
    if (!row.match) caption.append(el('small', row.required ? '差异' : '差异 · 参考'));
    grid.append(caption, el('code', row.before), el('code', row.after));
  }
  details.append(grid, el('p', '登记输入模板 · ' + result.input_sha256));
  card.append(status, el('p', `Flash ${result.flash_bytes.toLocaleString('en-US')} B · ${result.warnings} 条警告 · ${result.offline_catalog_errors} 条离线目录错误`),
    el('p', '已链接并复核新产物。此次未做模拟启动、烧录或实板检查。'), details);
  return card;
}

export class RebuildPanel {
  constructor({ api, initial, revision, serviceId, preview, load }) {
    this.api = api;
    this.revision = revision;
    this.serviceId = serviceId;
    this.preview = preview;
    this.load = load;
    this.data = initial;
    this.panel = el('section', null, 'rebuild');
    this.panel.setAttribute('aria-label', 'Linux 离线重建');
    this.schedule();
  }

  close() {
    this.closed = true;
    clearTimeout(this.timer);
  }

  select(baseline) {
    this.baseline = baseline;
    this.render();
    return this.panel;
  }

  schedule() {
    clearTimeout(this.timer);
    if (this.data.busy && !this.closed) this.timer = setTimeout(() => this.read(), 1000);
  }

  async read(request) {
    if (this.closed || this.pending) return;
    this.pending = true;
    if (request) this.render();
    clearTimeout(this.timer);
    try {
      const response = await this.api(path, request);
      if (this.closed) return;
      if (!response.enabled || response.service_id !== this.serviceId || response.mode !== 'mock') {
        throw new Error('服务已切换，请重读报告');
      }
      this.data = response;
      this.pending = false;
      this.render();
      this.schedule();
    } catch (error) {
      if (this.closed) return;
      this.pending = false;
      // A lost POST response is ambiguous. Read current status explicitly
      // before allowing another start. Never automatically resubmit a build.
      const again = el('button', '读取任务状态', 'text');
      again.onclick = () => this.read();
      this.panel.replaceChildren(el('strong', '重建状态未确认'), el('p', error.code ? error.message :
        '未收到有效响应。请先核对任务状态。'), again);
    }
  }

  describe(job, match) {
    if (!match && job.status !== 'running') {
      return el('p', `最近一次任务为 RX${job.rx_stream}。切换到对应归档查看结果。`);
    }
    const detail = el('div', null, 'rebuild-job');
    detail.dataset.status = job.status;
    const title = {
      running: phaseLabel[job.phase], failed: phaseLabel[job.phase] + '未完成',
      matched: '镜像及必要字段一致', different: '重建完成，存在差异',
    }[job.status];
    const titleRow = el('div', null, 'rebuild-line');
    titleRow.append(el('strong', 'RX' + job.rx_stream + ' · ' + title));
    const seconds = (job.updated_ms - job.started_ms) / 1000;
    if (job.status !== 'running') titleRow.append(el('span', '用时 ' + seconds.toFixed(1) + ' 秒'));
    detail.append(titleRow);
    if (job.status === 'running') {
      const progress = el('progress');
      progress.setAttribute('aria-label', '正在重新生成工程');
      detail.append(progress, el('p', '离开页面不会中止任务。返回本页可继续查看。'));
    } else if (job.error) detail.append(el('p', errors[job.error]));
    else detail.append(comparison(job.result));
    if (!['BUSY', 'LOW_SPACE'].includes(job.error)) {
      detail.append(el('small', '服务器任务目录 · build/webui-cube-' + job.job_id));
    }
    return detail;
  }

  render() {
    const { busy, job, rx_streams: streams, ticket } = this.data;
    const settings = this.baseline.settings;
    const rx = settings.rx_stream;
    const info = el('div', null, 'rebuild-line');
    info.append(el('strong', 'Linux 离线重建'), el('small', '锁定模板 · 命令节点 0'));
    this.panel.replaceChildren(info);
    if (job) this.panel.append(this.describe(job, rx === job.rx_stream));
    if (this.pending) return this.panel.append(el('p', '正在核对预览与确认记录…'));
    if (busy) {
      if (!job || job.status !== 'running') this.panel.append(el('p', '本机任务正在启动…'));
      return;
    }
    if (!streams.includes(rx)) return this.panel.append(el('p', '此归档不可用于固定样例重建。'));
    const same = this.preview && !this.preview.ioc &&
      Object.entries(settings).every(([key, value]) => this.preview.settings[key] === value);
    if (!same) {
      const load = el('button', '检查 RX' + rx + ' 原生样例', 'button');
      load.onclick = () => this.load(settings);
      const line = el('div', null, 'rebuild-line');
      line.append(el('p', '先核对原生配置，再返回本页。导入的 .ioc 不参与生成。'), load);
      this.panel.append(line);
      return;
    }
    const line = el('div', null, 'rebuild-line');
    const label = el('label');
    const confirm = el('input');
    confirm.type = 'checkbox';
    label.append(confirm, el('span', `确认在服务器生成 RX${rx} / TX1 私有工程，不连接设备`));
    const button = el('button', '重建并对比', 'button primary');
    button.disabled = true;
    confirm.onchange = () => { button.disabled = !confirm.checked; };
    button.onclick = () => {
      if (!confirm.checked || !ticket || !this.panel.contains(button)) return;
      this.read({
        mode: 'mock', inventory_revision: this.revision, service_id: this.serviceId, confirmed: true, ticket,
        expected_input_sha256: this.preview.input_sha256, rx_stream: rx,
      });
    };
    line.append(label, button);
    this.panel.append(line);
  }
}
