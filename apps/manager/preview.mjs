import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { Problem } from './cluster.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const numeric = ['rx_stream', 'tx_stream', 'baud', 'timeout_ms'];
const textual = ['rx_pin', 'tx_pin', 'uart_source'];
const sample = 'h723-lab';
const firmware = 'tools/firmware/siant-fw';
const unavailable = () => new Problem(503, 'PREVIEW_UNAVAILABLE', '离线配置工具不可用或结果不匹配');
const changed = () => new Problem(409, 'PREVIEW_CHANGED', '配置或工程来源发生变化，请重新检查配置');

function settingsOnly(settings, complete = false) {
  if (!settings || typeof settings !== 'object' || Array.isArray(settings) ||
      (complete && Object.keys(settings).length !== numeric.length + textual.length) ||
      !Object.entries(settings).every(([key, value]) =>
        numeric.includes(key) ? Number.isSafeInteger(value) :
          textual.includes(key) && typeof value === 'string' && /^[A-Z0-9_]{1,16}$/.test(value))) {
    throw new Problem(400, 'INVALID_SETTINGS', '只接受登记样例的串口、引脚和 DMA 参数');
  }
}

function decode(bytes) {
  try { return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)); }
  catch { throw unavailable(); }
}

function readReport(bytes) {
  const result = decode(bytes);
  if (result?.ok !== true || result.schema_version !== 1 ||
      result.sample !== sample || result.hardware_verified !== false || result.deployable !== false ||
      result.capabilities?.synthetic !== true || result.capabilities?.status !== 'planned' ||
      result.capabilities?.target_id !== 'node0' || !/^[0-9a-f]{64}$/.test(result.input_sha256)) {
    throw unavailable();
  }
  return result;
}

// Only fixed Linux programs and fixed argument lists. The file contents and
// seven whitelisted settings travel on stdin and are never command arguments.
export class PreviewService {
  #pending = 0;
  #stop = new AbortController();

  close() { this.#stop.abort(); }

  async #run(args, input, maxBuffer) {
    if (this.#pending >= 3) throw new Problem(429, 'PREVIEW_BUSY', '已有配置检查正在运行，请稍后重试');
    this.#pending++;
    try {
      const result = await new Promise(resolve => {
        const child = execFile('python3', ['-B', ...args], {
          cwd: root, encoding: 'buffer', timeout: 4000, maxBuffer, signal: this.#stop.signal,
        }, (error, stdout, stderr) => resolve({ error, stdout, stderr }));
        child.stdin.on('error', () => { /* exit status is handled below */ });
        child.stdin.end(input);
      });
      if (!result.error) return result.stdout;
      if (result.error.code === 2 && args[0] === firmware) {
        const reply = decode(result.stderr);
        if (reply?.ok === false && reply.error) {
          const { code, message, field, owners, candidates } = reply.error;
          if (code === 'STALE_PREVIEW' || code === 'SOURCE_CHANGED') throw changed();
          const problem = new Problem(422, code, message);
          problem.details = { field, owners, candidates };
          throw problem;
        }
      }
      throw unavailable();
    } finally { this.#pending--; }
  }

  async preview(settings) {
    settingsOnly(settings);
    const input = JSON.stringify({ schema_version: 1, sample, settings });
    return readReport(await this.#run([firmware, 'preview'], input, 256 * 1024));
  }

  async importIoc(data) {
    const fromSample = data.sample === sample && !Object.hasOwn(data, 'ioc');
    if (!fromSample && (Object.hasOwn(data, 'sample') || typeof data.ioc !== 'string' ||
        !data.ioc.isWellFormed())) {
      throw new Problem(400, 'INVALID_IOC', '请提供 .ioc 文本或选择登记样例');
    }
    let text = data.ioc;
    if (fromSample) {
      try { text = await readFile(new URL('../../configs/boards/h723-lab.ioc', import.meta.url), 'utf8'); }
      catch { throw unavailable(); }
    }
    const bytes = Buffer.byteLength(text);
    if (bytes > 128 * 1024) throw new Problem(413, 'TOO_LARGE', '.ioc 文件不能超过 128 KiB');
    const input = JSON.stringify({ schema_version: 1, sample, ioc: text });
    const report = readReport(await this.#run([firmware, 'import-ioc'], input, 2 * 1024 * 1024));
    const ioc = report.ioc;
    if (ioc?.bytes !== bytes || ioc.sha256 !== createHash('sha256').update(text).digest('hex') ||
        ioc.generator_verified !== false || ![ioc.mapped, ioc.unmapped, ioc.assumed].every(Array.isArray)) {
      throw unavailable();
    }
    return report;
  }

  async project(settings, digest) {
    settingsOnly(settings, true);
    if (typeof digest !== 'string' || !/^[a-f0-9]{64}$/.test(digest)) throw changed();
    const input = JSON.stringify({ schema_version: 1, sample, settings, expected_input_sha256: digest });
    const zip = await this.#run([firmware, 'preview-project'], input, 4 * 1024 * 1024);
    const receipt = decode(await this.#run(['-I', 'apps/manager/verify_project.py'], zip, 8192));
    if (receipt.build_id !== digest) throw changed();
    return zip;
  }
}
