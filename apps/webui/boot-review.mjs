const fmt = n => n.toLocaleString('en-US');
const hex = n => '0x' + n.toString(16).padStart(8, '0').toUpperCase();
const regions = ['TABLE','FLASH','DTCM','SYS','STACK','AXI','DMA'];

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function grid(caption, headers, rows) {
  const table = el('table');
  table.setAttribute('aria-label', caption);
  const headings = table.createTHead().insertRow();
  for (const name of headers) headings.append(el('th', name));
  const body = table.createTBody();
  for (const [label, ...cells] of rows) {
    const row = body.insertRow();
    row.append(el('th', label));
    for (const text of cells) row.insertCell().textContent = text;
  }
  return table;
}

function figures(list) {
  const cards = el('dl', null, 'boot-figures');
  for (const [title,value] of list) {
    const pair = el('div');
    pair.append(el('dt', title), el('dd', fmt(value)));
    cards.append(pair);
  }
  return cards;
}

function execution(body, route, run, tiny) {
  const summary = el('section', null, 'boot-highlight');
  summary.append(el('h3', tiny ? 'Tiny Dense · 5 步，生成 3 个词元' : 'SmolLM2 · 仅首个提示输入，未生成'),
    el('p', tiny ? '输入 ' + run.input_ids.slice(0,3).join('、') + '，依次选中 ' + run.generated_ids.join('、') +
      '。最后一个词元不再回送。' : '只读取 ID ' + run.input_ids[0] + '。首选 ID ' + run.top1[0] +
      ' 供核对，尚未读完提示，也未回送。'));
  body.append(summary,
    el('h3', '从复位向量进入临时测试工程'),
    el('p', '四个 M7 软件实例从向量表启动，执行 Reset_Handler 和初始化。在生成的 main 副本中，第 ' +
      route.insertion_line + ' 行插入 ' + route.insertion_bytes + ' B 源文本，调用 fixture_start()。' +
      '没有直接改写程序计数器跳转，原始 CubeMX 映像未执行。'),
    el('p', '测试入口读取模拟节点名册。控制端与 DDR 由宿主 C 模拟，16 个启动帧之后由模型授予访问。'),
    figures([['MCU 命令帧', run.mcu_frames], ['DMA 分段', run.segments], ['DMA 提交', run.commits]]),
    grid('四个软件实例的内核调用与栈写入', ['节点','内核调用','最深栈写入（B）'],
      run.kernels.map((v,i) => ['M7 · ' + i, fmt(v), fmt(run.deepest_stores[i])])),
    el('p', '从栈顶以下 ' + fmt(run.min_traced_depth) + ' B 开始记录写入。中断由模型按向量表派发，' +
      '未模拟异常压栈。最深观测值不能当作最坏栈用量。', 'boot-warning'),
    el('p', tiny ? '每条 RX 通路另核对 5 种身份拒绝和 3 种传输异常。' :
      '此项仅检查首输入的回读，未执行 Tiny 的身份与传输异常用例。'));
}

function memory(body, route) {
  const f = route.flash;
  body.append(el('h3', '未填充 ELF · Flash 共 512 KiB'),
    figures([['有效载荷（B）', f.payload], ['含空洞跨度（B）', f.high_water], ['可试填尾部（B）', f.usable_tail]]),
    el('p', '向量表后有 ' + fmt(f.vector_gap) + ' B 空洞，计入起始跨度。程序区从 ' +
      hex(route.regions.FLASH.base) + ' 开始，已用区止于 ' + hex(f.end) + '（不含）。'),
    el('p', '尾部余 ' + fmt(f.tail) + ' B，末 ' + f.return_slot + ' B 留作模型返回地址。增加 ' +
      fmt(f.usable_tail + 1) + ' B 会触及保留位，增加 ' + fmt(f.tail + 1) + ' B 会越过物理分区。', 'boot-warning'),
    el('h3', '链接边界 · 单位 B'),
    grid('各分区的实际占用、容量、试填余量和越界拒绝增量', ['区域','占用','容量','可加','拒绝'],
      regions.map(name => {
        const r = route.regions[name];
        return [name, fmt(r.used), fmt(r.capacity), fmt(r.safe_added), fmt(r.rejected_added)];
      })),
    el('p', '“可加”是各区分别试填的增量，“拒绝”是超过该区物理容量 1 B 的增量。试填只验证链接边界，' +
      '实际运行的测试 ELF 没有追加试填数据。'),
    el('p', 'DTCM 池、SYS 和 STACK 共用 128 KiB。STACK 占用表示整段预留，不能据此推算实际栈深。'));
  const addresses = el('details');
  addresses.append(el('summary', '查看各区地址'), grid('地址范围，终点不含', ['区域','起点','终点（不含）'],
    regions.map(name => {
      const r = route.regions[name];
      return [name, hex(r.base), hex(r.base + r.capacity)];
    })));
  body.append(addresses);
}

function provenance(body, view, route, run) {
  body.append(el('h3', '复验边界 · 5fe02d5'),
    el('p', '原件取自 Linux 的两个 OCTOSPI1 资源工程。加载时核对关联摘要和原始回读，' +
      '没有重新编译 ELF、执行模型或读取硬件。切换 RX 会切换至相应的测试映像。'),
    el('p', 'OCTOSPI1 内核时钟 260 MHz，四分频后的标称总线时钟为 65 MHz。MMIO 由软件模拟，物理协议未定，带宽未实测。' +
      '这里不授予 Host 接管、部署或烧录资格。', 'boot-warning'),
    el('h3', '报告和原件 · SHA-256'));
  const list = el('dl', null, 'boot-hashes');
  for (const [name,value] of [['启动摘要',run.summary_sha256],['执行证据',run.evidence_sha256],
    ['逐步回读 · ' + fmt(run.bytes) + ' B',run.checkpoints_sha256],['链接边界',view.edge_sha256],
    ['测试 ELF',route.elf_sha256],['中断向量',route.vectors_sha256],['Flash 映射',route.flash.mapping_sha256],
    ['共同执行记录',run.common_reference_sha256],['Linux 来源套件',view.acceptance_sha256]]) {
    list.append(el('dt', name), el('dd', value));
  }
  body.append(list);
}

function choices(name, label, values, onChange) {
  const group = el('div', null, 'boot-choices');
  group.setAttribute('role', 'radiogroup');
  group.setAttribute('aria-label', label);
  values.forEach((value, i) => {
    const option = el('label'), input = el('input');
    input.type = 'radio';
    input.name = 'boot-' + name;
    input.value = i;
    input.checked = !i;
    input.onchange = () => onChange(i);
    option.append(input, el('span', value));
    group.append(option);
  });
  return group;
}

function render(slot, view) {
  let model = 0, stream = 0, tab = 0;
  const filters = el('div', null, 'boot-filters');
  const panel = el('section', null, 'boot-panel');
  panel.tabIndex = 0;
  panel.setAttribute('aria-live', 'polite');
  function update() {
    const route = view.routes[stream], run = view.runs[2 * model + stream];
    panel.replaceChildren();
    if (tab === 0) execution(panel, route, run, model === 0);
    if (tab === 1) memory(panel, route);
    if (tab === 2) provenance(panel, view, route, run);
    panel.scrollTop = 0;
  }
  filters.append(
    choices('model', '启动实验', ['Tiny · 5 步','SmolLM2 · 首输入'], i => { model = i; update(); }),
    choices('rx', '接收通路', ['RX0','RX2'], i => { stream = i; update(); }));
  const pages = choices('section', '查看内容', ['启动记录','内存边界','核查依据'], i => { tab = i; update(); });
  pages.classList.add('boot-pages');
  slot.replaceChildren(filters, pages, panel);
  update();
}

async function verify(scope, view) {
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(view)));
  if (scope.archive !== '5fe02d5' || scope.base_archive !== '0aaad35' ||
      scope.schema !== 'siant-autoboot-link-v1' || view.kind !== 'siant-auto19-cpu' ||
      scope.sha256 !== [...new Uint8Array(hash)].map(n => n.toString(16).padStart(2, '0')).join('') ||
      !Object.keys(scope).every(k => k === 'sha256' || scope[k] === view[k]) ||
      !['hardware_verified','deployable','flashed','host_release_allowed','external_access','timed',
        'original_main','program_counter_handoff','irq_stacking'].every(k => view[k] === false) ||
      view.cpu !== 'Cortex-M7' || view.nodes !== 4 || view.mmio !== 'synthetic' ||
      view.firmware !== 'test_only' || view.handoff !== 'generated_main_call' ||
      view.measured_bandwidth !== null || view.stack_worst_case !== null || view.physical_protocol !== null ||
      view.routes.length !== 2 || view.runs.length !== 4) throw new Error();
  for (const [i, run] of view.runs.entries()) {
    const tiny = i < 2, rx = i % 2 * 2;
    if (view.routes[i % 2].rx !== rx || run.rx !== rx || run.key !== (tiny ? 'tiny-dense-w4a8' : 'canonical-w4a8') ||
        run.input_ids.length !== (tiny ? 5 : 1) || run.top1.length !== run.input_ids.length ||
        run.generated_ids.length !== (tiny ? 3 : 0) || run.kernels.length !== 4 ||
        run.deepest_stores.length !== 4 || run.min_traced_depth !== (tiny ? 1 : 1864)) throw new Error();
  }
}

export async function openBoot(scope, api, current) {
  const modal = el('dialog'), head = el('div', null, 'boot-head'), title = el('h2', '启动与内存');
  modal.id = 'boot-review';
  title.id = 'boot-title';
  modal.setAttribute('aria-labelledby', title.id);
  const close = el('button', '关闭', 'button');
  close.onclick = () => modal.close();
  const description = el('div');
  description.append(title, el('span', 'M7 软件模型 · 未接实板'));
  head.append(description, close);
  const slot = el('div', null, 'boot-view');
  slot.append(el('p', '正在核对启动归档…', 'boot-message'));
  modal.append(head, el('p', 'STM32H723ZET6 · 四个软件实例 · W4A8 配对调度', 'boot-caption'), slot);
  document.body.append(modal);
  let retired = false;
  const fail = () => {
    if (!modal.open || !current() || retired) return;
    retired = true;
    slot.replaceChildren(el('p', '启动记录未核验，请关闭并重读归档。', 'boot-message'));
  };
  window.addEventListener('offline', fail);
  modal.addEventListener('close', () => {
    retired = true;
    window.removeEventListener('offline', fail);
    modal.remove();
  }, { once: true });
  modal.showModal();
  try {
    const view = await api('/feedback/boot');
    await verify(scope, view);
    if (!retired && current() && modal.open) render(slot, view);
  } catch { fail(); }
}
