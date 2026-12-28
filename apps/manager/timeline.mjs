import { check, fields, hasEntry, nonnegative, object, readJSON } from './report-files.mjs';

const services = ['host_dispatch', 'control', 'ddr', 'uart_tx', 'uart_rx', 'cpu', 'data', 'wait'];
const laneOrder = [...services, 'control_endpoint', 'mcu_endpoint'];
const windowTrack = /^window-(0|[1-9]\d?)$/;
const global = key => key === 'host_dispatch' || key === 'control' || key === 'ddr' || windowTrack.test(key);
const bounds = (event, duration) => nonnegative(event.start_ns) && nonnegative(event.end_ns) &&
  event.end_ns >= event.start_ns && nonnegative(duration) && event.end_ns <= duration;

// Probe and RESET happen before the first workload batch or model position.
// Only the failed startup transaction contributes to this result. P1 reports
// the sequence directly, P2/P3 include a batch and P5 has a compact receipt.
export function startupFailure(experiment, result, model) {
  const stage = result.stage ?? result.stop_reason;
  if (stage !== 'probe' && stage !== 'reset') {
    check(result.startup == null && !['probe', 'reset'].includes(result.stop_reason), 'startup.stage');
    return {};
  }
  check(result.status !== 'OK' && result.numeric_checked !== true && result.numeric_valid == null &&
    (result.failed_batch == null || result.failed_batch === 0) &&
    (result.batch == null || result.batch === 0) && (result.seq == null || result.seq === 0) &&
    (!model || (result.stop_reason === stage && result.past === 0 && result.executed_numeric !== true &&
      result.positions?.length === 0 && result.generated_ids?.length === 0 && result.replayed_ids?.length === 0 &&
      (result.batch_count == null || result.batch_count === 0))), 'startup.failure');
  if (result.status === 'TIMEOUT') {
    const { timeout_ns, max_retries = 0 } = experiment;
    check(nonnegative(timeout_ns) && timeout_ns > 0 && nonnegative(max_retries) &&
      result.request_frames === max_retries + 1 &&
      (max_retries ? result.sim_time_ns >= timeout_ns * result.request_frames : result.sim_time_ns === timeout_ns),
      'startup.timeout');
  }
  let receipt = result.startup;
  if (!model && experiment.workload !== 'fill32') {
    check(Array.isArray(result.batches) && result.batches.length === 1 && object(result.batches[0]),
      'startup.batches');
    receipt = result.batches[0];
  }
  const startup = { stage, truncated: [] };
  if (receipt != null) {
    check(object(receipt) && receipt.batch === 0 && receipt.status === result.status &&
      receipt.start_ns === 0 && receipt.end_ns === result.sim_time_ns &&
      ['request_frames', 'response_frames', 'instructions', 'request_bytes', 'response_bytes']
        .every(k => receipt[k] === result[k]), 'startup.receipt');
    startup.batch = 0;
  }
  const tx = receipt ?? result;
  if (receipt != null || experiment.workload === 'fill32') {
    check(tx.seq === 0 && tx.epoch === (stage === 'probe' ? 0 : 1), 'startup.sequence');
    startup.seq = tx.seq;
  }
  return { startup };
}

function startupEvent(raw, event, report, experiment) {
  const { args: arg, name } = raw;
  const { resource } = arg;
  const failure = report.startup;
  const command = name === 'instruction_start';
  const allowed = command ? resource === 'cpu' : name === 'request_start'
    ? ['control', 'uart_tx'].includes(resource)
    : name === 'response_start' && ['control', 'uart_rx'].includes(resource);
  check(raw.cat === 'service' && allowed && event.batch === 0 &&
    (command ? event.instruction === 0 : event.instruction == null) &&
    (arg.stage == null || arg.stage === failure.stage) && arg.position == null && arg.layer == null &&
    arg.kv_head == null && event.attempt >= 1 && event.attempt <= report.request_frames &&
    (arg.seq == null || arg.seq === 0) && (arg.epoch == null || arg.epoch === (failure.stage === 'probe' ? 0 : 1)) &&
    event.start_ns < event.end_ns, 'trace.startup');
  if (name === 'request_start' && report.status === 'TIMEOUT' && event.attempt === report.request_frames) {
    check(event.start_ns + experiment.timeout_ns === report.sim_time_ns, 'trace.deadline');
  }
  failure.batch = event.batch;
  event.stage = failure.stage;
  if (Object.hasOwn(arg, 'incomplete')) {
    check(typeof arg.incomplete === 'boolean', 'trace.incomplete');
    if (arg.incomplete) {
      check(report.status === 'TIMEOUT' && event.end_ns === report.sim_time_ns, 'trace.incomplete');
      event.incomplete = true;
      if (!failure.truncated.includes(resource)) failure.truncated.push(resource);
    }
  }
  if (Object.hasOwn(arg, 'scheduled_end_ns')) {
    check(event.incomplete && nonnegative(arg.scheduled_end_ns) && arg.scheduled_end_ns > event.end_ns,
      'trace.scheduled_end_ns');
    event.scheduled_end_ns = arg.scheduled_end_ns;
  }
}

function builder(report, kind) {
  const tracks = new Map();
  let count = 0;
  function add(resource, event) {
    check(nonnegative(event.node) && event.node < report.node_count && nonnegative(event.batch) &&
      bounds(event, report.sim_time_ns), 'timeline.interval');
    const node = global(resource) ? null : event.node;
    const key = `${node}:${resource}`;
    if (!tracks.has(key)) tracks.set(key, { resource, node, events: [], busy_ns: 0 });
    tracks.get(key).events.push(event);
    count++;
  }
  function finish() {
    if (!count) return null;
    for (const track of tracks.values()) {
      let previous = 0;
      track.events.sort((a, b) => a.start_ns - b.start_ns || a.end_ns - b.end_ns);
      for (const event of track.events) {
        check(event.start_ns >= previous, 'timeline.overlap');
        previous = event.end_ns;
        track.busy_ns += event.end_ns - event.start_ns;
      }
    }
    if (kind === 'trace') {
      function matches(value, node, key) {
        if (value != null) check(value === (tracks.get(`${node}:${key}`)?.busy_ns ?? 0), 'timeline.total');
      }
      matches(report.host_dispatch_busy_ns, null, 'host_dispatch');
      if (report.host_dispatch_busy_ns > 0 && report.host_dispatches != null) {
        check(report.host_dispatches === tracks.get('null:host_dispatch')?.events.length, 'timeline.host_dispatches');
      }
      matches(report.ddr_busy_ns, null, 'ddr');
      matches(report.control_busy_ns, null, 'control');
      if (report.startup) {
        const requests = [...tracks.values()].flatMap(lane => lane.events.filter(e => e.name === 'request_start'));
        check(requests.length === report.request_frames &&
          requests.every((event, i) => event.attempt === i + 1 && (i > 0 || event.start_ns === 0)), 'trace.requests');
        // A started CPU interval contributes busy time. Only a completed
        // instruction can contribute to the execution count.
        let completed = 0;
        for (const lane of tracks.values()) {
          if (lane.resource === 'cpu') completed += lane.events.filter(e => !e.incomplete).length;
        }
        // Fabric commands have no CPU interval and may complete instantly.
        if (!tracks.has('null:control')) check(report.instructions === completed, 'trace.startup_instructions');
        for (const n of report.nodes) {
          const busy = key => tracks.get(`${n.node}:${key}`)?.busy_ns ?? 0;
          check(n.uart_busy_ns == null || n.uart_busy_ns === busy('uart_tx') + busy('uart_rx'), 'trace.uart');
        }
      }
      for (const n of report.nodes) {
        matches(n.cpu_busy_ns, n.node, 'cpu');
        matches(n.dma_busy_ns, n.node, 'data');
        matches(n.wait_ns, n.node, 'wait');
      }
    }
    const order = key => windowTrack.test(key) ? 100 + Number(key.slice(7)) : laneOrder.indexOf(key);
    const lanes = [...tracks.values()].sort((a, b) =>
      (a.node ?? -1) - (b.node ?? -1) || order(a.resource) - order(b.resource));
    report.timeline = { kind, interval_count: count, track_count: lanes.length };
    return {
      id: report.id, repetition: report.repetition, mode: report.mode, sim_time_ns: report.sim_time_ns,
      ...report.timeline, tracks: lanes,
    };
  }
  return { add, finish };
}

function fromBatches(result, report) {
  if (result.batches == null) return null;
  check(Array.isArray(result.batches) && result.batches.length <= 16384, 'timeline.count');
  const timeline = builder(report, 'endpoints');
  for (const item of result.batches) {
    check(object(item) && nonnegative(item.endpoint) && (item.endpoint & ~0x87) === 0 &&
      item.endpoint <= 0x87 && (item.node == null || item.node === (item.endpoint & 7)) &&
      typeof item.status === 'string' && /^[A-Z][A-Z0-9_]{0,47}$/.test(item.status), 'timeline.endpoint');
    const event = fields(item, ['start_ns', 'end_ns', 'ready_ns', 'batch', 'block', 'seq', 'endpoint',
      'request_bytes', 'response_bytes', 'instructions']);
    check(event.ready_ns == null || event.ready_ns <= event.start_ns, 'timeline.ready_ns');
    const resource = (item.endpoint & 0x80) ? 'control_endpoint' : 'mcu_endpoint';
    timeline.add(resource, { ...event, name: item.status, node: item.endpoint & 7 });
  }
  return timeline.finish();
}

// Use the simulator's exact integer times. The Chrome trace container uses
// microseconds and is checked separately, never used to derive elapsed time.
export function timelines(dir, manifest, results, reports) {
  if (!manifest.experiment.trace || !hasEntry(dir, 'trace.json')) {
    return reports.map((r, i) => fromBatches(results[i], r));
  }
  const { traceEvents } = readJSON(dir, 'trace.json', 16 * 1024 * 1024);
  check(Array.isArray(traceEvents) && traceEvents.length <= 65536, 'trace.count');
  const builders = reports.map(report => builder(report, 'trace'));
  for (const raw of traceEvents) {
    check(object(raw), 'trace.event');
    if (raw.ph === 'M') continue;
    const arg = raw.args;
    check(raw.ph === 'X' && ['service', 'wait', 'window'].includes(raw.cat) && object(arg) &&
      nonnegative(arg.repetition) && arg.repetition > 0 && arg.repetition <= builders.length &&
      typeof raw.name === 'string' &&
      ((raw.name === 'instruction_start' && reports[arg.repetition - 1].startup) ||
       /^(?:[A-Z][A-Z0-9_.]{0,47}|host_dispatch_start|request_start|response_start|generation [0-9]{1,12})$/.test(raw.name)),
    'trace.event');
    const i = arg.repetition - 1;
    const resource = arg.resource ?? raw.tid;
    const window = windowTrack.exec(resource);
    check(typeof resource === 'string' && (window
      ? raw.cat === 'window' && arg.window === Number(window[1]) && arg.window < reports[i].window_count
      : services.includes(resource) && raw.cat === (resource === 'wait' ? 'wait' : 'service')),
    'trace.resource');
    check(resource === 'host_dispatch' ? raw.name === 'host_dispatch_start' && arg.attempt === 0 :
      raw.name !== 'host_dispatch_start', 'trace.dispatch');
    const event = fields(arg, ['start_ns', 'end_ns', 'node', 'batch', 'instruction', 'block',
      'window', 'generation', 'bytes', 'attempt']);
    check(raw.ts === event.start_ns / 1000 && raw.dur === (event.end_ns - event.start_ns) / 1000 &&
      typeof arg.reason === 'string' && /^[a-z_]{0,40}$/.test(arg.reason), 'trace.timing');
    if (reports[i].startup) startupEvent(raw, event, reports[i], manifest.experiment);
    else if (reports[i].kind === 'model') {
      check(typeof arg.stage === 'string' && /^[a-z][a-z0-9_]{0,47}$/.test(arg.stage), 'trace.stage');
      Object.assign(event, { stage: arg.stage }, fields(arg, ['position', 'layer', 'kv_head']));
      check(event.position < reports[i].positions.length &&
        (event.layer == null || event.layer < reports[i].model.layers) &&
        (event.kv_head == null || event.kv_head < reports[i].model.kv_heads), 'trace.model');
    }
    builders[i].add(resource, { ...event, name: raw.name, reason: arg.reason });
  }
  return builders.map(b => b.finish());
}
