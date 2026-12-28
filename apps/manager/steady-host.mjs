import { createHash } from 'node:crypto';
import { lstatSync } from 'node:fs';
import { check, hasEntry, inChild, inDirectory, parseObject, readBytes } from './report-files.mjs';
import { appendPart, begin, checkFinal, checkOrigin, checkReview, comparePeer, folder, identity,
  pairedC, parseProgress, slots } from './steady-records.mjs';

export const staleMs = 600000;
const sha = data => createHash('sha256').update(data).digest('hex');
const utf8 = data => new TextDecoder('utf-8', { fatal: true }).decode(data);
const asJson = data => parseObject(utf8(data), 'record');
const timestamp = data => {
  const value = utf8(data).trim();
  const ms = Date.parse(value);
  check(new Date(ms).toISOString().replace('.000Z', 'Z') === value, 'timestamp');
  return ms;
};
const exitCode = data => {
  const value = utf8(data).trim();
  check(/^(0|[1-9]\d{0,2})$/.test(value) && Number(value) <= 255, 'exit');
  return Number(value);
};

function stamp(dir, name, max) {
  const stat = lstatSync('/proc/self/fd/' + dir + '/' + name, { bigint: true });
  check(stat.isFile() && stat.nlink === 1n && stat.size <= max, 'file');
  return { id: [stat.dev,stat.ino,stat.ctimeNs,stat.mtimeNs,stat.size].join('-'),
    mtime: Number(stat.mtimeMs), empty: stat.size === 0n };
}

// One bounded cache per configured manager. Fixed file slots only. Do not
// follow paths from an event, summary, shell command or HTTP parameter.
class Source {
  cache = new Map();
  checked = new Map();

  read(dir, name, relative, max, parse = asJson, variant = '') {
    const key = relative + variant;
    const before = stamp(dir, name, max);
    const cached = this.cache.get(key);
    if (cached?.id === before.id) return cached;
    const bytes = before.empty ? Buffer.alloc(0) : readBytes(dir, name, max);
    check(stamp(dir, name, max).id === before.id, 'changed while reading');
    const next = { ...before, hash: sha(bytes), data: parse(bytes) };
    // Offline export keeps the exact bytes checked on this one poll.
    // The live manager retains only parsed records, never raw logs.
    this.capture?.set(relative, { ...next, bytes });
    this.cache.set(key, next);
    return next;
  }
}

function initial(tag) {
  return { tag, source: 'steady_host', ...identity(tag), simulated: true, hardware_verified: false,
    deployable: false, physical_protocol: null,
    external_access: false, timed: false, state: 'waiting', log: 'missing', snapshot: 'pending',
    closure: 'pending', review: 'absent', peer: 'unavailable', began_ms: null, ended_ms: null,
    exit_code: null, progress: null, saved: null, receipt: null };
}

function readSession(source, logs, dir, row, clock, previous) {
  const { tag } = row;
  const readLog = (suffix, size, parse, variant = '') =>
    source.read(logs, tag + suffix, 'logs/' + tag + suffix, size, parse, variant);
  if (hasEntry(logs, tag + '.exit')) row.exit_code = readLog('.exit', 16, exitCode).data;
  if (hasEntry(logs, tag + '.end')) row.ended_ms = readLog('.end', 40, timestamp).data;
  if (row.exit_code !== null && row.exit_code !== 0) row.closure = 'aborted';
  if (!hasEntry(logs, tag + '.begin') || !hasEntry(dir, 'origin.json') || !hasEntry(logs, tag + '.log')) {
    row.state = 'missing';
    return;
  }
  row.began_ms = readLog('.begin', 40, timestamp).data;
  const now = clock();
  check(row.began_ms <= now && (row.ended_ms === null ||
    (row.ended_ms >= row.began_ms && row.ended_ms <= now)), 'time');
  const origin = source.read(dir, 'origin.json', 'cases/' + tag + '/origin.json', 32*1024);
  checkOrigin(tag, origin.data);
  row.origin_sha256 = origin.hash;
  row.image_sha256 = origin.data.config.image_sha256;
  const { profile } = origin.data.config;
  const file = readLog('.log', 192*1024, bytes => parseProgress(utf8(bytes), profile), String(profile));
  const log = file.data, last = log.rows.at(-1);
  row.log = log.partial ? 'partial' : 'read';
  if (last) {
    const sameRun = row.began_ms === previous?.began_ms && origin.hash === previous.origin_sha256;
    const unchanged = sameRun && previous.progress?.position === last.position &&
      previous.progress?.sha256 === last.sha256;
    row.progress = { position: last.position, positions: log.rows.length, generated: Math.max(0, log.rows.length-4),
      top1: last.top1, sha256: last.sha256, last_batches: last.batches, batches: log.batches,
      modified_ms: unchanged ? previous.progress.modified_ms : file.mtime };
  }
  const parts = [], old = source.checked.get(tag);
  row.snapshot = 'reading';
  for (const marker of log.snapshots) {
    const name = folder(marker.positions);
    const part = hasEntry(dir, name) && inChild(dir, name, d => hasEntry(d, 'report.json') &&
      source.read(d, 'report.json', 'cases/' + tag + '/' + name + '/report.json', 64*1024));
    if (!part) {
      row.snapshot = row.state = 'missing';
      return;
    }
    parts.push(part);
  }
  // Metadata is checked every poll, including for older files. Reuse
  // validated counts only while every dependency is still the same file.
  const reuse = old && old.origin === origin && old.log === log && parts.every((p,i) => old.parts[i] === p);
  const state = reuse ? old.state : begin();
  if (!reuse) for (const part of parts) appendPart(state, origin.data, log, part.data, part.hash);
  row.snapshot = state.parts.length ? 'recorded' : 'pending';
  if (state.parts.length) {
    const { steps, batches, checkpoints_sha256, requests_sha256, replies_sha256 } = state.parts.at(-1).cumulative;
    row.saved = { positions: steps, batches, checkpoints_sha256, requests_sha256, replies_sha256, nodes: state.nodes };
  }
  let closureHash = null, report;
  if (row.closure === 'aborted') row.state = 'interrupted';
  else if (row.exit_code !== null) {
    row.closure = 'invalid';
    check(!log.partial && log.done && row.ended_ms !== null && (log.exit === null || log.exit === 0), 'terminal');
    report = source.read(dir, 'report.json', 'cases/' + tag + '/report.json', 512*1024);
    if (!reuse || old.report !== report) checkFinal(state, origin.data, report.data);
    closureHash = row.report_sha256 = report.hash;
    row.closure = row.state = 'closed';
  } else {
    // A writer can publish a step while this poll is reading older slots.
    // Comparing to the start of the poll would make that step look future-dated.
    const age = clock() - (row.progress?.modified_ms ?? row.began_ms);
    row.state = age < 0 ? 'clock' : age >= staleMs ? 'stale' : log.partial ? 'partial' :
      log.done || row.ended_ms ? 'finishing' : last ? 'observed' : 'waiting';
  }
  source.checked.set(tag, { origin, log, state, parts, report });
  return { origin, log, state, closureHash };
}

function attachReview(root, source, row, run, peer) {
  if (row.mode === 'hal' && peer?.closureHash && run.log.rows.length) {
    try {
      comparePeer(run.state, run.log, run.origin.data, peer);
      row.peer = 'aligned';
    } catch { row.peer = 'different'; }
  }
  let n = 512, file = row.tag + '-complete.json';
  if (!hasEntry(root, file)) {
    if (row.mode !== 'hal') return;
    n = run.state.steps.length;
    while (n > 0 && !hasEntry(root, row.tag + '-' + n + '.json')) n -= 16;
    if (!n) return;
    file = row.tag + '-' + n + '.json';
  }
  if (row.mode === 'hal' && (!peer?.review || row.peer !== 'aligned')) {
    row.review = 'no_peer';
    return;
  }
  const report = source.read(root, file, file, 48*1024);
  const receipt = report.data;
  checkReview(run.state, run.origin, run.closureHash, receipt, n, peer);
  check(receipt.session_complete === file.endsWith('-complete.json'), 'review kind');
  run.review = receipt;
  row.review = 'linked';
  row.receipt = { positions: n, generated: receipt.generated, verified_binary32: receipt.verified_binary32,
    session_complete: receipt.session_complete, sha256: report.hash };
}

export class SteadyHost {
  #source = new Source();

  constructor(path, cluster, capture) {
    this.#source.capture = capture;
    this.path = path;
    this.cluster = cluster;
    // An expressly configured root must exist and be local. Disappearance
    // after startup is a source failure, never a device fault or a lease.
    inDirectory(path, root => inChild(root, 'cases', () => inChild(root, 'logs', () => {})));
    cluster.host_sessions = [];
    this.poll();
  }

  poll() {
    const { cluster } = this;
    const rows = Object.keys(slots).map(initial);
    try {
      inDirectory(this.path, root => inChild(root, 'cases', cases => inChild(root, 'logs', logs => {
        const peers = new Map();
        for (const row of [...rows].sort((a,b) => Number(a.mode === 'hal') - Number(b.mode === 'hal'))) {
          const { tag } = row;
          try {
            if (!hasEntry(cases, tag)) {
              row.state = hasEntry(logs, tag + '.log') ? 'missing' : 'absent';
              continue;
            }
            const prior = cluster.host_sessions.find(r => r.tag === tag);
            const run = inChild(cases, tag, dir => readSession(this.#source, logs, dir, row, cluster.clock, prior));
            if (!run) continue;
            try { attachReview(root, this.#source, row, run, peers.get(pairedC[tag])); }
            catch { row.review = 'invalid'; }
            if (row.mode === 'c') peers.set(tag, run);
          } catch {
            if (row.snapshot === 'reading') row.snapshot = 'invalid';
            else if (row.log === 'missing') row.log = 'invalid';
            row.state = row.closure === 'aborted' ? 'interrupted' : 'invalid';
          }
        }
      })));
    } catch {
      for (const row of rows) {
        const previous = cluster.host_sessions.find(r => r.tag === row.tag);
        row.state = previous?.state === 'absent' ? 'absent' : 'unavailable';
      }
    }
    for (const [i, row] of rows.entries()) {
      const old = cluster.host_sessions[i];
      if (old) {
        const { revision, ...prior } = old;
        if (JSON.stringify(row) === JSON.stringify(prior)) continue;
        row.revision = String(BigInt(revision) + 1n);
      } else row.revision = '1';
      cluster.host_sessions[i] = row;
      if (old) cluster.publish('host.observed', null, row);
    }
  }
}
