import { WebSocketServer } from 'ws';
import { parseObject } from './report-files.mjs';

// Bound each connection independently, including initial replay, terminal
// history, denial replies and keepalives. Never let a lagging tab block a job.
const LIMIT = 256 * 1024;
export function sendEvent(ws, data) {
  if (ws.readyState !== ws.OPEN) return false;
  if (ws.bufferedAmount + Buffer.byteLength(data) > LIMIT) {
    ws.close(1013, 'slow consumer');
    return false;
  }
  ws.send(data);
  return true;
}

export function eventStream(server, cluster, router, local) {
  const sockets = new WebSocketServer({ noServer: true, maxPayload: 2048 });
  const stamp = event_type => JSON.stringify({
    event_type, service_id: cluster.serviceId, cursor: String(cluster.cursor), server_time_ms: cluster.clock(),
  });
  function upgrade(req, socket, head) {
    let url;
    try { url = new URL(req.url, 'http://localhost'); } catch { return socket.destroy(); }
    const search = url.searchParams;
    if (!local(req, true) || !req.url.startsWith('/api/v1/events?') || url.hash ||
        search.size !== 2 || !search.has('service_id') || !search.has('cursor')) return socket.destroy();
    sockets.handleUpgrade(req, socket, head, ws => {
      ws.on('error', () => ws.terminate());
      ws.on('pong', bytes => {
        if (ws.challenge && bytes.equals(ws.challenge)) ws.challenge = null;
      });
      const id = search.get('service_id'), after = search.get('cursor');
      const gap = cluster.gap(id, after);
      if (gap) {
        if (sendEvent(ws, JSON.stringify(gap))) ws.close(1000);
        return;
      }
      for (const event of cluster.replay(id, after)) {
        if (!sendEvent(ws, JSON.stringify(event))) return;
      }
      if (!sendEvent(ws, stamp('ready'))) return;
      ws.on('message', (bytes, binary) => {
        if (ws.readyState !== ws.OPEN) return;
        if (binary) return ws.close(1008);
        try {
          const input = parseObject(bytes.toString(), 'subscription');
          if (input.action !== 'subscribe' || Object.keys(input).some(key =>
            !['action', 'session_id', 'generation', 'target_id', 'token', 'after'].includes(key))) {
            return ws.close(1008);
          }
          const response = router.subscribe(input, input.token, input.after);
          ws.binding = { session_id: input.session_id, generation: input.generation, target_id: input.target_id };
          sendEvent(ws, JSON.stringify(response));
        } catch {
          ws.binding = null;
          sendEvent(ws, JSON.stringify({ event_type: 'terminal.denied' }));
        }
      });
    });
  }
  const broadcast = event => {
    const data = JSON.stringify(event);
    for (const ws of sockets.clients) {
      if (event.event_type === 'session.ended' && ws.binding?.target_id === event.target_id &&
          ws.binding.generation === event.payload.generation) ws.binding = null;
      sendEvent(ws, data);
    }
  };
  const privateFrame = frame => {
    const data = JSON.stringify(frame);
    for (const ws of sockets.clients) {
      const binding = ws.binding;
      if (!binding || frame.session_id !== binding.session_id ||
          frame.generation !== binding.generation || frame.target_id !== binding.target_id) continue;
      sendEvent(ws, data);
    }
  };
  server.on('upgrade', upgrade);
  cluster.on('event', broadcast);
  router.on('frame', privateFrame);
  let sequence = 0n;
  return {
    // A transport pong proves liveness only. It must never renew a lease,
    // advance the data cursor, or generate a device observation.
    heartbeat() {
      if (!sockets.clients.size) return;
      const data = stamp('heartbeat');
      const challenge = Buffer.from(String(++sequence));
      for (const ws of sockets.clients) {
        if (ws.readyState !== ws.OPEN) continue;
        if (ws.challenge) { ws.terminate(); continue; }
        if (!sendEvent(ws, data)) continue;
        ws.challenge = challenge;
        ws.ping(challenge);
      }
    },
    close() {
      server.off('upgrade', upgrade);
      cluster.off('event', broadcast);
      router.off('frame', privateFrame);
      for (const ws of sockets.clients) ws.terminate();
      sockets.close();
    },
  };
}
