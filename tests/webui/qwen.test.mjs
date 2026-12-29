import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, copyFileSync, readFileSync, truncateSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { loadSimulation } from '../../apps/manager/simulation.mjs';
import { createManager } from '../../apps/manager/server.mjs';
import { qwenFixture, longQwen } from './qwen-fixture.mjs';

test('Qwen comparison binds only the four fixed logs and never opens weights, logits or tensor vectors', t => {
  const fixture = qwenFixture(t);
  for (const name of ['logits.bin','layer.bin','head.bin','operations.jsonl']) {
    symlinkSync('/nonexistent', fixture.selected.directory + '/' + name);
  }
  for (const directory of [fixture.directory, process.env.SIANT_WEBUI_QWEN].filter(Boolean)) {
    const report = loadSimulation(directory);
    assert.equal(report.kind, 'qwen');
    assert.equal(report.entries.length, 4);
    assert.equal(report.v01_loadable, false);
    assert.equal(report.measured_hardware, false);
    assert.equal(report.sim_time_ns, null);
    assert.equal(report.isa_version, null);
    for (const r of report.entries) {
      assert.equal(r.reference.valid, true);
      assert.equal(r.reference.elements, r.positions * 248320);
      assert.equal(r.reference.mismatches, 0);
      assert.equal(r.device.requests * 52, r.device.request_bytes);
      assert.equal(r.device.requests, r.device.replies);
      assert.equal(r.numeric_valid, null);
      assert.equal(r.external_tensor_bytes, r.ddr_read_bytes + r.ddr_write_bytes);
      const single = loadSimulation(directory + '/' + r.key + '/result.json').entries;
      assert.equal(single.length, 1);
      const { reference, ...standalone } = r;
      assert.deepEqual(single[0], standalone);
    }
    assert.equal(report.entries[0].logits_sha256, report.entries[1].logits_sha256);
    assert.ok(report.entries[0].device.requests > report.entries[1].device.requests);
    assert.doesNotMatch(JSON.stringify(report), /private|layer\.bin|logits\.bin|operations\.jsonl/);
  }
});

test('Qwen partial attempts keep the committed prefix, rollback, aggregate traffic and 25 layer identities', t => {
  const f = qwenFixture(t, true);
  for (const path of [f.directory, process.env.SIANT_WEBUI_QWEN_RETRY].filter(Boolean)) {
    const report = loadSimulation(path);
    const [r] = report.entries;
    assert.equal(r.type, 'prefix');
    assert.equal(r.aborted, 1);
    assert.equal(r.commits, r.positions);
    assert.equal(r.attempts, r.commits + 1);
    assert.ok(r.aborted_tensor_bytes > 0);
    assert.equal(r.rollback_verified, true);
    assert.equal(r.layers.length, 25);
    assert.equal(r.layers[24].type, 'lm_head');
    assert.equal(r.numeric_valid, true);
    assert.equal(r.reference, undefined);
  }
  for (const change of [
    r => r.rollback_verified = false, r => r.aborted_tensor_bytes = r.external_tensor_bytes + 1,
    r => r.layers[3].layer_type = 'linear_attention', r => r.layers[4].image_sha256 = r.layers[3].image_sha256,
    r => r.layers[24].elements++, r => r.layers[0].mismatches++,
  ]) {
    const f = qwenFixture(t, true);
    change(f.result);
    assert.throws(() => loadSimulation(f.save()), /qwen/);
  }
});

test('Qwen optional reference distinguishes missing, failed and inconsistent reports', t => {
  const f = qwenFixture(t);
  const entry = () => loadSimulation(f.directory).entries[0];
  const filename = f.selected.directory + '.ref.log';
  unlinkSync(filename);
  assert.equal(entry().reference, undefined);
  const log = f.selected.reference;
  log.status = 'MISMATCH';
  log.top1[0]++;
  f.selected.save();
  assert.equal(entry().reference.valid, false);
  assert.equal(entry().reference.top1_matches, false);
  log.status = 'OK';
  f.selected.save();
  assert.throws(entry, /qwen.reference/);
  unlinkSync(filename);
  symlinkSync(f.directory + '/w8a8-group.ref.log', filename);
  assert.throws(entry);
  assert.equal(loadSimulation(f.selected.directory).entries[0].reference, undefined);
});

test('Qwen rejects mismatched archival evidence, hidden counter changes and unsafe layout claims', t => {
  const f = qwenFixture(t);
  const snapshot = structuredClone({ result: f.selected.result, manifest: f.selected.manifest,
    reference: f.selected.reference, layout: f.selected.layout });
  for (const change of [
    r => r.sim_time_ns = 100, r => r.v01_loadable = true, r => r.numeric_valid = true,
    r => r.generated_ids[0]++, r => r.top1[1]++, r => r.device.frame_replayable = true,
    r => r.device.requests++, r => r.device.request_bytes++, r => r.aborted++,
    r => r.ddr_read_bytes++, r => r.device.extension_read_bytes++, r => r.device.dma_locks_checked++,
    r => r.device.extensions.command = 1, r => r.device.instructions[0].count++,
    r => r.device.instructions[1].op = r.device.instructions[0].op,
    r => r.device.operations_file = '../other', r => r.layout_file = '../layout.json',
    r => r.logits_file = '../logits.bin', r => r.host_logits_read_bytes++,
    (_, m) => m.images[3].file = '../layer.bin', (_,m) => m.images[0].bytes++,
    (_, m) => m.limits.ddr_bytes--, (_,m) => m.limits.context = 1,
    (_, m, log) => log.elements++, (_,m,log) => log.logits_sha256 = '2'.repeat(64),
    (_, m, log) => log.f32_inventory_sha256 = '2'.repeat(64),
    (_, m, log) => log.measured_hardware = true,
    (_, m, log, layout) => layout.ddr[0].write_bytes++,
    (_, m, log, layout) => layout.dtcm[1].address--,
    (_, m, log, layout) => layout.ddr[1].address = 0,
    (_, m, log, layout) => layout.axi[0].bytes++,
  ]) {
    const { result, manifest, layout, reference } = structuredClone(snapshot);
    const obj = f.selected;
    Object.assign(obj.result, result);
    Object.assign(obj.manifest, manifest);
    Object.assign(obj.layout, layout);
    Object.assign(obj.reference, reference);
    change(obj.result, obj.manifest, obj.reference, obj.layout);
    obj.save();
    assert.throws(() => loadSimulation(f.directory), /qwen/, String(change));
  }
  const other = qwenFixture(t);
  appendFileSync(other.selected.directory + '/layout.json', '\n');
  assert.throws(() => loadSimulation(other.directory), /qwen.layout_digest/);
});

test('Qwen loopback snapshot blocks arbitrary runs or log URLs and keeps devices isolated', async t => {
  const f = qwenFixture(t);
  const service = createManager({ simulation: f.directory, tickMs: 0 });
  const base = await service.start(0);
  t.after(() => service.stop());
  const url = base + '/api/v1/simulation';
  writeFileSync(f.selected.directory + '/result.json', '{}');
  const report = await (await fetch(url)).json();
  assert.equal(report.entries.length, 4);
  assert.equal((await fetch(url + '?dir=other')).status, 400);
  assert.equal((await fetch(url + '/w8a8-tile.ref.log')).status, 404);
  assert.equal((await fetch(url + '/runs/w8a8-tile')).status, 404);
  assert.equal(service.cluster.cursor, 0n);
  assert.equal(service.router.adapter.history.length, 0);
});

test('Qwen single greedy report never silently ignores a malformed or oversized reference.json', t => {
  const { directory } = longQwen(t);
  const file = directory + '/reference.json';
  const plain = loadSimulation(directory).entries[0];
  assert.equal(plain.greedy_reference, undefined);
  assert.equal(plain.generated_ids.length, 508);
  writeFileSync(file, '{}\n');
  assert.throws(() => loadSimulation(directory), /qwen\.trace\.run/);
  truncateSync(file, 1024 * 1024 + 1);
  assert.throws(() => loadSimulation(directory), /reference\.json/);
  unlinkSync(file);
  symlinkSync('result.json', file);
  assert.throws(() => loadSimulation(directory), /reference\.json/);
});

const archive = process.env.SIANT_WEBUI_QWEN_GREEDY;
if (archive) test('Qwen 7fe1345 compact archives match the external digests and reject mixed or changed records', t => {
  const digests = {
    w8a8: '16f8893253439b53f4e97d37ed3d57942a05faa599f59014eb3a3a4c73eba533',
    w4a8: '1023ea88216708ac60db5d5da2044ba7d4ce7c988383611d5039d0384a05f119',
  };
  for (const [precision, sha] of Object.entries(digests)) {
    const source = archive + '/' + precision;
    const { directory } = longQwen(t);
    for (const name of ['manifest.json', 'result.json', 'layout.json', 'reference.json']) {
      copyFileSync(source + '/' + name, directory + '/' + name);
    }
    const raw = readFileSync(directory + '/reference.json', 'utf8');
    const run = loadSimulation(directory + '/result.json').entries[0];
    const ref = run.greedy_reference;
    assert.equal(run.precision, precision);
    assert.equal(ref.report_sha256, sha);
    assert.deepEqual([run.positions, ref.elements, ref.selections, ref.fed_back_tokens],
      [512, 512 * 248320, 508, 507]);
    assert.deepEqual([run.numeric_checked, run.numeric_valid, ref.recomputed, ref.raw_logits_checked,
      ref.native_comparison, ref.state_comparison, ref.last_selection_fed_back], [false, null, false, false, false, false, false]);
    assert.doesNotMatch(JSON.stringify(run), /top2_values|cpu_only_state|layer\.bin|logits\.bin/);
    for (const [error, edit] of [
      ['steps', r => r.steps.pop()],
      ['step', r => r.steps[511].position--],
      ['step', r => r.steps[4].top1++],
      ['step', r => { r.steps[1].top2 = r.steps[1].top1; }],
      ['ranking', r => { r.steps[0].top2_values_f32le = '0000c07f00000000'; }],
      ['ranking', r => { r.steps[4].top2 = 0; r.steps[4].top2_values_f32le = '0000000000000000'; }],
      ['state', r => r.cpu_only_state[14].layer++],
      ['binding', r => r.generated_ids[507]++],
      ['binding', r => r.input_ids[511]++],
      ['binding', r => { r.stop_reason = 'eos'; }],
      ['binding', r => { r.run_sha256['manifest.json'] = '0'.repeat(64); }],
      ['scope', r => { r.measured_hardware = true; }],
      ['feedback', r => { r.last_selection_fed_back = true; }],
      ['feedback', r => r.fed_back_tokens++],
      ['identity', r => { r.first_eight_logits_sha256 = '0'.repeat(64); }],
      ['identity', r => { r.scripts_sha256['qwen_feedback_cpu.py'] = '0'.repeat(64); }],
    ]) {
      const changed = JSON.parse(raw);
      edit(changed);
      writeFileSync(directory + '/reference.json', JSON.stringify(changed) + '\n');
      assert.throws(() => loadSimulation(directory), new RegExp('qwen\\.trace\\.' + error + '\\b'));
    }
    copyFileSync(archive + (precision === 'w8a8' ? '/w4a8' : '/w8a8') + '/reference.json', directory + '/reference.json');
    assert.throws(() => loadSimulation(directory), /qwen\.trace\.binding/);
    writeFileSync(directory + '/reference.json', raw);
    appendFileSync(directory + '/result.json', '\n');
    assert.throws(() => loadSimulation(directory), /qwen\.trace\.binding/);
  }
});
