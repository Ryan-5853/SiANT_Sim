import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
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

export function validateArtifact(item, artifact, catalog) {
  const flash = catalog.resources.flash;
  const sectorCount = flash.bytes / flash.sector_bytes;
  if (!artifact || artifact.target_id !== item.target_id || artifact.node_id !== item.node_id ||
      artifact.part !== item.part || artifact.part !== catalog.part ||
      artifact.board_revision !== item.board_revision || artifact.board_revision !== catalog.capabilities.revision ||
      artifact.board_id !== catalog.capabilities.board_id || artifact.profile !== 'command' ||
      artifact.build_id !== catalog.build_id || artifact.simulated !== true || artifact.deployable !== false ||
      !/^[0-9a-f]{64}$/.test(artifact.image_sha256) || !/^[0-9a-f]{64}$/.test(artifact.input_sha256) ||
      !Number.isSafeInteger(artifact.image_bytes) || artifact.image_bytes <= 0 ||
      !Number.isSafeInteger(flash.bytes) || !Number.isSafeInteger(flash.device_bytes) ||
      flash.bytes > flash.device_bytes || artifact.image_bytes > flash.bytes ||
      artifact.format !== 'siant-mock-text-v1' || !artifact.flash ||
      Object.keys(flash).some(key => JSON.stringify(artifact.flash[key]) !== JSON.stringify(flash[key])) ||
      !Array.isArray(artifact.affected_sectors) || !artifact.affected_sectors.length ||
      artifact.affected_sectors.some(n => !Number.isInteger(n) || n < 0 || n >= sectorCount ||
        flash.reserved_sectors.includes(n))) {
    throw new Problem(409, 'INCOMPATIBLE', '模拟制品与板型、节点、应用分区或保留扇区不兼容');
  }
}
