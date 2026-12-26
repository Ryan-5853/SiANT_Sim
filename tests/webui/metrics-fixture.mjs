import { rounds } from './timeline-fixture.mjs';

export function metricsFixture(t) {
  const fixture = rounds(t);
  const { result, manifest, traceEvents, save } = fixture;
  manifest.experiment.repetitions = 1;
  manifest.hardware.host = { dispatch_ns: 400 };
  Object.assign(result, result.repetitions[0], {
    effective_macs: 16777216, executed_macs: 16777216, effective_macs_per_second: 167772160,
    longest_window_ns: 2997348, cpu_busy_max_over_mean: 1, weight_read_factor: 1,
    weight_read_bytes: 16793600, distinct_weight_bytes: 16793600, request_frames: 4,
    host_dispatches: 4, host_dispatch_busy_ns: 1600, host_dispatch_wait_ns: 2400,
    host_dispatch_utilization: 1600 / 100000000,
  });
  delete result.repetitions;
  traceEvents.splice(16);
  for (const node of result.nodes) {
    const start_ns = node.node * 400;
    traceEvents.push({
      ph: 'X', cat: 'service', name: 'host_dispatch_start', ts: start_ns / 1000, dur: 0.4,
      args: { resource: 'host_dispatch', start_ns, end_ns: start_ns + 400, attempt: 0,
        batch: 2, node: node.node, repetition: 1, reason: '' },
    });
    const primary = { cpu: 20000000, wait: 100, dma: 9999900,
      frame_serial: 64000000, ddr_contention: 50000, port_busy: 120, window_not_ready: 760, barrier: 400 };
    primary.idle = result.sim_time_ns - Object.values(primary).reduce((a, b) => a + b);
    Object.assign(node, { primary_ns: primary, longest_window_ns: result.longest_window_ns,
      axi_high_water_bytes: 2020, axi_valid_bytes: 2000, axi_gap_bytes: 20,
      dtcm_high_water_bytes: 2304, dtcm_valid_bytes: 2200 });
  }
  result.primary_ns = Object.fromEntries(Object.entries(result.nodes[0].primary_ns).map(([k,v]) => [k, v * 4]));
  save();
  return fixture;
}
