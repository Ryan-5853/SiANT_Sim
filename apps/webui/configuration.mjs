import { cubeEvidence } from './cubemx.mjs';
import { reviewPicker } from './resource-review.mjs';
import { RebuildPanel } from './cubemx-builds.mjs';

const $ = selector => document.querySelector(selector);
const labels = {
  tx_pin: '发送引脚 TX', rx_pin: '接收引脚 RX', tx_stream: 'TX · DMA1', rx_stream: 'RX · DMA1',
  uart_source: '串口时钟源', baud: '目标波特率', timeout_ms: '帧超时',
};
const el = (tag, value) => {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = String(value);
  return node;
};
const show = value => {
  if (value == null) return '未分配';
  if (Array.isArray(value)) return value.join('、');
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
};
const optionLabel = (key, value) => {
  if (key.endsWith('_stream')) return 'Stream ' + value;
  if (key === 'timeout_ms') return value + ' ms';
  if (key === 'baud') return value.toLocaleString('en-US');
  return value;
};

export class Configuration {
  pending = false;
  report = null;

  constructor(api) {
    this.api = api;
    $('#open-configuration').disabled = true;
    $('#open-configuration').onclick = () => {
      $('#configuration').showModal();
      // Recheck the last native selection, so a background RX2 build still
      // has the matching preview on reopen. Imported text is never reused.
      this.mode(false, this.report && !this.report.ioc ? this.report.settings : {});
    };
    $('#close-configuration').onclick = () => $('#configuration').close();
    $('#configuration').onclose = () => {
      $('#ioc-file').value = '';
      this.showEvidence(false);
    };
    $('#cube-tab').onclick = $('#cube-reload').onclick = () => this.showEvidence(true);
    $('#native-tab').onclick = () => this.mode(false);
    $('#ioc-tab').onclick = () => this.mode(true);
    $('#choose-ioc').onclick = () => $('#ioc-file').click();
    $('#ioc-file').onchange = () => this.invalidate('待分析');
    $('#ioc-analyze').onclick = () => this.check(null);
    $('#ioc-sample').onclick = () => {
      $('#ioc-file').value = '';
      this.check(null, true);
    };
    $('#adopt-ioc').onclick = () => this.mode(false, this.report.settings, this.report.input_sha256);
    $('#export-project').onclick = () => this.downloadProject();
    $('#reset-configuration').onclick = () => this.check({});
    $('#check-configuration').onclick = () => this.check(this.settings());
    $('#settings').onchange = () => this.invalidate('待检查');
    $('#export-configuration').onclick = () => this.download();
  }

  async showEvidence(active) {
    this.build?.close();
    this.build = null;
    this.reviewing = active;
    $('.cube-head h3').textContent = '已归档的离线检查';
    $('#cube-view').hidden = !active;
    $('#configuration .toolbar .sim').textContent = active ? '只读归档 · 离线' : '合成样例 · 离线';
    $('#config-editor').hidden = active;
    $('#cube-tab').setAttribute('aria-pressed', String(active));
    $('#native-tab').setAttribute('aria-pressed', String(!active && !this.importing));
    $('#ioc-tab').setAttribute('aria-pressed', String(!active && !!this.importing));
    $('#configuration').scrollTop = 0;
    const outlet = $('#cube-content');
    this.readVersion = (this.readVersion ?? 0) + 1;
    const version = this.readVersion;
    if (!active) return outlet.replaceChildren();
    outlet.replaceChildren(el('p', '正在读取本机归档…'));
    try {
      const [data, initial] = await Promise.all([
        this.api('/firmware/cubemx-report'), this.api('/firmware/cubemx-rebuild'),
      ]);
      if (version !== this.readVersion) return;
      if (data.service_id !== this.service || data.mode !== 'mock' || !this.online) throw new Error();
      if (initial.enabled) {
        if (initial.service_id !== this.service || initial.mode !== 'mock') throw new Error();
        this.build = new RebuildPanel({
          api: this.api, initial, revision: this.revision, serviceId: this.service, preview: this.report,
          load: settings => this.mode(false, settings),
        });
        $('#configuration .toolbar .sim').textContent = '锁定样例 · 离线';
        $('.cube-head h3').textContent = '归档与工程重建';
      }
      const evidence = cubeEvidence(data, this.report, this.build);
      const current = () => version === this.readVersion && this.online && this.service === data.service_id;
      outlet.replaceChildren(data.resource_index_sha256
        ? reviewPicker(this.api, current, data, this.report, evidence) : evidence);
    } catch {
      if (version === this.readVersion) outlet.replaceChildren(el('p', '证据不可用或管理服务已切换，请重新读取。'));
    }
  }

  mode(importing, settings = {}, expected = null) {
    const preserve = this.reviewing && importing === this.importing && !expected && !Object.keys(settings).length;
    this.showEvidence(false);
    if (preserve) return;
    this.importing = importing;
    $('#native-tab').setAttribute('aria-pressed', String(!importing));
    $('#ioc-tab').setAttribute('aria-pressed', String(importing));
    $('#ioc-source').hidden = !importing;
    $('#ioc-file').value = '';
    $('#config-caption').textContent = importing
      ? '管理服务只读分析字段，未调用 CubeMX。候选配置需在原生面板复核。'
      : '可导出合成板配置与原生工程源码。此处不编译、不连接设备，也不更改更新任务。';
    $('#check-configuration').hidden = $('#reset-configuration').hidden = importing;
    $('#export-project').hidden = importing;
    $('#adopt-ioc').hidden = !importing;
    $('#settings').replaceChildren();
    if (importing) this.invalidate('待分析');
    else this.check(settings, false, expected);
  }

  update(revision, online, service) {
    const restarted = this.service && service !== this.service;
    this.revision = revision;
    this.service = service;
    this.online = online;
    if (restarted) this.invalidate('服务已切换，请重新检查');
    if (this.reviewing && (!online || restarted)) {
      this.build?.close();
      this.readVersion++;
      $('#cube-content').replaceChildren(el('p', '管理服务失联或已切换。恢复后请重读报告。'));
    }
    this.controls();
  }

  controls() {
    const disabled = this.pending || !this.online;
    $('#open-configuration').disabled = disabled;
    $('#reset-configuration').disabled = disabled;
    $('#check-configuration').disabled = disabled;
    $('#export-configuration').disabled = !this.report;
    $('#native-tab').disabled = $('#ioc-tab').disabled = disabled;
    $('#cube-tab').disabled = $('#cube-reload').disabled = disabled;
    $('#choose-ioc').disabled = $('#ioc-file').disabled = $('#ioc-sample').disabled = disabled;
    $('#ioc-analyze').disabled = disabled || !$('#ioc-file').files.length;
    $('#adopt-ioc').disabled = disabled || !this.report?.ioc;
    $('#export-project').disabled = disabled || this.importing || !this.report;
    for (const select of document.querySelectorAll('#settings select')) select.disabled = disabled || this.importing;
  }

  invalidate(message) {
    this.report = null;
    $('#resources').replaceChildren();
    $('#config-status').textContent = message;
    $('#config-status').className = '';
    $('#config-error').hidden = true;
    $('#config-result').hidden = true;
    $('#ioc-filename').textContent = $('#ioc-file').files[0]?.name ?? '尚未选择';
    $('#ioc-report').hidden = true;
    $('#ioc-report').replaceChildren();
    $('#configuration .config-grid').hidden = this.importing;
    $('#export-project').textContent = '下载工程 ZIP';
    for (const select of document.querySelectorAll('#settings select')) select.removeAttribute('aria-invalid');
    this.controls();
  }

  settings() {
    const settings = {};
    for (const select of document.querySelectorAll('#settings select')) {
      settings[select.name] = select.dataset.type === 'number' ? Number(select.value) : select.value;
    }
    return settings;
  }

  async source(sample) {
    if (sample) return { sample: 'h723-lab' };
    const file = $('#ioc-file').files[0];
    if (!file || !file.name.toLowerCase().endsWith('.ioc')) throw new Error('请选择 .ioc 文件');
    if (file.size > 128 * 1024) throw new Error('.ioc 文件不能超过 128 KiB');
    try {
      const ioc = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer());
      return { ioc };
    } catch { throw new Error('请使用 UTF-8 编码的 .ioc 文本'); }
  }

  async check(settings, sample = false, expected = null) {
    this.pending = true;
    this.invalidate('检查中…');
    const owner = this.service;
    try {
      const action = this.importing ? '/firmware/import-ioc' : '/firmware/preview';
      const payload = this.importing ? await this.source(sample) : { settings };
      const result = await this.api(action, {
        mode: 'mock', inventory_revision: this.revision, ...payload,
      });
      if (owner !== this.service) throw new Error('服务已切换，请重新检查');
      if (expected && expected !== result.input_sha256) throw new Error('配置来源已变化，请重新导入后核对');
      this.report = result;
      this.render();
    } catch (error) {
      this.invalidate('检查失败');
      $('#config-status').className = 'invalid';
      const info = $('#config-error');
      info.hidden = false;
      info.replaceChildren(el('strong', error.message));
      if (error.details) {
        const { field, owners, candidates } = error.details;
        info.append(el('p', `${field} · ${error.code}`));
        if (owners?.length) info.append(el('p', '冲突项 ' + owners.join('、')));
        if (candidates?.length) info.append(el('p', '可选值 ' + candidates.join('、')));
        if (error.code === 'TIMEOUT') info.append(el('p', '请提高帧超时，例如 50 ms。'));
        const ids = error.code === 'STREAM_CONFLICT' ? ['rx_stream', 'tx_stream'] :
          error.code === 'TIMEOUT' ? ['timeout_ms'] : error.code === 'BAUD' ? ['baud'] : [];
        for (const key of ids) $(`#config-${key}`)?.setAttribute('aria-invalid', 'true');
      }
    } finally {
      this.pending = false;
      this.controls();
    }
  }

  render() {
    const { settings, choices, resources, changes, resource_changes, input_sha256 } = this.report;
    const form = $('#settings');
    form.replaceChildren();
    for (const [key, title] of Object.entries(labels)) {
      const field = el('label', title);
      const select = el('select');
      select.name = key;
      select.id = 'config-' + key;
      select.dataset.type = typeof settings[key];
      select.setAttribute('aria-label', title);
      for (const value of choices[key]) select.add(new Option(optionLabel(key, value), String(value)));
      select.value = String(settings[key]);
      field.append(select);
      form.append(field);
    }
    $('#configuration .config-grid').hidden = false;
    if (this.report.ioc) this.mapping(this.report.ioc);
    $('#config-status').textContent = this.report.ioc ? '候选可用' : '配置通过';
    $('#config-status').className = 'valid';
    const { uart, clock, dma, memory, flash, gpio_clocks } = resources;
    const rows = [
      ['主频 / 串口时钟', `${clock.cpu_hz / 1e6} / ${clock.uart_hz / 1e6} MHz`],
      ['实际波特率', `${uart.actual_baud.toLocaleString('en-US')} · BRR ${uart.brr}`],
      ['误差上限', `${uart.error_ppm_ceil} ppm · ${uart.format}`],
      ['GPIO 时钟', gpio_clocks.join('、')],
      ['发送 TX', `${uart.tx.pin} / AF${uart.tx.af} · Stream ${dma.tx.stream} · IRQ ${dma.tx.irq_number}`],
      ['接收 RX', `${uart.rx.pin} / AF${uart.rx.af} · Stream ${dma.rx.stream} · IRQ ${dma.rx.irq_number}`],
      ['DMA 缓冲区', `${dma.rx.memory} · RX ${dma.rx.bytes} B / TX ${dma.tx.bytes} B`],
      ['AXI / DTCM 池', `${memory.pools.axi.bytes / 1024} / ${memory.pools.dtcm.bytes / 1024} KiB`],
      ['应用分区', `${flash.bytes / 1024} KiB · 分区 ${memory.partition}`],
    ];
    $('#resources').replaceChildren(...rows.map(([key, value]) => {
      const row = el('div');
      row.append(el('span', key), el('b', value));
      return row;
    }));
    $('#config-result').hidden = false;
    $('#config-diff').open = changes.length > 0;
    $('#change-summary').textContent = changes.length
      ? `与登记样例相比，${changes.length} 项设置变更，${resource_changes.length} 项资源变化`
      : '与登记样例一致';
    const list = $('#changes');
    list.replaceChildren();
    for (const change of [...changes, ...resource_changes]) {
      const row = el('div');
      row.append(el('span', labels[change.field] ?? change.field),
        el('s', show(change.before)), el('span', '→'), el('b', show(change.after)));
      list.append(row);
    }
    $('#config-hash').textContent = '输入 SHA-256 ' + input_sha256;
  }

  mapping(ioc) {
    const panel = $('#ioc-report');
    if (!$('#ioc-file').files.length) $('#ioc-filename').textContent = 'h723-lab.ioc';
    panel.hidden = false;
    const line = el('div');
    line.append(el('strong', `已映射 ${ioc.mapped.length} · 未映射 ${ioc.unmapped.length} · 沿用样例 ${ioc.assumed.length}`),
      el('span', 'CubeMX 生成未核验'));
    panel.append(line, el('small', `${ioc.bytes} B · 文件 SHA-256 ${ioc.sha256}`));
    for (const [title, items, format] of [
      ['映射来源', ioc.mapped, item => `第 ${item.line} 行 · ${item.key} → ${item.field} = ${show(item.value)}`],
      ['未映射字段', ioc.unmapped, item => `第 ${item.line} 行 · ${item.key}`],
      ['沿用样例字段', ioc.assumed, String],
    ]) {
      const rows = el('details');
      const list = el('div');
      rows.append(el('summary', `${title}（${items.length}）`), list);
      rows.ontoggle = () => {
        if (rows.open && !list.childElementCount) {
          list.replaceChildren(...items.map(item => el('p', format(item))));
        }
      };
      panel.append(rows);
    }
  }

  async downloadProject() {
    const report = this.report;
    if (!report || this.importing || this.pending) return;
    this.pending = true;
    this.controls();
    const button = $('#export-project');
    button.textContent = '正在生成…';
    try {
      const archive = await this.api('/firmware/preview-project', {
        mode: 'mock', inventory_revision: this.revision, settings: report.settings, input_sha256: report.input_sha256,
      });
      if ($('#configuration').open && this.report === report) this.save(archive, 'zip');
    } catch (error) {
      this.invalidate('需重新检查');
      $('#config-error').hidden = false;
      $('#config-error').textContent = error.message;
    } finally {
      button.textContent = '下载工程 ZIP';
      this.pending = false;
      this.controls();
    }
  }

  download() {
    if (!this.report) return;
    this.save(new Blob([JSON.stringify(this.report, null, 2)], { type: 'application/json' }), 'json');
  }

  save(file, suffix) {
    const link = el('a');
    link.href = URL.createObjectURL(file);
    link.download = `h723-lab-preview-${this.report.input_sha256.slice(0, 12)}.${suffix}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
}
