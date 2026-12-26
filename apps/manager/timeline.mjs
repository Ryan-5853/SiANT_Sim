import { check, fields, hasEntry, nonnegative, object, readJSON } from './report-files.mjs';

const services = ['host_dispatch', 'control', 'ddr', 'uart_tx', 'uart_rx', 'cpu', 'data', 'wait'];
const laneOrder = [...services, 'control_endpoint', 'mcu_endpoint'];
const windowTrack = /^window-(0|[1-9]\d?)$/;
const global = key => key === 'host_dispatch' || key === 'control' || key === 'ddr' || windowTrack.test(key);
const bounds = (event, duration) => nonnegative(event.start_ns) && nonnegative(event.end_ns) &&
  event.end_ns >= event.start_ns && nonnegative(duration) && event.end_ns <= duration;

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
      /^(?:[A-Z][A-Z0-9_.]{0,47}|host_dispatch_start|request_start|response_start|generation [0-9]{1,12})$/.test(raw.name),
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
    if (reports[i].kind === 'model') {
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
