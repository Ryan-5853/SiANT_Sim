const fmt = n => n.toLocaleString('en-US');
const bytes = n => n == null ? '未划分' : fmt(n)+'\u00a0B';
const hex = n => '0x' + n.toString(16).toUpperCase().padStart(8,'0');
const kinds = { commands:'命令', ram:'RAM 自检', boards:'HAL 基础板', ospi:'OSPI 资源',
  native:'原生命令', 'native-ram':'原生 RAM', auto:'临时启动' };
const stages = { boot:'启动后', transmitting:'发送中', dma_complete:'DMA 完成', uart_complete:'串口完成' };
const rejectNames = { uart_extra:'多选 UART', uart_missing:'缺少 UART', ospi_extra:'多选 OSPI',
  ospi_missing:'缺少 OSPI', idle_alias:'空闲流重用请求', request_bit7:'请求编号第 7 位',
  sync:'同步模式', unobserved_port:'缺失端口' };

function el(tag, text, cls) {
  const out = document.createElement(tag);
  if (text != null) out.textContent = text;
  if (cls) out.className = cls;
  return out;
}

function button(label, id) {
  const b = el('button',label);
  b.type = 'button';
  b.id = id;
  return b;
}

function field(target, key, id, tag = 'select') {
  const label = el('label',key), input = el(tag);
  input.id = id;
  label.append(input);
  target.append(label);
  return input;
}

function stats(list) {
  const dl = el('dl',null,'rr-stats');
  for (const [name,value] of list) {
    const block = el('div');
    block.append(el('dt',name),el('dd',value));
    dl.append(block);
  }
  return dl;
}

function evidence(title) {
  const block = el('details');
  block.append(el('summary',title));
  return block;
}

function table(label, headings, rows) {
  const box = el('table');
  box.setAttribute('aria-label',label);
  const tr = box.createTHead().insertRow();
  for (const text of headings) {
    const th = el('th', text);
    th.scope = 'col';
    tr.append(th);
  }
  const body = box.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    row.forEach((item,i) => {
      const cell = line.insertCell();
      cell.dataset.label = headings[i];
      cell.textContent = item;
    });
  }
  return box;
}

function pinPicker(pins, route, selected) {
  const section = el('section',null,'rr-pins');
  const heading = el('div',null,'rr-line');
  heading.append(el('h4','封装引脚与复用'), el('small',route.name + ' · GPIO A–' + route.ports.at(-1) + ' 已采集'));
  const options = el('div',null,'rr-filters');
  const search = field(options,'按针脚、脚号或信号查找','rr-search','input');
  search.type = 'search';
  search.placeholder = 'PB10、69 或 P1_NCS';
  search.maxLength = 40;
  const select = field(options,'物理引脚 · 58 个','rr-pin');
  const result = el('div',null,'rr-pin-result');
  result.setAttribute('role','status');
  const grouped = new Map();
  for (const row of pins) {
    if (!grouped.has(row.pin)) grouped.set(row.pin,[]);
    grouped.get(row.pin).push(row);
  }
  function render() {
    const pin = select.value;
    result.replaceChildren();
    if (!pin) {
      result.append(el('p','没有匹配的引脚。清空搜索可查看全部候选。'));
      return;
    }
    selected.pin = pin;
    const choices = grouped.get(pin);
    const active = route.assignments[pin], captured = route.ports.includes(pin[1]);
    const label = !captured ? '端口未采集' : active ? '归档已选' : '未选择所列复用';
    const left = el('div');
    left.append(el('strong',pin + ' · ' + choices[0].package_pin + ' 脚'), el('span',label, captured ? 'rr-tag' : 'rr-flag'));
    for (const { af, signal } of choices) {
      const pair = el('div',null, active === signal ? 'rr-used' : '');
      pair.append(el('code',signal),el('b','AF' + af),el('small',active === signal ? '已选' : '候选'));
      left.append(pair);
    }
    const note = !captured ? '此映像没有采集 GPIO' + pin[1] + '，无法判断该端口。' :
      active ? '该阶段的 MODER 与 AFR 记录对应 ' + active + '。' : '已采集此端口，不能推断板上可用或空闲。';
    result.append(left, el('p', (choices.length > 1 ? '同一针脚的复用互斥。' : '') + note));
  }
  function filter() {
    const term = search.value.trim().toUpperCase();
    const visible = [...grouped].filter(([,items]) => items.some(p =>
      (p.pin+' #'+p.package_pin+' AF'+p.af+' '+p.signal).includes(term)));
    visible.sort((a,b) => a[0].localeCompare(b[0], 'en', { numeric:true }));
    select.replaceChildren(...visible.map(([pin,items]) => new Option(pin+' · '+items[0].package_pin+' 脚',pin)));
    select.disabled = !visible.length;
    if (visible.some(([pin]) => pin === selected.pin)) select.value = selected.pin;
    render();
  }
  const active = el('div',null,'rr-active');
  for (const [pin,signal] of Object.entries(route.assignments)) {
    const chip = el('button', pin + ' · ' + signal.replace('OCTOSPIM_P1_',''));
    chip.type = 'button';
    chip.onclick = () => { selected.pin = pin; search.value = ''; filter(); select.focus(); };
    active.append(chip);
  }
  select.onchange = render;
  search.oninput = filter;
  filter();
  section.append(heading, options, result, el('small','当前映像在核对范围内选用的引脚'), active);
  return section;
}

function routeView(view, route, selected) {
  const section = el('section',null,'rr-route');
  const head = el('div',null,'rr-line');
  head.append(el('h4','USART3 与 DMA1'));
  const picker = field(head,'观测阶段','rr-stage');
  for (const item of route.stages) picker.add(new Option(stages[item.stage],item.stage));
  if (route.stages.some(r => r.stage === selected.stage)) picker.value = selected.stage;
  picker.disabled = route.stages.length === 1;
  const content = el('div',null,'rr-phase');
  function update() {
    const {receive,send,uart,stage} = route.stages.find(r => r.stage === picker.value);
    selected.stage = stage;
    const streams = [[receive,route.rx,'RX'],[send,1,'TX']];
    const row = ([s,n,label]) => [label+' · S'+n,s.request,s.active ? '使能' : '关闭',fmt(s.count),s.buffer ? hex(s.buffer) : '未设置'];
    const detail = evidence('寄存器与冲突检查');
    detail.append(el('p','USART3 · BRR '+uart.brr+' · CR1 '+hex(uart.cr1)+' · CR3 '+hex(uart.cr3)),
      ...streams.map(([s,n]) => el('p','DMA1 Stream '+n+' · CR '+hex(s.cr)+' · PAR '+hex(s.peripheral))),
      el('p','RX、TX 与 USART3 分别对应 IRQ '+(11+route.rx)+'、12 和 39。记录的优先级寄存器值均为 0x50。'),
      el('p','DMAMUX 按完整 8 位检查请求编号。以下数字为当前阶段被拒绝的注入用例。'),
      stats(Object.entries(route.rejected).map(([k,v]) => [rejectNames[k],v])));
    content.replaceChildren(table('DMA1 通路',['方向 · 流','请求','DMA','NDTR','缓冲区'],streams.map(row)),
      el('p',route.stages.length === 1 ? '仅记录启动阶段。分配请求编号不能证明串口已收发。' :
        'DMA 完成与串口完成分开记录。NDTR 表示剩余传输单元数。'),detail);
  }
  picker.onchange = update;
  update();
  section.append(head,content,pinPicker(view.pins,route,selected));
  return section;
}

function memoryView(image) {
  const { bounds:b, sections } = image;
  const section = el('section',null,'rr-memory');
  section.append(el('h4','静态链接余量 · '+image.key),
    stats([['Flash 可用尾部',bytes(b.usable_tail)],['堆栈后 DTCM',bytes(b.dtcm_free)],
      ['AXI 分区尾部',bytes(b.axi_tail)],['DMA 分区尾部',bytes(b.dma_tail)]]),
    el('p','Flash 结束地址（不含）'+hex(b.flash_end)+'。物理尾部 '+bytes(b.flash_tail)+
      (b.return_slot ? '，已扣除 '+bytes(b.return_slot)+' 的临时返回槽。' : '。')),
    el('p','栈预留 '+bytes(b.stack_bytes)+'，堆预留 '+bytes(b.heap_bytes)+
      '。.bss 前对齐占位 '+bytes(b.bss_alignment_gap)+'，堆前对齐占位 '+bytes(b.heap_alignment_gap)+'。'),
    el('p',(b.return_slot ? '此镜像在 main 中插入了临时调用，仅核对静态布局。' : '')+
      '栈峰值未知。不能将静态余量算作栈实测或额外可部署空间。','rr-warning'));
  const map = evidence('查看 '+sections.length+' 个已分配节及加载地址');
  map.open = true;
  map.append(el('p','VMA 为运行地址，LMA 为加载地址。未存入镜像的节标记为 —。'),
    table('已分配节',['节名','VMA','LMA','长度（B）','对齐（B）'],sections.map(s =>
      [s.name,hex(s.base),s.lma === null ? '—' : hex(s.lma),fmt(s.bytes),fmt(s.alignment)])));
  const rejects = evidence('边界故障注入 · '+image.rejected+' 例静态拒绝');
  if (image.link_rejections) {
    rejects.append(el('p','下面每项单独增加所示字节后，链接器恰好越界 1 B。Flash 按链接区域的物理尾部计算。'),
      stats(Object.entries(image.link_rejections).map(([k,n]) => [k,bytes(n)])));
  } else rejects.append(el('p','此映像核对 ELF、MAP 与布局。额外的单字节越界实验只覆盖临时启动映像。'));
  section.append(map,rejects);
  return section;
}

function provenance(view, route, image) {
  const details = evidence('归档关联与检查口径');
  details.append(el('p', '12 个映像包含 '+view.counts.snapshots+' 个软件寄存器快照。'+
    '10 份 ELF 布局包含 '+view.counts.sections+' 个分配节。8 个共有工程逐项核对 BIN 摘要。'),
    el('p',view.suite_bound ? '已关联本次 Linux 套件，逐工程核对 BIN、ELF、HEX、MAP 摘要。' :
      '当前只加载了资源包，没有与另行提供的 Linux 套件关联。'),
    el('p','拒绝用例按检查范围分别统计，不能按实板故障计数。'),
    stats([['复用与请求',fmt(Object.values(view.rejected).reduce((n,x) => n+x,0))],
      ['解码注入',view.counts.decoder],['TX 保护',view.counts.tx_guard],
      ['布局检查',view.counts.faults],['链接越界',view.counts.overflow]]));
  for (const [label,value] of [['当前 BIN',route?.bin_sha256],['当前 ELF',image?.elf_sha256],
    ['资源索引',view.index_sha256],['套件清单',view.acceptance_sha256],
    ['引脚复核提交',view.routes_commit],['布局复核提交',view.memory_commit], ...Object.entries(view.files)]) {
    if (value) details.append(el('small',label),el('code',value));
  }
  return details;
}

function render(view, candidate) {
  const root = el('div',null,'rr-view');
  const head = el('div',null,'rr-line');
  head.append(el('strong','STM32H723ZET6 · LQFP144'),el('span','M7 软件模型 · 未接实板','rr-flag'));
  const controls = el('div',null,'rr-choose');
  const chooser = field(controls,'选择映像','rr-image');
  const switcher = el('div',null,'rr-buttons');
  const mux = button('引脚与 DMA','rr-mux'), budget = button('内存布局','rr-layout');
  switcher.append(mux,budget);
  controls.append(switcher);
  const note = el('p',null,'rr-note');
  note.setAttribute('role','status');
  const body = el('div');
  const options = view.rows.map(r => ({name:r.name,kind:r.kind}));
  for (const name of Object.keys(view.memory)) {
    if (!options.some(r => r.name === name)) options.push({name,kind:'auto'});
  }
  for (const {name,kind} of options) chooser.add(new Option(name+' · '+kinds[kind],name));
  const settings = candidate?.settings;
  chooser.value = settings?.rx_stream === 2 ? 'commands-rx2' : 'commands-rx0';
  const selected = { pin: settings?.tx_pin ?? 'PD8', stage:'boot' };
  let layout = false;
  function update() {
    const route = view.rows.find(r => r.name === chooser.value), image = view.memory[chooser.value];
    mux.disabled = !route;
    budget.disabled = !image;
    if (!route) layout = true;
    if (!image) layout = false;
    mux.setAttribute('aria-pressed', String(!layout));
    budget.setAttribute('aria-pressed', String(layout));
    const rows = [];
    if (route) {
      rows.push('MMIO · '+route.stages.length+' 个阶段 · RX'+route.rx+' / TX1');
      if (settings && (settings.rx_pin !== 'PD9' || settings.tx_pin !== 'PD8' ||
          settings.tx_stream !== 1 || settings.rx_stream !== route.rx)) {
        rows.push('当前面板引脚或 DMA 候选不同');
      }
    } else rows.push('无此映像的路由快照');
    rows.push(image ? 'ELF · '+image.sections.length+' 个分配节' : '无此映像的布局审查');
    note.textContent = rows.join('　');
    body.replaceChildren(layout ? memoryView(image) : routeView(view,route,selected),
      provenance(view,route,image));
  }
  mux.onclick = () => { layout = false; update(); };
  budget.onclick = () => { layout = true; update(); };
  chooser.onchange = update;
  root.append(head, el('p','仅核对当前归档。复用候选不证明 PCB 已布线，未验证物理协议、带宽或板上行为。'),
    controls,note,body);
  update();
  return root;
}

// Keep the optional review isolated from the writable native editor and
// the rebuild panel. A service restart invalidates both requests.
export function reviewPicker(api, current, cube, candidate, archive) {
  const root = el('div');
  const bar = el('div',null,'rr-buttons rr-picker');
  const project = button('工程证据','rr-project'), review = button('资源复核','rr-review');
  const slot = el('div');
  bar.append(project,review);
  root.append(bar,archive,slot);
  let version = 0;
  async function choose(active) {
    const request = ++version;
    archive.hidden = active;
    slot.hidden = !active;
    project.setAttribute('aria-pressed',String(!active));
    review.setAttribute('aria-pressed',String(active));
    slot.replaceChildren();
    if (!active) return;
    slot.append(el('p','正在核对本机资源包…'));
    try {
      const view = await api('/firmware/cubemx-resources');
      if (!current() || request !== version) return;
      if (view.schema !== 'siant.h723.resources.v1' || view.service_id !== cube.service_id ||
          view.mode !== 'mock' || view.simulated !== true || view.hardware_verified !== false ||
          view.hardware_observed !== false || view.deployable !== false || view.host_release_allowed !== false ||
          view.external_access !== false || view.exec_on_target !== false || view.physical_protocol !== null ||
          view.stack_peak_bytes !== null || view.flashed !== false || view.suite_bound !== cube.available ||
          view.index_sha256 !== cube.resource_index_sha256 ||
          (cube.available && view.acceptance_sha256 !== cube.acceptance_sha256)) throw new Error();
      slot.replaceChildren(render(view,candidate));
    } catch {
      if (current() && request === version) slot.replaceChildren(
        el('p','无法关联当前服务与资源包，请重读报告。','rr-warning'));
    }
  }
  project.onclick = () => choose(false);
  review.onclick = () => choose(true);
  choose(!cube.available);
  return root;
}
