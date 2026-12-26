import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { parseArgs } from 'node:util';
import { pathToFileURL } from 'node:url';
import { WebSocketServer } from 'ws';
import { Cluster, Problem } from './cluster.mjs';
import { Arbiter } from './debug/arbiter.mjs';
import { Queue } from './jobs/queue.mjs';
import { Journal, defaultJournal } from './jobs/journal.mjs';
import { PreviewService } from './preview.mjs';
import { openSimulation } from './simulation.mjs';

const routes = new Map([
  ['/', 'index.html'], ['/style.css', 'style.css'], ['/app.mjs', 'app.mjs'],
  ['/state.mjs', 'state.mjs'], ['/icons.svg', 'icons.svg'],
  ['/terminal.mjs', 'terminal.mjs'], ['/terminal.css', 'terminal.css'],
  ['/jobs.mjs', 'jobs.mjs'], ['/jobs.css', 'jobs.css'],
  ['/configuration.mjs', 'configuration.mjs'], ['/configuration.css', 'configuration.css'],
  ['/simulation.mjs', 'simulation.mjs'], ['/simulation.css', 'simulation.css'],
  ['/comparison.mjs', 'comparison.mjs'], ['/comparison.css', 'comparison.css'],
  ['/timeline.mjs', 'timeline.mjs'], ['/timeline.css', 'timeline.css'],
  ['/model.mjs', 'model.mjs'], ['/model.css', 'model.css'],
  ['/design.mjs', 'design.mjs'], ['/design.css', 'design.css'],
  ['/audit.mjs', 'audit.mjs'], ['/audit.css', 'audit.css'],
]);
const types = { html: 'text/html', css: 'text/css', mjs: 'text/javascript', svg: 'image/svg+xml' };

// A forwarded loopback port need not equal our listening port. Never accept
// a browser from another origin, or an arbitrary domain resolving to localhost.
function local(req, requireOrigin = false) {
  const { host, origin } = req.headers;
  if (!/^(127\.0\.0\.1|localhost)(:[0-9]{1,5})?$/.test(host)) return false;
  if (requireOrigin || origin) return origin === `http://${host}`;
  return true;
}

function json(res, value, status = 200) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(value));
}

async function body(req, limit = 8192) {
  if (req.headers['content-type']?.split(';')[0] !== 'application/json') {
    throw new Problem(415, 'JSON_REQUIRED', '需要 JSON 请求');
  }
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > limit) throw new Problem(413, 'TOO_LARGE', `请求超过 ${limit} 字节`);
    chunks.push(chunk);
  }
  try {
    const data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
    if (data && typeof data === 'object' && !Array.isArray(data)) return data;
  } catch { /* Return a stable client-facing error below. */ }
  throw new Problem(400, 'BAD_JSON', '请求必须是 JSON 对象');
}

export function createManager({
  cluster = new Cluster(), tickMs = 2000, stageMs = 400, journal, firmware, simulation,
} = {}) {
  const reports = openSimulation(simulation);
  const previews = new PreviewService();
  const db = journal ?? new Journal();
  const router = new Arbiter(cluster, undefined, db);
  const queue = new Queue(cluster, router, { journal: db, firmware });
  async function handle(req, res) {
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('Referrer-Policy', 'no-referrer');
    res.setHeader('Content-Security-Policy',
      "default-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'");
    if (!local(req, req.method !== 'GET')) throw new Problem(403, 'ORIGIN', '只接受本机同源请求');
    const path = new URL(req.url, 'http://localhost').pathname;
    const file = routes.get(path);
    if (req.method === 'GET' && file) {
      const buffer = await readFile(new URL(`../webui/${file}`, import.meta.url));
      res.writeHead(200, { 'Content-Type': types[file.split('.').at(-1)] + '; charset=utf-8' });
      return res.end(buffer);
    }
    const target = /^\/api\/v1\/targets\/([\w-]+)$/.exec(path);
    const job = /^\/api\/v1\/jobs\/([\w-]+)(?:\/(cancel|retry|review))?$/.exec(path);
    if (req.method === 'GET') {
      if (path === '/api/v1/simulation' || path.startsWith('/api/v1/simulation/')) {
        if (req.url !== path) throw new Problem(400, 'NO_PARAMETERS', '仿真结果不接受查询参数');
        if (path === '/api/v1/simulation') return json(res, reports.index);
        const run = /^\/api\/v1\/simulation\/runs\/([a-z0-9-]{1,48})$/.exec(path);
        if (run && reports.runs.has(run[1])) return json(res, reports.runs.get(run[1]));
        const key = path.slice('/api/v1/simulation/'.length);
        if (reports.extras.has(key)) return json(res, reports.extras.get(key));
        throw new Problem(404, 'NO_RUN', '没有此项离线报告');
      }
      if (path === '/api/v1/snapshot') return json(res, cluster.snapshot());
      if (path === '/api/v1/routers') return json(res, cluster.routers);
      if (path === '/api/v1/routers/mock-01/audit' && req.url === path) return json(res, router.audit());
      if (path === '/api/v1/artifacts') return json(res, queue.catalog());
      if (job && !job[2]) return json(res, queue.get(job[1]));
      if (target) return json(res, cluster.get(target[1]));
    }
    const refresh = /^\/api\/v1\/targets\/([\w-]+)\/refresh$/.exec(path);
    const session = /^\/api\/v1\/sessions\/([\w-]+)(?:\/(messages|renew))?$/.exec(path);
    const preview = path === '/api/v1/deployments/preview';
    const deploy = path === '/api/v1/deployments';
    const ioc = path === '/api/v1/firmware/import-ioc';
    const project = path === '/api/v1/firmware/preview-project';
    const configuration = ioc || project || path === '/api/v1/firmware/preview';
    const recover = path === '/api/v1/routers/mock-01/recover';
    if ((req.method === 'POST' && (configuration || recover || refresh || session || preview || deploy || job?.[2] || path === '/api/v1/sessions')) ||
        (req.method === 'DELETE' && session && !session[2])) {
      const data = await body(req, ioc ? 256 * 1024 : 8192);
      if (data.mode !== 'mock' || data.inventory_revision !== cluster.revision) {
        throw new Problem(409, 'REVISION', '模拟模式或清单版本不符，请更新快照');
      }
      if (recover) {
        const allowed = ['mode', 'inventory_revision', 'service_id', 'revision', 'generation', 'target_id', 'confirmed'];
        if (req.url !== path || Object.keys(data).some(key => !allowed.includes(key))) {
          throw new Problem(400, 'UNKNOWN_FIELD', '模拟通路复核仅接受当前隔离记录');
        }
        return json(res, queue.recoverRouter(data));
      }
      if (configuration) {
        const allowed = ['mode', 'inventory_revision', ...(ioc ? ['sample', 'ioc'] :
          project ? ['settings', 'input_sha256'] : ['settings'])];
        if (req.url !== path || Object.keys(data).some(key => !allowed.includes(key))) {
          throw new Problem(400, 'UNKNOWN_FIELD', '预览仅允许登记样例的配置字段');
        }
        if (ioc) return json(res, await previews.importIoc(data));
        if (project) {
          const zip = await previews.project(data.settings, data.input_sha256);
          res.writeHead(200, {
            'Content-Type': 'application/zip', 'Content-Length': zip.length,
            'Content-Disposition': `attachment; filename="h723-lab-${data.input_sha256.slice(0, 12)}.zip"`,
          });
          return res.end(zip);
        }
        return json(res, await previews.preview(data.settings));
      }
      if (preview || deploy || job) {
        const allowed = new Set(['mode', 'inventory_revision', ...(preview
          ? ['profile', 'target_ids', 'board_ids', 'scenario', 'retry_of']
          : job?.[2] === 'cancel' ? [] : job?.[2] === 'review' ? ['plan_digest', 'confirmed']
          : ['preview_id', 'plan_digest', 'idempotency_key'])]);
        if (Object.keys(data).some(key => !allowed.has(key))) {
          throw new Problem(400, 'UNKNOWN_FIELD', '未知的任务参数');
        }
        if (preview) return json(res, queue.preview(data));
        if (job?.[2] === 'cancel') return json(res, queue.cancel(job[1]));
        if (job?.[2] === 'review') return json(res, queue.review(job[1], data));
        return json(res, queue.submit(data, job?.[1] ?? null), 202);
      }
      if (refresh) return json(res, router.refresh(refresh[1]));
      if (!session) {
        if (data.queue !== false) throw new Problem(400, 'NO_QUEUE', '交互终端仅支持立即申请');
        return json(res, router.acquire(data.target_id, data.role), 201);
      }
      if (data.session_id !== session[1]) {
        throw new Problem(409, 'STALE_SESSION', '请求路径与会话不一致');
      }
      const binding = { session_id: session[1], generation: data.generation, target_id: data.target_id };
      const token = /^Bearer ([\w-]+)$/.exec(req.headers.authorization)?.[1];
      if (session[2] === 'messages') return json(res, router.exchange(binding, token, data));
      if (session[2] === 'renew') return json(res, router.renew(binding, token));
      if (req.method === 'DELETE') return json(res, router.release(binding, token));
    }
    throw new Problem(404, 'NOT_FOUND', '此接口不可用');
  }

  const server = createServer((req, res) => handle(req, res).catch(error => {
    if (error instanceof Problem) {
      json(res, { code: error.code, message: error.message, details: error.details }, error.status);
    }
    else {
      console.error(error);
      json(res, { code: 'INTERNAL', message: '管理服务内部错误' }, 500);
    }
  }));
  const connections = new Set();
  server.on('connection', socket => {
    connections.add(socket);
    socket.on('close', () => connections.delete(socket));
  });
  const sockets = new WebSocketServer({ noServer: true, maxPayload: 2048 });
  server.on('upgrade', (req, socket, head) => {
    let url;
    try { url = new URL(req.url, 'http://localhost'); } catch { return socket.destroy(); }
    if (!local(req, true) || url.pathname !== '/api/v1/events') return socket.destroy();
    sockets.handleUpgrade(req, socket, head, ws => {
      ws.on('error', () => ws.terminate());
      const search = url.searchParams;
      const events = cluster.replay(search.get('service_id'), search.get('cursor'));
      if (!events) {
        ws.send(JSON.stringify({ event_type: 'gap', service_id: cluster.serviceId }));
        return ws.close(1000);
      }
      for (const event of events) ws.send(JSON.stringify(event));
      ws.send(JSON.stringify({ event_type: 'ready', service_id: cluster.serviceId,
        cursor: String(cluster.cursor), server_time_ms: cluster.clock() }));
      ws.on('message', (bytes, binary) => {
        if (binary) return ws.close(1008);
        try {
          const input = JSON.parse(bytes.toString());
          if (input.action !== 'subscribe') return ws.close(1008);
          const response = router.subscribe(input, input.token, input.after);
          ws.binding = { session_id: input.session_id, generation: input.generation, target_id: input.target_id };
          ws.send(JSON.stringify(response));
        } catch {
          ws.binding = null;
          ws.send(JSON.stringify({ event_type: 'terminal.denied' }));
        }
      });
    });
  });
  const broadcast = event => {
    const data = JSON.stringify(event);
    for (const ws of sockets.clients) {
      if (ws.bufferedAmount > 256 * 1024) ws.close(1013, 'slow consumer');
      else if (ws.readyState === ws.OPEN) ws.send(data);
    }
  };
  cluster.on('event', broadcast);
  router.on('frame', frame => {
    for (const ws of sockets.clients) {
      const binding = ws.binding;
      if (!binding || frame.session_id !== binding.session_id ||
          frame.generation !== binding.generation || frame.target_id !== binding.target_id) continue;
      if (ws.bufferedAmount > 256 * 1024) ws.close(1013, 'slow consumer');
      else if (ws.readyState === ws.OPEN) ws.send(JSON.stringify(frame));
    }
  });

  let timer, poll, stages;
  return {
    server, cluster, router, queue,
    async start(port = 8787) {
      await new Promise((resolve, reject) => {
        server.once('error', reject);
        server.listen(port, '127.0.0.1', resolve);
      });
      if (tickMs) {
        timer = setInterval(() => cluster.hostTick(), tickMs);
        stages = setInterval(() => queue.tick(), stageMs);
        poll = setInterval(() => {
          try { router.tick(); }
          catch (error) { console.error('MockRouter', error.message); }
        }, 250);
      }
      return `http://127.0.0.1:${server.address().port}`;
    },
    async stop() {
      clearInterval(timer);
      clearInterval(poll);
      clearInterval(stages);
      previews.close();
      router.close();
      queue.db.close();
      cluster.off('event', broadcast);
      for (const socket of sockets.clients) socket.terminate();
      sockets.close();
      const closing = new Promise(resolve => server.close(resolve));
      // A browser can preconnect a TCP socket before sending an HTTP request.
      for (const socket of connections) socket.destroy();
      return closing;
    },
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { values } = parseArgs({ options: {
    port: { type: 'string', default: '8787' }, simulation: { type: 'string' },
  } });
  if (!/^\d{1,5}$/.test(values.port) || Number(values.port) > 65535) {
    throw new Error('端口范围为 0–65535，0 表示自动选择');
  }
  const manager = createManager({ journal: defaultJournal(), simulation: values.simulation });
  console.log('SiANT 模拟管理服务', await manager.start(Number(values.port)));
  for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, () => manager.stop());
}
