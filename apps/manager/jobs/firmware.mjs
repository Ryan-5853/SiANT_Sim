import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { Problem } from '../cluster.mjs';

const root = fileURLToPath(new URL('../../../', import.meta.url));
const options = { cwd: root, encoding: 'utf8', timeout: 3000, maxBuffer: 256 * 1024 };
export const digest = data => createHash('sha256').update(JSON.stringify(data)).digest('hex');

function unavailable() {
  return new Problem(503, 'MOCK_UNAVAILABLE', '离线执行器不可用或报告不匹配，禁止继续');
}

// Fixed commands only. No browser value can become an executable, an argument,
// a file reference or a driver flag. The synthetic artifact is never an ELF.
export class Firmware {
  catalog() {
    try {
      const report = JSON.parse(execFileSync('python3',
        ['-B', 'tools/firmware/siant-fw', 'check', '--target', 'configs/targets/node0.json'], options));
      const { capabilities: cap, resources, resolved } = report;
      if (report.ok !== true || report.schema_version !== 1 || cap.status !== 'planned' ||
          cap.hardware_verified !== false || cap.synthetic !== true || cap.deployable !== false ||
          cap.profile !== 'command' || cap.node_id !== 0 || cap.target_id !== 'node0') throw unavailable();
      return {
        mode: 'mock', source: 'FW1 check', firmware_revision: digest(report), build_id: 'cmd.043',
        capabilities: cap, part: resolved.board.device.part, resources,
      };
    } catch { throw unavailable(); }
  }

  stage(phase, item, previous, fault = null) {
    const { target_id, node_id, part, board_revision, expected_uid } = item;
    const target = {
      target_id, node_id, part, board_revision, expected_uid,
      actual_uid: item.actual_uid ?? null, generation: Number(item.generation ?? 0),
    };
    if (!Number.isSafeInteger(target.generation)) throw unavailable();
    const request = {
      schema_version: 1, simulated: true, phase, target,
      artifact: item.artifact ?? null, previous, fault,
    };
    try {
      const result = JSON.parse(execFileSync('python3', ['-B', 'tools/firmware/siant-fw', 'mock-stage'],
        { ...options, input: JSON.stringify(request) }));
      if (result.schema_version !== 1 || result.phase !== phase || result.simulated !== true ||
          result.hardware_verified !== false || typeof result.ok !== 'boolean' || !result.evidence ||
          typeof result.code !== 'string') throw unavailable();
      const evidence = result.evidence;
      if (evidence.phase !== phase || evidence.target_id !== target.target_id ||
          evidence.node_id !== target.node_id || evidence.generation !== target.generation ||
          evidence.hardware_verified !== false || evidence.simulated !== true ||
          evidence.code !== result.code || evidence.ok !== result.ok ||
          evidence.image_sha256 !== result.artifact?.image_sha256) throw unavailable();
      if (item.artifact && digest(item.artifact) !== digest(result.artifact)) throw unavailable();
      return result;
    } catch { throw unavailable(); }
  }
}

function incompatible() {
  return new Problem(409, 'INCOMPATIBLE', '模拟制品与板型、节点、应用分区或保留扇区不兼容');
}

// The H723 mock fixture is one contiguous load at the application origin.
// Match h723.layout and verify.affected_sectors, including the last erased
// sector. Multi-load ELF layouts cannot use this text-fixture contract.
export function validateFlash(artifact) {
  const flash = artifact?.flash;
  if (artifact?.format !== 'siant-mock-text-v1' || !flash || flash.origin !== 0x08000000 ||
      flash.sector_bytes !== 131072 || flash.device_bytes !== 524288 ||
      !Number.isSafeInteger(flash.bytes) || flash.bytes <= 0 || flash.bytes > flash.device_bytes ||
      flash.bytes % flash.sector_bytes !== 0 || !Array.isArray(flash.reserved_sectors) ||
      !Number.isSafeInteger(artifact.image_bytes) || artifact.image_bytes <= 0 ||
      artifact.image_bytes > flash.bytes) throw incompatible();
  const app = flash.bytes / flash.sector_bytes, total = flash.device_bytes / flash.sector_bytes;
  const reserved = flash.reserved_sectors;
  if (reserved.length > total - app || new Set(reserved).size !== reserved.length ||
      reserved.some(n => !Number.isInteger(n) || n < app || n >= total)) throw incompatible();
  const count = Math.ceil(artifact.image_bytes / flash.sector_bytes);
  const sectors = Array.from({ length: count }, (_, n) => n);
  if (!isDeepStrictEqual(artifact.affected_sectors, sectors)) throw incompatible();
}

export function validateArtifact(item, artifact, catalog) {
  validateFlash(artifact);
  if (artifact.target_id !== item.target_id || artifact.node_id !== item.node_id ||
      artifact.part !== item.part || artifact.part !== catalog.part ||
      artifact.board_revision !== item.board_revision || artifact.board_revision !== catalog.capabilities.revision ||
      artifact.board_id !== catalog.capabilities.board_id || artifact.profile !== 'command' ||
      artifact.build_id !== catalog.build_id || artifact.simulated !== true || artifact.deployable !== false ||
      typeof artifact.image_sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(artifact.image_sha256) ||
      typeof artifact.input_sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(artifact.input_sha256) ||
      !isDeepStrictEqual(artifact.flash, catalog.resources.flash)) throw incompatible();
}
