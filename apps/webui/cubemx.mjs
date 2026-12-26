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
  ram_operand_corruption: 'RAM 操作数损坏',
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

function ramEvidence(boot) {
  const card = el('div', null, 'cube-ram');
  card.append(el('strong', 'UART 启用前的 RAM 自检 · 只读归档'));
  const ram = boot?.boot_ram;
  if (!ram) card.append(el('p', '镜像含自检代码，缺少模拟启动记录，无法确认自检结果。'));
  else {
    const values = ram.result_bits.map(word => {
      const bytes = new DataView(new ArrayBuffer(4));
      bytes.setUint32(0, word);
      return bytes.getFloat32(0) + '（' + address(word) + '）';
    });
    card.append(el('p', 'Cortex-M7 模拟内核 · 自检通过 · 验证了串口延后启用和操作数损坏故障。'),
      facts([
        ['RAM 收发', `接收 ${ram.received} B · 发送 ${ram.transmitted} B`],
        ['传输与提交', `${ram.segments} 段 · ${ram.commits} 次提交 · ${ram.replayed} 次重放`],
        ['F32 结果', values.join('、')],
      ]));
  }
  card.append(el('p', '仅核对固定样例，未验证物理数据口或实板内存。此工程不提供网页重建。'));
  return card;
}

function ospiEvidence(data) {
  const card = el('div', null, 'cube-report cube-ospi');
  const status = el('div', null, 'cube-stages');
  const binding = data.binding;
  const origin = el('div', null, 'cube-origin');
  origin.append(el('strong', data.part + ' · ' + data.package + ' · Linux CubeMX ' + data.cube),
    el('p', '八线 OSPI 资源实验 · RX' + data.settings.rx_stream + ' · 独立只读归档。当前原生预览和导入文件不参与本次验证。'));
  status.append(badge('资源工程', '已链接', true),
    badge('M7 模型', binding ? binding.double_probe ? '绑定检查通过' : '旧版 · 证据不全' : '无报告',
      !!binding?.double_probe),
    badge('物理协议', '未确定'), badge('实板验证', '未验证'));
  card.append(origin, status, el('p', '未访问外部器件，未测带宽。此配置只说明外设资源分配，无法证明走线、存储器型号或板级通信。', 'cube-caution'));
  if (binding && !binding.resource_digest_bound) card.append(el('p',
    '旧版证据仅通过厂商源码树与 .ioc 摘要关联，未直接绑定资源报告。未记录双精度指令与两次复跑一致性。', 'cube-caution'));
  card.append(facts([
    ['控制器', data.controller + ' · OCTOSPIM P' + data.manager_port + ' · IO0–7 / CLK / NCS · 无 DQS'],
    ['标称总线时钟', `D1HCLK ${data.kernel_hz / 1e6} MHz ÷ ${data.prescaler} = ${data.bus_hz / 1e6} MHz`],
    ['地址位数', data.device_address_bits + ' 位 · 配置值'],
    ['MDMA', '通道 ' + data.mdma_channel + ' · 请求 ' + data.mdma_request + ' · OCTOSPI1_FIFO_TH'],
    ['中断', 'OSPI 与 MDMA 中断均关闭'],
    ['命令串口', 'USART3 · PD9 / PD8 · DMA1 RX' + data.settings.rx_stream + ' / TX1'],
    ['源码与编译', `HAL ${data.hal_checks} 项 · Arm ${data.arm_checks} 项 · SysTick 已核对`],
    ['生成日志', `警告 ${data.warnings} · 导入提示 ${data.import_notices} · 离线目录错误 ${data.offline_catalog_errors}`],
  ]));
  const build = data.resource_build;
  card.append(section('资源工程 · 不含命令运行时', facts([
    ['固件包', data.firmware], ['Flash', num(build.flash_bytes) + ' B'],
    ['数据与 BSS', num(build.ram_data_bss_bytes) + ' B'], ['清洁重建', 'BIN 和 HEX 一致'],
    ['缓存适配器', '仅编译检查'], ['供应商树 SHA-256', data.vendor_tree_sha256],
    ['输入 .ioc', data.seed_sha256], ['生成 .ioc', data.ioc.sha256], ['引脚表', data.pinout_sha256],
    ['资源报告', data.evidence_sha256], ['资源 ELF', build.elf_sha256],
    ['资源 BIN', build.bin_sha256], ['资源 HEX', build.hex_sha256],
  ])), pins(data));
  if (binding) {
    const errors = binding.rejected;
    card.append(section('M7 模拟绑定 · 临时测试镜像 · 6 项拒绝检查', facts([
      ['运行范围', 'Cortex-M7 · 合成 MMIO · 无外部访问'],
      ['资源报告', binding.resource_digest_bound ? '原始字节摘要已绑定' : '旧版 · 仅关联厂商树和 .ioc'],
      ['内核指令', binding.double_probe ?? '旧版 · 未记录'],
      ['重复启动', binding.repeat_matched ? '两次独立输出一致' : '未核对'],
      ['命令与 RAM', `${binding.frames} 帧 · DMA 回绕 ${binding.turns} 次 · 自检掩码 ${binding.self_test}`],
      ['复用寄存器', 'OSPIM PCR1 ' + address(binding.checked.ospim_pcr1)],
      ['预期拒绝码', `时钟源 ${errors.kernel_source} · OSPI 中断 ${errors.ospi_irq} · MDMA 中断 ${errors.mdma_irq} · 分频 ${errors.prescaler} · 请求 ${errors.request} · FIFO ${errors.fifo}`],
      ['临时 Flash', num(binding.flash_bytes) + ' B'],
      ['栈堆后 DTCM', num(binding.dtcm_free_after_stack_heap) + ' B · 已扣对齐占位'],
      ['测试构建标识', binding.build_id], ['临时 BIN', binding.bin_sha256],
      ['绑定报告', binding.report_sha256],
    ]), el('p', '此镜像仅用于模型测试。网页核对归档摘要，未读取或下发任何固件。')));
  }
  return card;
}

function clockEvidence(clocks, group, title, rx) {
  const { nominal: n } = clocks;
  const mhz = hz => hz / 1e6 + ' MHz';
  const image = clocks.images.find(i => i.name === group + '-rx' + rx);
  const binding = group === 'ospi' && clocks.images.find(i => i.name === 'bind-rx' + rx);
  const panel = el('div', null, 'cube-clock');
  const head = el('div', null, 'cube-clock-head');
  head.append(el('strong', '时钟复核 · ' + title + ' RX' + rx), el('span', 'M7 模拟 · 未实测'));
  const metrics = el('div', null, 'cube-clock-metrics');
  metrics.append(badge('SYSCLK', mhz(n.sysclk_hz)), badge('HCLK', mhz(n.ahb_hz)),
    badge('USART3', mhz(n.uart_hz)), badge('Flash 等待', n.flash_latency + ' 周期'));
  panel.append(head, metrics);
  const bus = image.octospi;
  if (bus) panel.append(el('p',
    `OSPI 标称 ${mhz(bus.nominal_hz)} · ${bus.kernel} ÷ ${bus.divisor} · 未测带宽`, 'cube-clock-bus'));
  const caption = el('div', null, 'cube-clock-caption');
  caption.append(el('span', 'FLASH_ACR'), el('span', '初值 → 切换 SYSCLK → 结束'));
  panel.append(caption);

  const hex = w => '0x' + w.toString(16).toUpperCase().padStart(2, '0');
  function transition(label, values, verdict, warning) {
    const row = el('div', null, 'cube-clock-row' + (warning ? ' warning' : ''));
    row.append(el('span', label), el('code', values.map(hex).join(' → ')), el('strong', verdict));
    panel.append(row);
  }
  transition('复位启动', [clocks.flash_acr_reset, image.flash_acr_at_switch, image.flash_acr_after],
    '时序符合');
  function inherited(label, test) {
    transition(label, [test.initial, test.at_switch, test.after],
      test.timing_valid ? '已修正' : '时序不符', !test.timing_valid);
  }
  inherited('异常继承', image.inherited_test);
  if (binding) inherited('临时绑定', binding.inherited_test);
  const note = image.inherited_test.timing_valid
    ? '继承 WRHIGHFREQ = 0 时，运行时在切换前恢复为 3。'
    : '原始 HAL 镜像未修正继承的 WRHIGHFREQ = 0。' +
      (binding ? '仅临时绑定镜像完成修正。' : '引导程序交接需另验。');
  panel.append(el('p', note, 'cube-clock-note'));
  const details = section('时钟来源与摘要 · 8 个工程 + 2 个临时镜像', facts([
    ['时钟假设', `HSE ${mhz(n.hse_hz)} · 合成 MMIO`],
    ['系统时钟', `PLL1P · ${mhz(n.hse_hz)} ÷ ${n.pll1.m} × ${n.pll1.n} ÷ ${n.pll1.p} = ${mhz(n.sysclk_hz)}`],
    ['外设总线', `APB1–4 均为 ${mhz(n.apb1_hz)} · AXI ${mhz(n.axi_hz)}`],
    ['串口来源', `PLL2Q · ${mhz(n.pll2_vco_hz)} ÷ ${n.pll2.q} = ${mhz(n.uart_hz)}`],
    ['串口分频', `BRR ${n.brr} · ${num(n.actual_baud)} baud`],
    ['SysTick', `${num(n.systick_cycles)} 周期 · 单次中断计数 +${image.systick_irq_increment}`],
    ['模拟终点', (image.endpoint === 'main_loop' ? 'HAL 空循环' : '命令接收入口') + ' · 两次输出一致'],
    ['独立读回', `ST 例程的 ${Object.keys(clocks.st_readback).length} 项标称频率与解码一致`],
    ['镜像 BIN', image.bin_sha256],
    ...(binding ? [['临时 BIN', binding.bin_sha256]] : []),
    ['ST 读回程序', clocks.reader_sha256], ['时钟报告', clocks.report_sha256],
    ['验收清单', clocks.acceptance_sha256],
  ]), el('p', '仅核对归档记录。未测晶振频率、启动耗时或板级通信，未执行任何镜像。'));
  panel.append(details);
  return panel;
}

function suiteEvidence(data, candidate, rebuild) {
  const root = el('div', null, 'cube-suite');
  const head = el('div', null, 'cube-suite-head');
  const group = el('div', null, 'cube-suite-groups');
  const options = el('div', null, 'cube-choices');
  const detail = el('div');
  const titles = { boards: 'HAL 基础板', commands: '命令工程', ram: 'RAM 自检', ospi: 'OSPI 资源' };
  let family = 'commands';
  let index = candidate?.settings?.rx_stream === 2 ? 1 : 0;
  const switches = Object.keys(titles).map(key => {
    const button = el('button');
    button.append(el('strong', titles[key]), el('span'));
    button.onclick = () => { family = key; update(); };
    group.append(button);
    return [key, button];
  });
  const streams = [0, 2].map((rx, i) => {
    const button = el('button', 'DMA1 · RX ' + rx);
    button.onclick = () => { index = i; update(); };
    options.append(button);
    return button;
  });
  function update() {
    const selected = data.groups[family][index];
    for (const [key, button] of switches) {
      const report = data.groups[key][index];
      button.setAttribute('aria-pressed', String(family === key));
      button.lastChild.textContent = 'Flash ' + num(report.project.flash_bytes) + ' B';
    }
    streams.forEach((button, i) => button.setAttribute('aria-pressed', String(index === i)));
    const proof = section('套件核对 · 当前工程与总清单', facts([
      ['工程', titles[family] + ' · RX' + selected.settings.rx_stream],
      ['验收清单', data.acceptance_sha256],
      ['当前报告', selected.project.report_sha256],
      ['来源树', selected.project.source_sha256],
      ['MAP 记录', selected.project.map_sha256],
      ...(family === 'boards' ? [] : [
        ['启动记录', data.boot_sha256[family]],
        ['模拟器包', data.wheel_sha256],
      ]),
    ]), el('p', '已核对 8 份工程报告和 3 份启动记录的文件摘要。ELF、BIN 和 HEX 摘要与报告一致。MAP 摘要取自清单，网页未读取镜像、源码和 MAP 文件。'));
    proof.classList.add('cube-suite-proof');
    const clock = data.clocks && clockEvidence(data.clocks, family, titles[family], selected.settings.rx_stream);
    detail.replaceChildren(...(clock ? [clock] : []),
      cubeEvidence(selected, candidate, family === 'commands' ? rebuild : null, !!clock), proof);
  }
  head.append(el('strong', '8 个工程 · 3 份模拟启动记录'), options);
  root.append(head, group, detail);
  update();
  return root;
}

export function cubeEvidence(data, candidate, rebuild, clockChecked = false) {
  if (data.kind === 'siant-h723-linux-lab') return suiteEvidence(data, candidate, rebuild);
  if (data.reports) return reportChoices(data.reports, candidate, rebuild);
  if (data.kind === 'cubemx-ospi-resources') return ospiEvidence(data);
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
    badge('ELF 链接', linked || data.board_build ? '已链接' : command ? '未绑定' : '无报告',
      linked || !!data.board_build),
    clockChecked && data.board_build ? badge('命令自检', '无运行时') :
      badge('模拟启动', data.boot ? data.boot.cpu_model_verified ? 'M7 自检通过' : '内核未核验' : '无报告',
        !!data.boot?.cpu_model_verified), badge('实板验证', '未验证'));
  card.append(identity(data, candidate));
  if (rebuild) card.append(rebuild.select(data), el('strong', '原有归档 · RX' + s.rx_stream));
  card.append(status);
  if (data.board_build) card.append(el('p', clockChecked
    ? 'HAL 基础板镜像在 M7 模型中运行到空循环，不含 SiANT 命令运行时。'
    : 'HAL 基础板工程只验证生成和链接，不含 SiANT 命令运行时。启动证据归属其他工程。', 'cube-note'));
  if (command?.ram_boot_check) card.append(ramEvidence(data.boot));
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
      ['栈堆后 DTCM 余量', num(command.dtcm_free_after_stack_heap) + ' B' +
        (command.alignment_checked ? ' · 已扣对齐占位' : ' · 旧估算，缺少对齐占位记录')],
      ...(command.alignment_checked ? [
        ['对齐占位', `Flash ${command.flash_padding_bytes} B · DTCM ${command.dtcm_padding_bytes} B`],
        ['DTCM 栈与堆', `栈 ${num(command.dtcm_stack_bytes)} B · 堆 ${num(command.dtcm_heap_bytes)} B`],
        ['数据与 BSS 末址', address(command.dtcm_data_bss_end)],
      ] : []),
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
  if (data.board_build) hashes.push(['基础板报告', data.board_build.report_sha256],
    ['ELF', data.board_build.elf_sha256], ['BIN', data.board_build.bin_sha256], ['HEX', data.board_build.hex_sha256]);
  if (linked) hashes.push(['链接报告', data.command_sha256], ['构建标识', command.build_id],
    ['ELF', command.elf_sha256], ['BIN', command.bin_sha256]);
  if (linked && command.hex_sha256) hashes.push(['HEX', command.hex_sha256]);
  if (data.boot) hashes.push(['模拟启动报告', data.boot.report_sha256]);
  card.append(section('摘要与构建标识', facts(hashes),
    el('p', '各报告的 SHA-256 由本机服务计算。输入与产物摘要取自报告，网页未读取 ELF 或镜像。')));
  return card;
}
