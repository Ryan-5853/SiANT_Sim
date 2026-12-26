import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { Problem } from './cluster.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const numeric = ['rx_stream', 'tx_stream', 'baud', 'timeout_ms'];
const textual = ['rx_pin', 'tx_pin', 'uart_source'];

// Only these seven values cross the JSON boundary. The firmware CLI owns all
// physical constraints and choices. Never turn a setting into a process flag.
export function previewConfiguration(settings) {
  if (!settings || typeof settings !== 'object' || Array.isArray(settings) ||
      !Object.entries(settings).every(([key, value]) =>
        numeric.includes(key) ? Number.isSafeInteger(value) :
          textual.includes(key) && typeof value === 'string' && /^[A-Z0-9_]{1,16}$/.test(value))) {
    throw new Problem(400, 'INVALID_SETTINGS', '只接受登记样例的串口、引脚和 DMA 参数');
  }
  const child = spawnSync('python3', ['-B', 'tools/firmware/siant-fw', 'preview'], {
    cwd: root, encoding: 'utf8', timeout: 3000, maxBuffer: 256 * 1024,
    input: JSON.stringify({ schema_version: 1, sample: 'h723-lab', settings }),
  });
  let result;
  try { result = JSON.parse(child.status === 0 ? child.stdout : child.stderr); }
  catch { /* Do not expose process errors or local paths to a browser. */ }
  if (child.status === 2 && result?.error && result.ok === false) {
    const { code, message, field, owners, candidates } = result.error;
    const error = new Problem(422, code, message);
    error.details = { field, owners, candidates };
    throw error;
  }
  if (child.status !== 0 || result?.ok !== true || result.schema_version !== 1 ||
      result.sample !== 'h723-lab' || result.hardware_verified !== false || result.deployable !== false ||
      result.capabilities?.synthetic !== true || result.capabilities?.status !== 'planned' ||
      result.capabilities?.target_id !== 'node0' || !/^[0-9a-f]{64}$/.test(result.input_sha256)) {
    throw new Problem(503, 'PREVIEW_UNAVAILABLE', '原生预览工具不可用或样例不匹配');
  }
  return result;
}
