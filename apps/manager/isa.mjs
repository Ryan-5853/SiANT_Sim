// ISA v0.1 ``2–3. Only a side-effect-free REPORT probe is exposed to the UI.
import { crc32 } from 'node:zlib';

const states = ['IDLE', 'READY', 'RUNNING', 'HALTED', 'FAULT'];

function checkEndpoint(endpoint) {
  if (!Number.isInteger(endpoint) || endpoint < 0 || endpoint > 31) {
    throw new Error('非法 MCU 端点');
  }
}

function frame(endpoint, kind) {
  checkEndpoint(endpoint);
  const data = Buffer.alloc(52);
  data.set([0x53, 0x41, 0, 1, kind, endpoint, 1, 0]);
  return data;
}

function finish(data) {
  data.writeUInt32LE(crc32(data.subarray(0, 48)), 48);
  return data;
}

export function reportProbe(endpoint) {
  const data = frame(endpoint, 1);
  data[16] = 3;
  return finish(data);
}

export function mockReport(endpoint, state, currentEpoch, nextSeq) {
  if (!states.includes(state)) throw new Error('非法模拟设备状态');
  const data = frame(endpoint, 0x81);
  data.writeUInt16LE(0xffff, 18);
  [1, 0, states.indexOf(state), currentEpoch, nextSeq, 262144, 98304]
    .forEach((value, index) => data.writeUInt32LE(value, 20 + index * 4));
  return finish(data);
}

// Keep the failure category machine-readable while preserving the decoder's
// existing errors. Never put a raw exception message on a terminal stream.
const invalidReport = (issue, message) => Object.assign(new Error(message), { report_issue: issue });

export function decodeReport(bytes, expectedEndpoint) {
  checkEndpoint(expectedEndpoint);
  if (!(bytes instanceof Uint8Array) || bytes.length !== 52) throw invalidReport('LENGTH', 'REPORT 长度错误');
  const data = Buffer.from(bytes);
  const crc = data.readUInt32LE(48);
  if (crc !== crc32(data.subarray(0, 48))) throw invalidReport('CRC', 'REPORT CRC 错误');
  if (data.readUInt32LE(0) !== 0x01004153 || data[4] !== 0x81 ||
      data[5] !== expectedEndpoint || data.readUInt16LE(6) !== 1) {
    throw invalidReport('HEADER', 'REPORT 版本、帧类型、端点或记录数不符');
  }
  const state = states[data.readUInt32LE(28)];
  const current_epoch = data.readUInt32LE(32);
  const next_seq = data.readUInt32LE(36);
  if (data.readUInt32LE(16) !== 0xffff0000 || data.readUInt32LE(20) !== 1 ||
      data.readUInt32LE(24) !== 0 || !state ||
      (state === 'IDLE' && (current_epoch !== 0 || next_seq !== 0))) {
    throw invalidReport('PAYLOAD', 'REPORT 应答内容无效');
  }
  const epoch = data.readUInt32LE(8), seq = data.readUInt32LE(12);
  const axi_bytes = data.readUInt32LE(40), dtcm_bytes = data.readUInt32LE(44);
  const probe = epoch === 0 && seq === 0;
  if (!axi_bytes || !dtcm_bytes ||
      (state !== 'IDLE' && (!current_epoch || !next_seq)) ||
      (!probe && (!epoch || !seq || epoch !== current_epoch || next_seq !== seq + 1 ||
                  !['READY', 'HALTED', 'FAULT'].includes(state)))) {
    throw invalidReport('FIELDS', 'REPORT 容量、运行代或序号不符');
  }
  return {
    source: 'report', endpoint: data[5], epoch, seq,
    state, current_epoch, next_seq, axi_bytes, dtcm_bytes,
    crc32: crc,
  };
}
