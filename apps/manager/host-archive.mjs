// Linux-only offline companion to --host-session. All input paths come from
// SteadyHost's fixed slots, never a manifest, log event or runtime_files key.
import { createHash } from 'node:crypto';
import { closeSync, fstatSync, futimesSync, lstatSync, mkdirSync, openSync, readdirSync, rmdirSync,
  unlinkSync, writeFileSync } from 'node:fs';
import { setImmediate } from 'node:timers/promises';
import { basename, dirname, join, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual as same } from 'node:util';
import { check, hasEntry, inChild, inDirectory, object, parseObject, readBytes } from './report-files.mjs';
import { SteadyHost } from './steady-host.mjs';
import { identity, pairedC, slots } from './steady-records.mjs';

const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const digest = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s);
const fingerprint = bytes => ({ bytes: bytes.length, sha256: sha(bytes) });
const encode = data => Buffer.from(JSON.stringify(data, null, 2) + '\n');
const asText = bytes => new TextDecoder('utf-8', { fatal: true }).decode(bytes);
const schema = 'siant-host-archive-v1';
const manifestName = 'manifest.json';
const tags = Object.keys(slots).sort();

// The generator hashes sorted, indented ASCII JSON with a trailing LF.
function ordered(value) {
  return object(value) ? Object.fromEntries(Object.keys(value).sort().map(k => [k, ordered(value[k])])) : value;
}

function bindings(path) {
  return inDirectory(path, dir => {
    // Fast refusal for a still-writing runtime. SteadyHost subsequently
    // validates the contents and linkage of every marker.
    inChild(dir, 'logs', logs => {
      for (const tag of tags) check(hasEntry(logs, tag + '.exit') && hasEntry(logs, tag + '.end') &&
        hasEntry(dir, tag + '-complete.json'), tag + ' 未完整闭合或缺少整程审阅');
    });
    const version = readBytes(dir, 'SOURCE', 128);
    const source = readBytes(dir, 'SOURCE.sha256', 256*1024);
    const binaries = readBytes(dir, 'BIN.sha256', 16*1024);
    const commits = asText(version).trimEnd().split('\n');
    const lines = asText(binaries).trimEnd().split('\n');
    const names = ['/SOURCE.sha256', '/build/bin/siant-fw-steady-plan', '/build/tests/firmware/libsiant-fw-replay.so'];
    // Compare the recorded common prefix without opening or publishing it.
    const prefix = lines[0].slice(66, -names[0].length);
    check(lines.length === 3 && names.every((name, i) =>
      digest(lines[i].slice(0,64)) && lines[i].slice(64) === '  ' + prefix + name) &&
      lines[0].startsWith(sha(source)), 'BIN.sha256');
    return { commits, version_sha256: sha(version), source_sha256: sha(source), bin_sha256: sha(binaries),
      planner_sha256: lines[1].slice(0,64), host_c_sha256: lines[2].slice(0,64) };
  });
}

function sourceInfo(input) {
  const { commits, version_sha256, source_sha256, bin_sha256, planner_sha256, host_c_sha256 } = input;
  check(Array.isArray(commits) && commits.length === 2 &&
    commits.every(v => typeof v === 'string' && /^[0-9a-f]{40}$/.test(v)) &&
    version_sha256 === sha(commits.join('\n') + '\n') &&
    [source_sha256, bin_sha256, planner_sha256, host_c_sha256].every(digest), 'SOURCE');
  return { commits, version_sha256, source_sha256, bin_sha256, planner_sha256, host_c_sha256 };
}

function runtime(row, origin, report, source) {
  const { config, header, runtime_files: files, runtime_sha256, planner_sha256 } = origin;
  const hal = row.mode === 'hal';
  const peer = hal ? header.hal19.peer_sha256 : source.host_c_sha256;
  check(object(files) && same(files, report.runtime_files) && Object.values(files).every(digest) &&
    sha(encode(ordered(files))) === runtime_sha256 &&
    files['fixtures/config.json'] === sha(encode(ordered(config))) &&
    files['fixtures/weights.bin'] === row.image_sha256 &&
    files['fixtures/keys.bin'] === config.sha256['keys.bin'] &&
    files['fixtures/values.bin'] === config.sha256['values.bin'] &&
    files['fixtures/siant-fw-steady-plan'] === planner_sha256 && planner_sha256 === source.planner_sha256 &&
    digest(peer) && files['fixtures/peer.so'] === peer &&
    (hal ? files['fixtures/port.elf'] === header.elf_sha256 : peer === header.peer_sha256),
    row.tag + ' runtime');
}

// This report version has only identifier-like strings and relative runtime
// file names. Check decoded keys as well to catch escaped path separators.
function portable(value, runtimeKeys = false) {
  const token = s => /^[a-zA-Z0-9_+.-]+$/.test(s) && s !== '.' && s !== '..';
  if (typeof value === 'string') check(token(value), 'unexpected text in report');
  else if (Array.isArray(value)) value.forEach(item => portable(item));
  else if (object(value)) for (const [key, item] of Object.entries(value)) {
    check(runtimeKeys ? key.split('/').every(token) : token(key), 'unexpected report field');
    portable(item, key === 'runtime_files');
  }
}

// SteadyHost already checked the complete, newline-terminated stream and
// trailer status. Keep the original JSON bytes through the terminal object.
function events(file, offline) {
  const end = file.bytes.indexOf('\n}\n');
  check(end >= 0, 'terminal JSON');
  const bytes = file.bytes.subarray(0, end+3);
  check(!offline || bytes.length === file.bytes.length, 'unexpected log trailer');
  const text = asText(bytes);
  check(/^[a-zA-Z0-9_+.,:"{} \n-]+$/.test(text), 'unexpected log text');
  for (const line of text.split('\n')) {
    if (line === '{') break;
    const event = JSON.parse(line);
    if (event.event === 'host_frame_wall_ns') check(Object.keys(event).length === 5 &&
      Object.keys(event.samples).every(k => /^[a-z0-9_+]+$/.test(k)), 'profile fields');
  }
  return bytes;
}

function checkClosure(row) {
  check(row.state === 'closed' && row.exit_code === 0 && row.closure === 'closed' &&
    row.progress.positions === 512 && row.saved.positions === 512 && row.receipt?.session_complete &&
    row.review === 'linked' && (row.mode === 'c' || row.peer === 'aligned'),
    row.tag + ' 未完整闭合或审阅不一致，状态 ' + row.state + '，审阅 ' + row.review);
}

// Batch counts differ by schedule. The actual values and all token decisions
// for each precision must agree across the two C schedules.
function compareSchedules(files) {
  for (const [paired, pipeline] of [['steady4c','steady4l'], ['steady8p','steady8l'], ['steadyfp','steadyfl']]) {
    const variants = [paired, pipeline].map(tag => {
      const report = files.get('cases/' + tag + '/report.json').data;
      const { image_sha256, checkpoints_sha256, final_kv_sha256 } = report;
      return { image_sha256, checkpoints_sha256, final_kv_sha256,
        steps: report.steps.map(({ batches, ...values }) => values) };
    });
    check(same(...variants), paired + ' / ' + pipeline);
  }
}

function collect(path, archived) {
  const cluster = { clock: Date.now }, captured = new Map();
  const source = sourceInfo(archived ? archived.source : bindings(path));
  new SteadyHost(path, cluster, captured);
  const files = {}, sessions = {}, payload = new Map();
  let full_index_sha256;
  for (const row of [...cluster.host_sessions].sort((a,b) => Number(a.mode === 'hal') - Number(b.mode === 'hal'))) {
    checkClosure(row);
    const { tag, mode, precision, schedule, rx, began_ms, ended_ms, exit_code, image_sha256,
      origin_sha256, report_sha256 } = row;
    const origin = captured.get('cases/' + tag + '/origin.json').data;
    const report = captured.get('cases/' + tag + '/report.json').data;
    const review = captured.get(tag + '-complete.json').data;
    runtime(row, origin, report, source);
    full_index_sha256 ??= review.full_index_sha256;
    check(review.full_index_sha256 === full_index_sha256, tag + ' Full index');
    if (mode === 'c') check(review.peer_origin_sha256 == null && review.peer_report_sha256 == null, tag + ' C review');
    const log = captured.get('logs/' + tag + '.log');
    const json = events(log, !!archived);
    const original = archived ? archived.sessions[tag]?.original_log : fingerprint(log.bytes);
    check(object(original) && Number.isSafeInteger(original.bytes) && original.bytes >= json.length && original.bytes <= 192*1024 &&
      digest(original.sha256) && (original.bytes !== json.length || original.sha256 === sha(json)), tag + ' original log');
    sessions[tag] = { mode, precision, schedule, rx, peer: pairedC[tag] ?? null, began_ms, ended_ms, exit_code,
      positions: row.progress.positions, generated: row.progress.generated, snapshots: report.snapshots.length,
      verified_binary32: row.receipt.verified_binary32, image_sha256, runtime_sha256: origin.runtime_sha256,
      origin_sha256, report_sha256, review_sha256: row.receipt.sha256,
      original_log: { bytes: original.bytes, sha256: original.sha256 } };
    log.bytes = json;
  }
  compareSchedules(captured);
  check(captured.size === tags.length * 39, 'file count');
  for (const name of [...captured.keys()].sort()) {
    const { bytes, data } = captured.get(name);
    if (name.endsWith('.json')) portable(data);
    payload.set(name, bytes);
    files[name] = fingerprint(bytes);
  }
  const manifest = { schema, simulated: true, hardware_verified: false, deployable: false, timed: false,
    source, full_index_sha256, sessions, files };
  return { manifest, payload, rows: cluster.host_sessions, captured };
}

// Enumerate the archive only. The runtime may contain unrelated multi-GB
// state, additional reviews and executables. Never walk it.
function exactTree(root, files) {
  const tree = new Map();
  for (const file of [manifestName, ...files.keys()]) {
    const parts = file.split('/');
    let dir = tree;
    for (const name of parts.slice(0,-1)) {
      if (!dir.has(name)) dir.set(name, new Map());
      dir = dir.get(name);
    }
    dir.set(parts.at(-1), null);
  }
  function walk(fd, entries) {
    const names = readdirSync('/proc/self/fd/' + fd);
    check(names.length === entries.size && names.every(name => entries.has(name)), 'unexpected archive entries');
    for (const [name, children] of entries) if (children) inChild(fd, name, child => walk(child, children));
  }
  walk(root, tree);
}

// Both inputs have passed their own readers. A matching Full index or
// complete segment coverage alone does not identify a continuous run.
export function matchContinuous(tag, file, full, feedback) {
  const { name: key, schedule, rx } = identity(tag);
  const { data: report, hash: report_sha256 } = file;
  const { index, cases, segments } = feedback;
  const label = tag + ' / ' + key + ' / ' + schedule + ' RX' + rx;
  check(index.hal_review && segments, 'Host 联合核对缺少 HAL 审核索引');
  check(index.hal_review.full_sha256 === full && index.sha256.full === full, label + ' Full 索引不一致');
  const item = cases.get(key);
  const run = segments.get(key)?.runs.find(r => r.kind === 'continuous' && r.schedule === schedule && r.rx === rx);
  check(run, label + ' 缺少 HAL 整程连跑记录');
  check(report.name === key && report.schedule === schedule && report.rx === rx &&
    run.report_sha256 === report_sha256 && report.header.elf_sha256 === run.elf_sha256 &&
    report.image_sha256 === item.image_sha256 && report.mmio === run.mmio, label + ' 整程报告或来源不一致');
  check(report.cumulative.batches === run.workload_batches &&
    report.cumulative.observations.arm_workload_batches === run.mcu_frames, label + ' 批次或 MCU 生成帧不一致');
  const reference = item.long;
  const counts = reference.schedules.find(r => r.schedule === schedule).batches;
  // SteadyHost has already checked 333 checkpoints per position. The HAL
  // reader binds the digest and total batches to these exact Full steps.
  for (const [i, { batches, checkpoints, ...step }] of report.steps.entries()) {
    check(batches === counts[i] && same(step, reference.steps[i]), label + ' 推理位置 ' + i + ' 不一致');
  }
  check(report.checkpoints_sha256 === reference.checkpoints_sha256 &&
    same(report.generated_ids, reference.generated_ids), label + ' 累计读回或选词不一致');
  return { tag, key, schedule, rx, report_sha256, positions: report.steps.length, generated: report.generated_ids.length };
}

function inspectArchive(path, { original, expected, feedback }) {
  check(expected === undefined || digest(expected), '--host-archive-sha256');
  return inDirectory(path, dir => {
    const bytes = readBytes(dir, manifestName, 128*1024);
    const manifest_sha256 = sha(bytes);
    check(expected === undefined || expected === manifest_sha256, 'Host 归档清单与预期摘要不符');
    const parsed = parseObject(asText(bytes), manifestName);
    check(parsed.schema === schema && object(parsed.source) && object(parsed.sessions), manifestName);
    const { manifest, payload, rows, captured } = collect(path, parsed);
    exactTree(dir, payload);
    check(bytes.equals(encode(manifest)), 'manifest mismatch');
    if (original) check(bytes.equals(encode(collect(original).manifest)), 'original mismatch');
    const summary = { schema, manifest_sha256, sessions: tags.length, files: payload.size,
      bytes: bytes.length + Object.values(manifest.files).reduce((sum, f) => sum + f.bytes, 0),
      compared_to_original: !!original };
    if (feedback) {
      summary.continuous = Object.keys(pairedC).map(tag => matchContinuous(tag,
        captured.get('cases/' + tag + '/report.json'), manifest.full_index_sha256, feedback));
      summary.hal_review_sha256 = feedback.index.hal_review.review_sha256;
    }
    return { summary, rows };
  });
}

export function verifyArchive(path, original) {
  return inspectArchive(path, { original }).summary;
}

function freeze(value) {
  if (value && typeof value === 'object') {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}

export function openHostArchive(path, expected, feedback) {
  // Keep only the rows from the verified read. Never reopen the files to
  // populate the service or report the extraction time as original evidence.
  const { summary, rows } = inspectArchive(path, { expected, feedback });
  for (const row of rows) row.progress.modified_ms = row.ended_ms;
  const info = { ...summary, expected_matched: expected !== undefined };
  if (feedback) {
    // Bind the two supplementary responses to this startup, too. The
    // published HAL review digest always refers to the original bytes.
    feedback.index.host_archive = info;
    for (const { key } of info.continuous) {
      const group = feedback.segments.get(key);
      group.host_archive = info;
      feedback.index.hal_review.records[key].sha256 = sha(JSON.stringify(group));
    }
  }
  return freeze({ rows, info });
}

// Only roll back entries we created. An unrelated file, a modified payload
// or a competing destination must survive a failed or cancelled export.
function discard(created) {
  for (const [path, before] of [...created].reverse()) {
    try {
      const now = lstatSync(path, { bigint: true });
      if (now.dev !== before.dev || now.ino !== before.ino) continue;
      if (before.isDirectory()) rmdirSync(path);
      else if (now.ctimeNs === before.ctimeNs && now.size === before.size) unlinkSync(path);
    } catch (error) {
      if (!['ENOENT', 'ENOTDIR', 'ENOTEMPTY'].includes(error.code)) throw error;
    }
  }
}

function* exportSteps(original, destination) {
  const root = resolve(original), output = resolve(destination);
  check(output !== root && !output.startsWith(root + sep), '输出不能位于来源目录内');
  inDirectory(dirname(output), parent => check(!hasEntry(parent, basename(output)), '输出目录已存在'));
  const { manifest, payload } = collect(root);
  yield;
  const created = new Map();
  function mkdir(dir) {
    if (created.has(dir)) return;
    if (dir !== output) mkdir(dirname(dir));
    mkdirSync(dir, { mode: 0o700 });
    created.set(dir, lstatSync(dir, { bigint: true }));
  }
  // A local export should show the recorded end, not the time of copying.
  const ends = new Map(Object.entries(manifest.sessions).map(([tag, row]) =>
    ['logs/' + tag + '.log', new Date(row.ended_ms)]));
  function save(name, bytes) {
    const path = join(output, name);
    mkdir(dirname(path));
    const fd = openSync(path, 'wx', 0o600);
    try {
      writeFileSync(fd, bytes);
      const end = ends.get(name);
      if (end) futimesSync(fd, end, end);
    } finally {
      try { created.set(path, fstatSync(fd, { bigint: true })); }
      finally { closeSync(fd); }
    }
  }
  let complete = false;
  try {
    for (const [name, bytes] of payload) save(name, bytes);
    save(manifestName, encode(manifest));
    yield;
    const summary = verifyArchive(output, root);
    yield;
    complete = true;
    return summary;
  } finally {
    if (!complete) discard(created);
  }
}

export function exportArchive(original, destination) {
  const steps = exportSteps(original, destination);
  let step = steps.next();
  while (!step.done) step = steps.next();
  return step.value;
}

// Synchronous parsing and writes defer signal callbacks. Give the CLI an
// event-loop turn between stages and before accepting the verified output.
async function exportCommand(original, destination) {
  const steps = exportSteps(original, destination);
  let cancelled;
  const cancel = signal => { cancelled ??= signal; };
  process.on('SIGINT', cancel);
  process.on('SIGTERM', cancel);
  try {
    for (;;) {
      const step = steps.next();
      if (step.done) return step.value;
      await setImmediate();
      if (cancelled) {
        process.exitCode = cancelled === 'SIGINT' ? 130 : 143;
        throw new Error('收到 ' + cancelled + '，已取消');
      }
    }
  } finally {
    try { steps.return(); }
    finally {
      process.off('SIGINT', cancel);
      process.off('SIGTERM', cancel);
    }
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [command, path, other, ...extra] = process.argv.slice(2);
  try {
    if (!path || other === '' || extra.length || !(command === 'verify' || (command === 'export' && other))) {
      throw new Error('host-archive.mjs export <steady-runtime> <全新目录> | verify <导出目录> [<原始根>]');
    }
    console.log(JSON.stringify(command === 'export' ? await exportCommand(path, other) : verifyArchive(path, other)));
  } catch (error) {
    console.error('Host 归档失败，' + (error.code === 'EEXIST' ? '输出目录已存在' : error.message));
    process.exitCode ||= 1;
  }
}
