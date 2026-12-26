import { randomUUID } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { Problem } from './cluster.mjs';
import { eligibleBaseline, linuxRunner } from './cubemx-runner.mjs';

const invalid = () => new Problem(400, 'BAD_REBUILD', '仅允许确认后的 RX0 或 RX2 固定离线重建请求');
const busy = () => new Problem(409, 'CUBE_BUSY', '已有生成或核对任务，请稍后查看');
const outdated = () => new Problem(409, 'STALE_REBUILD', '服务、预览或确认记录已更新，请重新检查配置');
const failCodes = ['STOPPED', 'LOW_SPACE', 'BUSY', 'TIMEOUT', 'TOOL_FAILED', 'UNBOUND_ARTIFACT'];

// Each confirmation ticket can start one job. Retrying the current request
// returns the existing job. The worker outlives a browser tab but is stopped
// and reaped before server shutdown finishes.
export class CubeBuilds {
  #ticket = randomUUID();
  #controller = new AbortController();
  #job = null;
  #previous = null;
  #checking = false;
  #active = null;

  constructor(archive, previews, serviceId, root, run) {
    this.serviceId = serviceId;
    this.preview = previews;
    this.run = run ?? (root === undefined ? null : linuxRunner(root));
    this.baselines = (archive.groups?.commands ?? archive.reports ?? [archive]).filter(eligibleBaseline);
    if (this.run && !this.baselines.length) {
      throw new Error('离线重建需要与登记样例匹配且包含完整链接摘要的 Linux CubeMX 归档');
    }
  }

  status() {
    if (!this.run) return { enabled: false };
    const busy = this.#checking || !!this.#active;
    return {
      enabled: true, mode: 'mock', service_id: this.serviceId, busy,
      ticket: busy ? null : this.#ticket,
      rx_streams: this.baselines.map(item => item.settings.rx_stream),
      job: structuredClone(this.#job),
    };
  }

  async start(request) {
    if (!this.run) throw new Problem(403, 'CUBE_DISABLED', '本机管理服务未启用 Linux 离线重建');
    const keys = ['service_id', 'mode', 'inventory_revision', 'rx_stream', 'expected_input_sha256', 'confirmed', 'ticket'];
    if (Object.keys(request).length !== keys.length || !keys.every(k => Object.hasOwn(request, k)) ||
        request.confirmed !== true || request.mode !== 'mock' || ![0,2].includes(request.rx_stream) ||
        typeof request.expected_input_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(request.expected_input_sha256)) {
      throw invalid();
    }
    if (this.#controller.signal.aborted || request.service_id !== this.serviceId) throw outdated();
    if (this.#previous && isDeepStrictEqual(request, this.#previous)) return this.status();
    if (this.#checking || this.#active) throw busy();
    if (request.ticket !== this.#ticket) throw outdated();
    const baseline = this.baselines.find(row => row.settings.rx_stream === request.rx_stream);
    if (!baseline) throw invalid();
    this.#checking = true;
    try {
      // Recompute the FW4 native preview on the server. Never pass settings,
      // uploaded files or path fragments from an HTTP client to CubeMX.
      const current = await this.preview.preview(baseline.settings);
      if (this.#controller.signal.aborted || !isDeepStrictEqual(current.settings, baseline.settings) ||
          current.input_sha256 !== request.expected_input_sha256) throw outdated();
      this.#previous = structuredClone(request);
      this.#ticket = randomUUID();
      const started = Date.now();
      this.#job = {
        job_id: randomUUID(), rx_stream: request.rx_stream, preview_sha256: current.input_sha256,
        baseline_sha256: baseline.command_sha256, started_ms: started, updated_ms: started,
        phase: 'starting', status: 'running', error: null, result: null,
      };
      this.#active = this.#execute(baseline).finally(() => { this.#active = null; });
    } finally {
      this.#checking = false;
    }
    return this.status();
  }

  async #execute(baseline) {
    const job = this.#job;
    const setPhase = value => {
      if (['generating','linking','checking'].includes(value)) {
        job.phase = value;
        job.updated_ms = Date.now();
      }
    };
    try {
      job.result = await this.run(job.job_id, baseline, setPhase, this.#controller.signal);
      job.phase = 'done';
      job.status = job.result.matches ? 'matched' : 'different';
    } catch (error) {
      job.status = 'failed';
      job.error = failCodes.includes(error?.code) ? error.code :
        job.phase === 'checking' ? 'UNBOUND_ARTIFACT' : 'TOOL_FAILED';
    }
    job.updated_ms = Date.now();
  }

  async close() {
    this.#controller.abort();
    await this.#active;
  }
}
