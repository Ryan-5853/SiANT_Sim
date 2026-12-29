const num = n => n.toLocaleString('en-US');
const bytes = n => num(n) + ' B';
const label = r => r.precision.toUpperCase() + (r.projection === 'group' ? ' · 分组' : ' · 分块');
const layers = { linear_attention: '线性注意力', full_attention: '完整注意力', lm_head: '输出头' };

function positionTable(run, el) {
  const size = 16, last = run.positions - 1;
  const first = run.prompt_ids.length - 1, count = run.generated_ids.length;
  const box = el('section', 'qw-positions');
  const summary = count ? '选词 ' + count + ' 次 · 反馈 ' + (count - 1) + ' 次 · ' +
    (run.stop_reason === 'eos' ? '遇到 EOS' : '达到生成上限') : '仅预填，无生成';
  box.append(el('h3', '', '逐位置记录'), el('p', '', summary));
  const form = el('form', 'qw-jump');
  const jump = el('input');
  jump.type = 'number';
  jump.inputMode = 'numeric';
  jump.min = '0';
  jump.max = String(last);
  jump.required = true;
  jump.setAttribute('aria-label', '位置编号');
  const submit = el('button', 'button', '定位');
  submit.type = 'submit';
  form.append(el('span', '', '位置 0–' + last), jump, submit);
  const pager = el('div', 'qw-pages');
  const range = el('p', 'qw-range');
  range.setAttribute('aria-live', 'polite');
  const table = el('table');
  table.setAttribute('aria-label', '输入与贪心反馈');
  const header = table.createTHead().insertRow();
  for (const title of ['位置', '输入 ID', 'Top-1', '选词去向']) header.append(el('th', '', title));
  const body = table.createTBody();
  const buttons = ['首页', '上一页', '下一页', '末页'].map(text => el('button', 'button', text));
  pager.append(...buttons);
  let position = 0;
  function show(index, reveal = true) {
    position = Math.min(last, Math.max(0, index));
    jump.value = String(position);
    const start = Math.floor(position / size) * size, end = Math.min(last, start + size - 1);
    range.textContent = '当前 ' + position + ' · 本页 ' + start + '–' + end + ' · 共 ' + run.positions + ' 个位置';
    const targets = [0, Math.max(0, start - size), Math.min(last, start + size), last];
    buttons.forEach((button, i) => {
      button.disabled = i === 1 ? start === 0 : i === 2 ? end === last : targets[i] === position;
      button.onclick = () => show(targets[i]);
    });
    body.replaceChildren();
    for (let p = start; p <= end; p++) {
      const row = body.insertRow();
      if (p === position) row.setAttribute('aria-current', 'true');
      const action = !count || p < first ? '仅预填' : p === last ? '末词未反馈' : '反馈至 ' + (p + 1);
      row.append(el('th', '', p), el('td', '', run.input_ids[p]), el('td', '', run.top1[p]), el('td', '', action));
    }
    if (reveal) body.querySelector('[aria-current]').scrollIntoView({ block: 'nearest' });
  }
  form.onsubmit = event => {
    event.preventDefault();
    show(jump.valueAsNumber);
    jump.focus({ preventScroll: true });
  };
  jump.onkeydown = event => {
    const moves = { Home: 0, End: last, PageUp: position - size, PageDown: position + size,
      ArrowUp: position + 1, ArrowDown: position - 1 };
    if (Object.hasOwn(moves, event.key)) {
      event.preventDefault();
      show(moves[event.key]);
    }
  };
  const full = el('details', 'qw-full');
  full.append(el('summary', '', '展开全部 ID'));
  for (const [label, ids] of [['提示 ID', run.prompt_ids], ['输入 ID', run.input_ids],
    ['生成 ID', run.generated_ids], ['各位置 Top-1', run.top1]]) {
    const field = el('label', '', label);
    const text = el('textarea');
    text.readOnly = true;
    text.rows = 3;
    text.value = ids.join(' ');
    field.append(text);
    full.append(field);
  }
  box.append(form, pager, range, table, full);
  show(0, false);
  return box;
}

export function qwen(data, { el, field, operators }) {
  const root = el('div', 'qw-report');
  const overview = el('section', 'panel');
  const head = el('div', 'run-title');
  const count = data.entries.length;
  head.append(el('h2', '', data.model_id), el('strong', 'qw-tag', '单节点 · 双窗口'));
  const flags = el('p', 'run-flags');
  for (const text of ['有界执行', '本地扩展算子', '无仿真时钟', '不可由 ISA v0.1 直接载入']) {
    flags.append(el('span', '', text));
  }
  overview.append(head, flags);
  const cards = el('div', 'qw-choices');
  const max = Math.max(...data.entries.map(row => row.device.requests));
  const comparison = el('div', 'qw-comparison');
  const detail = el('div', 'qw-detail');
  root.append(overview, detail);

  function panel(title, desc, id) {
    const block = el('section', 'panel');
    const heading = el('div', 'run-heading');
    heading.append(el('h2', '', title), el('span', '', desc));
    block.append(heading);
    block.id = id;
    return block;
  }
  function tokens(title, values, highlight = false) {
    const line = el('div', highlight ? 'qw-tokens qw-generated' : 'qw-tokens');
    line.append(el('span', '', title));
    for (const value of values) line.append(el('b', '', value));
    return line;
  }
  function proof(title, rows) {
    const group = el('details', 'qw-proof');
    const list = el('dl');
    for (const [name, value] of rows) list.append(el('dt', '', name), el('dd', '', value));
    group.append(el('summary', '', title), list);
    return group;
  }

  function project(row) {
    const other = data.entries.find(v => v.precision === row.precision && v.projection !== row.projection);
    comparison.replaceChildren();
    if (other) {
      const [tile, group] = row.projection === 'tile' ? [row, other] : [other, row];
      const diff = tile.device.requests - group.device.requests;
      const same = group.logits_sha256 === tile.logits_sha256 && group.generated_ids.join() === tile.generated_ids.join();
      comparison.append(el('b', '', row.precision.toUpperCase()),
        el('span', '', `分组比逐块${diff < 0 ? '多' : '少'} ${num(Math.abs(diff))} 帧（${(Math.abs(diff) / tile.device.requests * 100).toFixed(2)}%）`),
        el('strong', same ? 'qw-same' : 'qw-diff', same ? '输出摘要和 ID 一致' : '输出有差异'));
    }
    const greedy = row.type === 'greedy';
    const d = row.device;
    const archive = row.greedy_reference;
    const status = archive ? '参考档字段一致' : row.reference ? row.reference.valid ? '独立参考通过' : '独立参考有差异' :
      greedy ? '无独立参考' : '逐层校验通过';
    const output = panel(greedy ? '贪心生成' : '前缀计算', label(row), 'qw-output');
    const stats = el('div', 'run-stats');
    stats.append(field('位置提交', `${row.commits} / ${row.attempts}`, '提交次数 / 尝试次数'),
      field('投影分组', num(row.projection_groups), '每组至多 ' + num(row.max_projection_group_rows) + ' 行'),
      field('投影分块', num(row.projection_tiles), '投影乘加 ' + num(row.projection_macs)),
      field('数值证据', status, archive ? num(archive.elements) + ' 项 · 归档声明差异 0'
        : row.reference ? num(row.reference.elements) + ' 项 · 差异 ' + num(row.reference.mismatches)
        : greedy ? '未载入校验记录' : num(row.elements) + ' 项 · 差异 0',
      row.reference?.valid === false ? 'run-invalid' : row.reference || !greedy ? 'run-valid' : ''));
    output.append(stats);
    if (archive) {
      output.append(el('p', 'run-note', '独立 CPU 参考档声明有序量化结果逐位一致。管理台核对了三份运行文件的摘要、逐位置选词及反馈关系，未核对外部指定的参考档摘要，未读取或重算 logits。无原生执行、状态或实板比对。'));
    }
    if (greedy && count === 1 && row.positions > 32) output.append(positionTable(row, el));
    else {
      if (greedy) output.append(tokens('提示 ID', row.prompt_ids),
        tokens('生成 ID', row.generated_ids.length ? row.generated_ids : ['仅预填，无生成'], true));
      else output.append(tokens('输入 ID', row.input_ids));
      output.append(tokens('各位置 Top-1', row.top1));
    }
    if (row.reference) {
      const check = row.reference;
      output.append(el('p', 'run-note', `独立 CPU 报告 · 最大绝对误差 ${check.max_abs_error} · Top-1 ${check.top1_matches ? '一致' : '有差异'}。网页只核对报告间的 logits 摘要、位置数和 ID，未重新读取 logits。`));
    } else if (greedy) {
      output.append(el('p', 'run-note', '生成记录没有绑定独立校验结果。请使用包含参考记录的对照目录查看校验。'));
    } else {
      const block = el('details', 'qw-proof');
      block.append(el('summary', '', '24 个注意力层和输出头 · 最大绝对误差 ' + row.max_abs_error));
      const items = el('div', 'qw-list');
      for (const item of row.layers) {
        items.append(field(item.layer + ' · ' + layers[item.type], num(item.elements) + ' 项',
          '误差 ' + item.max_abs_error + ' · ' + num(item.projection_tiles) + ' 块'));
      }
      block.append(items);
      output.append(block);
    }
    if (row.aborted) {
      output.append(el('p', 'qw-abort', '中断点 ' + row.interrupt + ' · 已验证回滚 · 中断流量 ' +
        bytes(row.aborted_tensor_bytes) + ' 已计入总量。'));
    }

    const budget = panel('存储与流量', '含重试 · 单位 B', 'qw-storage');
    const capacities = el('div', 'qw-pools');
    for (const [name, limit, usage] of [
      ['DDR 分配', d.ddr_bytes, row.ddr_allocated_bytes],
      ['AXI 预留', d.axi_bytes, row.axi_reserved_bytes],
      ['DTCM 预留', d.dtcm_bytes, row.dtcm_reserved_bytes],
    ]) {
      const entry = el('div');
      const progress = el('progress');
      progress.max = limit;
      progress.value = usage;
      progress.setAttribute('aria-label', name);
      entry.append(el('span', '', name), el('b', '', (usage * 100 / limit).toFixed(2) + '%'),
        progress, el('small', '', num(usage) + ' / ' + num(limit)));
      capacities.append(entry);
    }
    const traffic = el('div', 'run-extra');
    traffic.append(field('DDR 读取', bytes(row.ddr_read_bytes)), field('DDR 写入', bytes(row.ddr_write_bytes)),
      field('权重大小', bytes(row.weight_bytes)), field('权重读取', bytes(row.weight_read_bytes)),
      field('循环状态与历史容量', bytes(row.recurrent_and_history_capacity_bytes)),
      field('KV 容量', bytes(row.kv_capacity_bytes)), field('单窗口容量', bytes(d.window_bytes)),
      field('Host 读取 logits', greedy ? bytes(row.host_logits_read_bytes) : '未提供'));
    budget.append(capacities, traffic, el('p', 'run-note',
      '外部张量读写合计 ' + bytes(row.external_tensor_bytes) + '。Host 读取 logits 单独计量。容量来自仿真约束，非板级实测。'));

    const wire = panel('请求帧与扩展操作', '帧格式 v0.1 · 不能直接重放', 'qw-ops');
    const stats2 = el('div', 'run-extra');
    stats2.append(field('请求帧', num(d.requests), bytes(d.request_bytes)),
      field('应答帧', num(d.replies), bytes(d.response_bytes)), field('DMA 锁检查', num(d.dma_locks_checked)),
      field('写回可见性检查', num(d.flush_visibility_checked)));
    const names = { causal_conv4_silu: '因果卷积与 SiLU', delta_coefficients: 'Delta 系数',
      delta_tile: 'Delta 分块', delta_unit: 'Delta 归一化', sigmoid_gate: 'Sigmoid 门控', unit_offset: '单位偏移' };
    const extensions = el('div', 'qw-list');
    for (const [name, n] of Object.entries(d.extensions)) {
      extensions.append(field(names[name], num(n) + ' 次', name));
    }
    wire.append(stats2, extensions, el('p', 'run-note',
      '本地扩展读取 ' + bytes(d.extension_read_bytes) + '，写入 ' + bytes(d.extension_write_bytes) +
      '。这六类操作不产生请求帧，不能仅靠帧计数还原执行。'));
    const inst = el('details', 'qw-proof');
    inst.append(el('summary', '', '帧指令计数 · ' + d.instructions.length + ' 组操作与格式'));
    const list = el('div', 'qw-list');
    for (const op of d.instructions) {
      list.append(field((operators[op.op] ?? '操作 ' + op.op) + ' · 格式 ' + op.fmt, num(op.count)));
    }
    inst.append(list);
    const hashes = [
      ['模型修订', row.revision], ['清单', row.manifest_sha256], ['结果', row.result_sha256],
      ['内存布局', row.layout_sha256],
    ];
    if (greedy) hashes.push(['logits 记录', row.logits_sha256]);
    if (row.reference) hashes.push(['独立校验', row.reference.report_sha256], ['F32 清单', row.reference.inventory_sha256]);
    if (archive) hashes.push(['参考档', archive.report_sha256], ['解码图像清单', archive.images_sha256],
      ['前 8 位置记录', archive.first_eight_logits_sha256]);
    if (d.operations_sha256) hashes.push(['操作日志记录', d.operations_sha256]);
    wire.append(inst, proof('归档摘要与模型修订', hashes),
      el('p', 'run-note', '本机只读取紧凑报告。未读取权重、二进制输出和操作日志，未连接设备。'));
    detail.replaceChildren(output, budget, wire);
  }

  if (count > 1) {
    for (const row of data.entries) {
      const button = el('button');
      const bar = el('progress');
      bar.value = row.device.requests;
      bar.max = max;
      bar.setAttribute('aria-label', label(row) + '请求帧数');
      button.append(el('strong', '', label(row)), el('b', '', num(row.device.requests) + ' 帧'), bar);
      button.onclick = () => {
        for (const item of cards.children) item.setAttribute('aria-pressed', String(item === button));
        project(row);
      };
      cards.append(button);
    }
    overview.append(cards, comparison, el('p', 'run-note', '横条表示请求帧数。无时延，无法计算加速比和吞吐率。'));
    cards.firstElementChild.click();
  } else {
    project(data.entries[0]);
  }
  return root;
}
