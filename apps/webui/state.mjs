// Shared by the browser and deterministic replay tests. A missing sequence
// number requires a new snapshot, even when the next payload looks newer.
export function applyEvent(snapshot, event) {
  if (event?.service_id !== snapshot.service_id || event.event_type === 'gap' ||
      typeof event.cursor !== 'string' || !/^(0|[1-9][0-9]{0,19})$/.test(event.cursor)) return 'gap';
  const incoming = BigInt(event.cursor);
  const current = BigInt(snapshot.cursor);
  if (['ready', 'heartbeat'].includes(event.event_type)) {
    return current === incoming && Number.isSafeInteger(event.server_time_ms) ? event.event_type : 'gap';
  }
  if (typeof event.revision !== 'string' || !/^(0|[1-9][0-9]{0,19})$/.test(event.revision) ||
      !event.payload || typeof event.payload !== 'object') return 'gap';
  if (incoming <= current) return 'duplicate';
  if (incoming !== current + 1n) return 'gap';

  if (['session.ended', 'job.step', 'alert.raised'].includes(event.event_type)) {
    snapshot.cursor = event.cursor;
    return 'updated';
  }
  if (event.event_type === 'job.changed') {
    const index = snapshot.jobs.findIndex(job => job.job_id === event.job_id);
    snapshot.cursor = event.cursor;
    if (index >= 0 && BigInt(event.revision) <= BigInt(snapshot.jobs[index].revision)) return 'duplicate';
    if (index < 0) snapshot.jobs.unshift(event.payload);
    else snapshot.jobs[index] = event.payload;
    snapshot.jobs = snapshot.jobs.slice(0, 25);
    return 'updated';
  }
  if (event.event_type === 'router.changed') {
    const index = snapshot.routers.findIndex(r => r.router_id === event.payload.router_id);
    if (index < 0) return 'gap';
    snapshot.cursor = event.cursor;
    if (BigInt(event.revision) <= BigInt(snapshot.routers[index].revision)) return 'duplicate';
    snapshot.routers[index] = event.payload;
    return 'updated';
  }
  const targets = snapshot.targets;
  const index = targets.findIndex(t => t.target_id === event.target_id);
  if (index < 0 || event.event_type !== 'device.observed') return 'gap';
  snapshot.cursor = event.cursor;
  if (BigInt(event.revision) <= BigInt(targets[index].revision)) return 'duplicate';
  targets[index] = event.payload;
  return 'updated';
}

export function fresh(field, now) {
  return field != null && field.value != null && now - field.received_at_ms < field.ttl_ms;
}

export function stateOf(target, now) {
  const state = target.fields.state;
  if (!state?.value) return 'UNKNOWN';
  return fresh(state, now) ? state.value : 'STALE';
}

export function selectedIds(snapshot, boards, targets) {
  const ids = new Set(targets);
  for (const board of snapshot.boards) {
    if (boards.includes(board.board_id)) board.target_ids.forEach(id => ids.add(id));
  }
  return snapshot.targets.filter(t => ids.has(t.target_id) && t.mode === 'mock').map(t => t.target_id);
}
