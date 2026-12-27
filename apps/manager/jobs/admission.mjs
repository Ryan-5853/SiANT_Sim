import { isDeepStrictEqual } from 'node:util';
import { Problem } from '../cluster.mjs';
import { digest, validateArtifact, validateFlash } from './firmware.mjs';

// The FW3 witness is ephemeral authority for one Host handoff. Its historical
// audit remains inspectable when the service, route or credentials change.
const validityMs = 60000;
const phases = ['identity','writing','verify','reset','startup','self_test'];
const commands = ['NOP','HALT','RESET','REPORT','COPY','FILL'];

function requireProof(value) {
  if (!value) throw new Problem(409, 'COMMAND_EVIDENCE', '模拟目标、制品或诊断证据不一致，禁止继续');
}

// Gate each transition, then recheck the same facts at the Host boundary.
// An OK flag alone must never authorize writing, resetting or rejoining.
export function checkStage(item, phase, e) {
  const artifact = item.artifact;
  if (phase === 'identity' || phase === 'writing') validateFlash(artifact);
  requireProof(e?.phase === phase && e.ok === true && e.code === 'OK' && e.simulated === true &&
    e.hardware_verified === false && e.target_id === item.target_id && e.node_id === item.node_id &&
    Number.isSafeInteger(e.generation) && (phase === 'preflight' ? e.generation === 0 :
      e.generation > 0 && String(e.generation) === item.generation) &&
    e.build_id === artifact.build_id && e.image_sha256 === artifact.image_sha256);
  if (phase === 'preflight') requireProof(e.identity_pending === true &&
    isDeepStrictEqual(e.affected_sectors, artifact.affected_sectors));
  // The probe observes device capacity, even when only part of it is an application partition.
  if (phase === 'identity') requireProof(e.actual_uid === item.expected_uid && e.expected_uid === item.expected_uid &&
    item.actual_uid === item.expected_uid && e.part === item.part && e.board_revision === item.board_revision &&
    e.probe === 'DEMO-PROBE' && e.matches === 1 && e.boost === false && e.partition === '00' &&
    Number.isSafeInteger(e.flash_bytes) && e.flash_bytes === artifact.flash.device_bytes);
  if (phase === 'writing') requireProof(e.write_started === true && e.write_completed === true &&
    e.bytes_written === artifact.image_bytes && isDeepStrictEqual(e.affected_sectors, artifact.affected_sectors));
  if (phase === 'verify') requireProof(e.content_verified === true && e.readback_sha256 === artifact.image_sha256);
  if (phase === 'reset') requireProof(e.reset_completed === true);
  if (phase === 'startup') requireProof(e.startup_observed === true && e.running_build === artifact.build_id);
  if (phase === 'self_test') requireProof(e.command_passed === true && e.profile === 'command' &&
    e.fill_copy_ok === true && e.bad_crc_dropped === true && e.next_frame_accepted === true &&
    e.report?.node_id === item.node_id && e.report.state === 'IDLE' &&
    e.report.axi_bytes === 262144 && e.report.dtcm_bytes === 98304);
}

export function checkResult(item, phase, result) {
  requireProof(result.ok === true && result.code === 'OK' && isDeepStrictEqual(result.artifact, item.artifact));
  checkStage(item, phase, result.evidence);
}

function preflightProof(item) {
  checkStage(item, 'preflight', item.preflight);
  if (item.steps) {
    const first = item.steps[0];
    requireProof(Array.isArray(item.steps) && first?.phase === 'preflight' && first.code === 'OK' &&
      !item.steps.some((s, i) => !s || (i > 0 && s.phase === 'preflight')) &&
      isDeepStrictEqual(first.evidence, item.preflight));
  }
}

export function checkPreflight(item, catalog) {
  validateArtifact(item, item.artifact, catalog);
  preflightProof(item);
}

function receipts(item) {
  preflightProof(item);
  requireProof(item.writes === 1 && !item.write_unknown && item.actual_uid === item.expected_uid &&
    Array.isArray(item.steps));
  const records = item.steps.filter(step => phases.includes(step.phase));
  requireProof(isDeepStrictEqual(records.map(step => step.phase), phases));
  for (const { phase, evidence, generation, code } of records) {
    requireProof(code === 'OK' && generation === item.generation);
    checkStage(item, phase, evidence);
  }
  return records;
}

export function checkCommand(job, item, catalog) {
  const { artifact } = item;
  const cap = catalog.capabilities;
  validateArtifact(item, artifact, catalog);
  requireProof(job.firmware_revision === catalog.firmware_revision && item.profile === 'command' &&
    cap.profile === 'command' && cap.isa === '0.1' && cap.max_batch === 16 &&
    cap.synthetic === true && cap.deployable === false && cap.hardware_verified === false &&
    cap.data_port === false && isDeepStrictEqual(cap.ops, commands) &&
    cap.pools?.axi?.bytes === 262144 && cap.pools?.dtcm?.bytes === 98304);
  return digest({ records: receipts(item), artifact, capabilities: cap, plan_digest: job.plan_digest });
}

// Replay historical observations without running firmware tools, issuing
// commands or renewing any authority held by the previous service.
export function checkHistory(job, item) {
  const { artifact, diagnostics, admission } = item;
  validateFlash(artifact);
  receipts(item);
  requireProof(artifact.target_id === item.target_id && artifact.node_id === item.node_id &&
    artifact.part === item.part && artifact.board_revision === item.board_revision &&
    artifact.profile === 'command' && artifact.simulated === true && artifact.deployable === false &&
    admission?.job_id === job.job_id && admission.target_id === item.target_id &&
    admission.route_generation === item.generation && admission.image_sha256 === artifact.image_sha256 &&
    admission.input_sha256 === artifact.input_sha256 && admission.accepted === (item.phase === 'passed') &&
    admission.accepted === ['OK','UNMANAGED'].includes(admission.code) &&
    diagnostics?.last_written?.value === artifact.build_id && diagnostics.running_build?.value === artifact.build_id &&
    diagnostics.running_image_sha256?.value === artifact.image_sha256 &&
    diagnostics.running_input_sha256?.value === artifact.input_sha256 &&
    diagnostics.self_check?.value === '模拟命令自检通过');
}

export function pendingProof(cluster, job, item, evidence_sha256) {
  const observed_at_ms = item.steps.at(-1).at_ms;
  return {
    service_id: cluster.serviceId, inventory_revision: cluster.revision,
    target_id: item.target_id, job_id: job.job_id, route_generation: item.generation,
    host_generation: cluster.host.inspect(item.target_id).generation,
    image_sha256: item.artifact.image_sha256, input_sha256: item.artifact.input_sha256,
    evidence_sha256, observed_at_ms, expires_ms: observed_at_ms + validityMs,
  };
}

export function checkHandoff(cluster, job, item, evidence) {
  const { admission: a, artifact } = item;
  const now = cluster.clock();
  if (a.service_id !== cluster.serviceId || a.inventory_revision !== cluster.revision ||
      a.job_id !== job.job_id || a.target_id !== item.target_id || a.route_generation !== item.generation ||
      a.evidence_sha256 !== evidence || a.image_sha256 !== artifact.image_sha256 ||
      a.input_sha256 !== artifact.input_sha256 || a.host_generation !== cluster.host.inspect(item.target_id).generation ||
      !Number.isSafeInteger(a.observed_at_ms) || a.expires_ms !== a.observed_at_ms + validityMs ||
      now < a.observed_at_ms || now >= a.expires_ms) {
    throw new Problem(409, 'ADMISSION_EXPIRED', '接纳依据已失效，需要新诊断，保持模拟维护');
  }
  const target = cluster.get(item.target_id);
  requireProof(target.maintenance === true);
  for (const [name, expected] of Object.entries({ running_build: artifact.build_id,
    running_image_sha256: artifact.image_sha256, running_input_sha256: artifact.input_sha256,
    self_check: '模拟命令自检通过' })) {
    const field = target.fields[name];
    requireProof(field?.source === 'diagnostic' && field.value === expected &&
      field.received_at_ms === item.diagnostics?.[name]?.at_ms &&
      now >= field.received_at_ms && now - field.received_at_ms < field.ttl_ms);
  }
  return cluster.host.admission(item.target_id);
}
