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
      this.check({});
    };
    $('#close-configuration').onclick = () => $('#configuration').close();
    $('#reset-configuration').onclick = () => this.check({});
    $('#check-configuration').onclick = () => this.check(this.settings());
    $('#settings').onchange = () => this.invalidate('待检查');
    $('#export-configuration').onclick = () => this.download();
  }

  update(revision, online) {
    this.revision = revision;
    this.online = online;
    this.controls();
  }

  controls() {
    const disabled = this.pending || !this.online;
    $('#open-configuration').disabled = disabled;
    $('#reset-configuration').disabled = disabled;
    $('#check-configuration').disabled = disabled;
    $('#export-configuration').disabled = !this.report;
    for (const select of document.querySelectorAll('#settings select')) select.disabled = disabled;
  }

  invalidate(message) {
    this.report = null;
    $('#resources').replaceChildren();
    $('#config-status').textContent = message;
    $('#config-status').className = '';
    $('#config-error').hidden = true;
    $('#config-result').hidden = true;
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

  async check(settings) {
    this.pending = true;
    this.invalidate('检查中…');
    try {
      const result = await this.api('/firmware/preview', {
        mode: 'mock', inventory_revision: this.revision, settings,
      });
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
    $('#config-status').textContent = '配置通过';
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

  download() {
    if (!this.report) return;
    const file = new Blob([JSON.stringify(this.report, null, 2)], { type: 'application/json' });
    const link = el('a');
    link.href = URL.createObjectURL(file);
    link.download = `h723-lab-preview-${this.report.input_sha256.slice(0, 12)}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
}
