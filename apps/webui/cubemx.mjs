const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const num = n => n.toLocaleString('en-US');
const address = n => '0x' + n.toString(16).toUpperCase().padStart(8, '0');

function badge(label, status, verified = false) {
  const line = el('div', null, verified ? 'cube-checked' : '');
  line.append(el('span', label), el('strong', status));
  return line;
}
function facts(rows) {
  const body = el('dl', null, 'cube-facts');
  for (const [label, value] of rows) body.append(el('dt', label), el('dd', value));
  return body;
}
function section(label, ...nodes) {
  const card = el('details', null, 'cube-section');
  card.append(el('summary', label), ...nodes);
  return card;
}
function identity(data, candidate) {
  const fields = Object.entries(data.settings);
  const same = candidate && fields.every(([key, value]) => candidate.settings[key] === value);
  const exact = same && candidate.ioc?.sha256 === data.ioc.sha256 && candidate.ioc.bytes === data.ioc.bytes;
  const box = el('div', null, 'cube-origin');
  const text = !candidate ? '尚未选择候选配置。可在导入页分析 .ioc 后与本报告比较。'
    : exact ? '当前 .ioc 的文件摘要与七项配置均匹配此报告。'
    : !same ? '当前候选配置不同。以下归档仅适用于报告内的样例。'
    : candidate.ioc ? '七项配置相同，.ioc 原文摘要不同。此报告无法验证当前文件。'
    : '原生预览的七项配置相同。尚未核对 .ioc 文件。';
  box.append(el('strong', data.part + ' · ' + data.package + ' · CubeMX ' + data.cube), el('p', text));
  box.dataset.match = exact ? 'exact' : same ? 'settings' : candidate ? 'different' : 'none';
  return box;
}

function pins(data) {
  const grid = el('div', null, 'cube-pins');
  for (const pin of data.pin_table) {
    const row = el('div', null, pin.selected ? 'used' : '');
    row.append(el('strong', pin.pin + ' · ' + pin.package_pin), el('span', pin.signal + (pin.af ? ' · AF' + pin.af : '')),
      el('small', pin.selected ? '已选' : '候选'));
    grid.append(row);
  }
  return section('封装引脚 · ' + data.pin_table.length + ' 项', grid);
}

function bus(data) {
  const options = data?.pin_options;
  if (!options?.length) return el('p', '未提供独立数据口引脚候选，协议尚未确认。');
  const blocked = options.filter(row => row.blocked).length;
  const note = el('p', `仅为芯片复用候选，${blocked} 项受限。未选择控制器、管理端口、MDMA 通道或总线时钟，未确认接线、物理协议与带宽。`);
  const grid = el('div', null, 'cube-pins cube-options');
  const label = { analog: '模拟开关未核验', occupied: '资源受限' };
  for (const option of options) {
    const row = el('div', null, option.blocked ? 'blocked' : '');
    row.append(el('strong', option.pin + ' · ' + option.package_pin),
      el('span', option.signal.slice('OCTOSPIM_'.length) + ' · AF' + option.af),
      el('small', label[option.blocked] ?? '未分配'));
    grid.append(row);
  }
  return section('OCTOSPIM 复用候选 · ' + options.length + ' 项，数据口未定', note, grid);
}

function reportChoices(reports, candidate, rebuild) {
  const panel = el('div');
  const row = el('div', null, 'cube-choices');
  const content = el('div');
  const buttons = reports.map(report => el('button', 'DMA1 · RX ' + report.settings.rx_stream));
  function choose(i) {
    buttons.forEach((button, n) => button.setAttribute('aria-pressed', String(i === n)));
    content.replaceChildren(cubeEvidence(reports[i], candidate, rebuild));
  }
  buttons.forEach((button, i) => { button.onclick = () => choose(i); });
  row.append(...buttons);
  panel.append(row, content);
  const file = reports.findIndex(r => r.ioc.sha256 === candidate?.ioc?.sha256);
  const chosen = reports.findIndex(r => r.settings.rx_stream === candidate?.settings?.rx_stream);
  choose(file >= 0 ? file : Math.max(chosen, 0));
  return panel;
}

const faultName = {
  partition: '分区', boost: '升频', dcache: '数据缓存', icache: '指令缓存', mpu: 'MPU', supply: '供电',
  vos_timeout: 'VOS 超时', hse_timeout: 'HSE 超时', overflow: '溢出', tx_timeout: '发送超时',
  uart_overrun: '串口接收溢出', rx_transfer_error: 'RX 传输错误', tx_transfer_error: 'TX 传输错误',
};
function bootSection(boot) {
  const labels = entries => entries.map(key => faultName[key]).join('、') || '无记录';
  return section('模拟外设启动 · ' + num(boot.frames) + ' 帧，命令自检通过', facts([
    ['模拟内核', boot.cpu_model_verified ? boot.cpu_model + ' 已核验 · ' + boot.double_probe : '旧版报告 · 内核未核验'],
    ['模拟计数', `SysTick ${num(boot.ticks)} 次 · RX 环形 DMA 回绕 ${num(boot.turns)} 次`],
    ['共同故障检查', labels(boot.faults)],
    ['本路故障检查', labels(boot.stream_faults)],
  ]), el('p', '本结果来自 synthetic_mmio 的模拟外设。未连接物理串口，不代表真实芯片时钟或启动表现。'));
}

export function cubeEvidence(data, candidate, rebuild) {
  if (data.reports) return reportChoices(data.reports, candidate, rebuild);
  const card = el('div', null, 'cube-report');
  if (!data.available) {
    card.append(el('strong', '未载入 Linux CubeMX 证据'),
      el('p', '可在启动本机服务时指定已生成的离线报告目录。网页不调用生成器、交叉编译器、探针或烧录器。'),
      el('code', 'node apps/manager/server.mjs --cubemx-report <报告目录>'));
    return card;
  }
  const s = data.settings, command = data.command;
  const linked = command?.status === 'linked_only';
  const status = el('div', null, 'cube-stages');
  status.append(badge('资源生成', '已核对', true),
    badge('ELF 链接', linked ? '已链接' : command ? '未绑定' : '无报告', linked),
    badge('模拟启动', data.boot ? data.boot.cpu_model_verified ? 'M7 自检通过' : '内核未核验' : '无报告',
      !!data.boot?.cpu_model_verified), badge('实板验证', '未验证'));
  card.append(identity(data, candidate));
  if (rebuild) card.append(rebuild.select(data), el('strong', '原有归档 · RX' + s.rx_stream));
  card.append(status);
  if (command && !linked) card.append(el('p', '编译报告缺少与资源文件的摘要绑定，未采用其链接结果。', 'cube-caution'));
  if (!data.source_complete) {
    card.append(el('p', 'SysTick 时基源码缺项。不能确认命令运行时可启动。', 'cube-caution'));
  }
  const core = facts([
    ['串口与速率', `USART3 · ${num(s.baud)} baud · 超时 ${s.timeout_ms} ms`],
    ['引脚与 DMA1', `RX ${s.rx_pin} / Stream ${s.rx_stream} · TX ${s.tx_pin} / Stream ${s.tx_stream}`],
    ['标称时钟', `CPU ${data.cpu_hz / 1e6} MHz · ${s.uart_source} ${data.uart_hz / 1e6} MHz`],
    ['源码时基', data.source_complete ? 'SysTick · 8 项源码检查通过' : '缺少 ' + data.missing.length + ' 项源码检查'],
    ['生成检查', `HAL ${data.hal_checks} 项 · Arm ${data.arm_checks} 项 · 原生差异 ${data.native_differences} 项`],
    ['生成日志', `${data.warnings} 条警告 · ${data.offline_catalog_errors} 条离线目录错误`],
    ['软件包', data.firmware + ' · ' + data.db],
  ]);
  card.append(core, el('p', '这里只读核对现有归档。HAL 时基的源码检查不能证明已在芯片上运行。', 'cube-note'));
  if (linked) {
    const memory = facts([
      ['目标', '命令节点 0 · ' + command.ops.join(' / ')],
      ['Flash', num(command.flash_bytes) + ' B'],
      ['RAM 数据与 BSS', num(command.ram_data_bss_bytes) + ' B'],
      ['栈堆后 DTCM 余量', num(command.dtcm_free_after_stack_heap) + ' B'],
      ['命令入口', address(command.command_entry)],
      ['诊断地址', address(command.diagnostic_address)],
      ['中断向量', 'SysTick、USART3 与两个 DMA 流已在报告中核对'],
    ]);
    card.append(section('命令运行时 · 链接与地址', memory,
      el('p', '仅限六条命令，不含独立数据口与推理。未写入设备。')));
  }
  if (data.boot) card.append(bootSection(data.boot));
  card.append(pins(data), bus(data.data_candidates));
  const hashes = [
    ['输入 .ioc', data.ioc.sha256], ['资源文件', data.evidence_sha256],
  ];
  if (linked) hashes.push(['链接报告', data.command_sha256], ['构建标识', command.build_id],
    ['ELF', command.elf_sha256], ['BIN', command.bin_sha256]);
  if (data.boot) hashes.push(['模拟启动报告', data.boot.report_sha256]);
  card.append(section('摘要与构建标识', facts(hashes),
    el('p', '各报告的 SHA-256 由本机服务计算。输入与产物摘要取自报告，网页未读取 ELF 或镜像。')));
  return card;
}
