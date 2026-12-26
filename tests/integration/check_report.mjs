// Drive a host test endpoint, then parse the actual responses in the WebUI manager.
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { crc32 } from 'node:zlib'
import { decodeReport, reportProbe } from '../../apps/manager/isa.mjs'

function control(op, epoch = 0, seq = 0) {
  const frame = Buffer.alloc(52)
  frame.set([0x53, 0x41, 0, 1, 1, 0, 1, 0])
  frame.writeUInt32LE(epoch, 8)
  frame.writeUInt32LE(seq, 12)
  frame[16] = op
  frame.writeUInt32LE(crc32(frame.subarray(0, 48)), 48)
  return frame.toString('hex')
}

const probe = reportProbe(0).toString('hex')
assert.equal(probe, control(3))
const requests = [probe, control(2, 7), probe, control(3, 7, 1), control(1, 7, 2), probe]
const drivers = process.argv.slice(2)
assert.ok(drivers.length, 'supply a simulator or host-compiled firmware test driver')
for (const driver of drivers) {
  const result = spawnSync(driver, [], {
    input: requests.join('\n') + '\n', encoding: 'utf8', timeout: 15_000,
  })
  assert.equal(result.status, 0, result.error?.message ?? result.stderr)
  const replies = result.stdout.trim().split(/\r?\n/).map(hex => Buffer.from(hex, 'hex'))
  assert.equal(replies.length, requests.length)
  for (const [pos, state, current, next, epoch, seq] of [
    [0, 'IDLE', 0, 0, 0, 0], [2, 'READY', 7, 1, 0, 0],
    [3, 'READY', 7, 2, 7, 1], [5, 'HALTED', 7, 3, 0, 0],
  ]) {
    const report = decodeReport(replies[pos], 0)
    const expected = {
      source: 'report', endpoint: 0, state, current_epoch: current, next_seq: next,
      epoch, seq, axi_bytes: 262144, dtcm_bytes: 98304,
    }
    for (const [key, value] of Object.entries(expected)) {
      assert.equal(report[key], value, `${driver}: response ${pos}, field ${key}`)
    }
  }
  const corrupt = Buffer.from(replies[2])
  corrupt[40] ^= 1
  assert.throws(() => decodeReport(corrupt, 0), 'bad REPORT CRC')
  assert.throws(() => decodeReport(replies[2], 1), 'REPORT from a different target')
  assert.throws(() => decodeReport(replies[2].subarray(0, 51), 0), 'short REPORT')
  assert.throws(() => decodeReport(replies[1], 0), 'ordinary RESET ACK is not a REPORT')
  console.log(`${driver}: WebUI decoded IDLE → READY → HALTED, rejected bad observations`)
}
