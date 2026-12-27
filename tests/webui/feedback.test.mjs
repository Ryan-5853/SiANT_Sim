import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';
import { copyFileSync, linkSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync,
  unlinkSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createManager } from '../../apps/manager/server.mjs';
import { openFeedback } from '../../apps/manager/feedback.mjs';

const archive = process.env.SIANT_WEBUI_FEEDBACK;
const native = 'b5ea543/feedback', hal = 'ca7983f/hal-feedback';
const long = 'dc076eb/long', attention = '3c78dcc/attention';
const sum = rows => rows.reduce((a, b) => a + b, 0);

function temporary(t) {
  const build = fileURLToPath(new URL('../../build/', import.meta.url));
  mkdirSync(build, { recursive: true });
  const root = mkdtempSync(join(build, 'feedback-test-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return root;
}
async function listen(t, feedback) {
  const service = createManager({ tickMs: 0, feedback });
  const base = await service.start(0);
  t.after(() => service.stop());
  return base + '/api/v1/feedback';
}

test('feedback is optional and has no query, upload or filesystem interface', async t => {
  const url = await listen(t);
  assert.deepEqual(await (await fetch(url)).json(), { available: false });
  for (const part of ['/boot', '/boot/edges.json', '/canonical-f32', '/canonical-f32/segments', '/canonical-f32/timing', '/canonical-f32/native',
    '/constructor', '/runs%2fexample', '/__proto__']) {
    assert.equal((await fetch(url + part)).status, 404);
  }
  assert.equal((await fetch(url + '?path=example')).status, 400);
  assert.equal((await fetch(url, { headers: { Origin: 'http://other.local' } })).status, 403);
  for (const path of ['', '/boot', '/canonical-f32/timing', '/canonical-f32/native']) {
    assert.equal((await fetch(url + path, { method: 'POST', headers: { Origin: new URL(url).origin } })).status, 404);
  }
});

test('feedback rejects missing or unsafe report trees and unreviewed manifests', t => {
  const root = temporary(t), file = join(root, hal, 'routes.json');
  assert.throws(() => openFeedback(''), /归档目录/);
  assert.throws(() => openFeedback(root), /子目录/);
  mkdirSync(join(root, native), { recursive: true });
  mkdirSync(dirname(file), { recursive: true });
  for (const value of ['{}', '{"schema":"siant-feedback-routes-v1","hardware_verified":true}',
    Buffer.alloc(0), Buffer.alloc(128 * 1024 + 1)]) {
    writeFileSync(file, value);
    assert.throws(() => openFeedback(root), /routes.json/);
  }
  unlinkSync(file);
  const other = join(root, 'untrusted');
  writeFileSync(other, '{}');
  for (const make of [linkSync, symlinkSync]) {
    make(other, file);
    assert.throws(() => openFeedback(root), /文件类型与大小/);
    unlinkSync(file);
  }
  symlinkSync(root, join(root, 'alias'));
  assert.throws(() => openFeedback(join(root, 'alias')), /符号链接/);
});

if (archive) {
  test('feedback compares both schedules against M7 prefixes, all host positions and 24 attention routes', async t => {
    const url = await listen(t, archive);
    for (const method of ['POST', 'PUT', 'DELETE']) {
      const result = await fetch(url + '/canonical-f32/timing', { method, headers: { Origin: new URL(url).origin } });
      assert.equal(result.status, 404);
    }
    const index = await (await fetch(url)).json();
    assert.equal(index.available, true);
    assert.equal((await fetch(url + '/boot')).status, index.boot_review ? 200 : 404);
    if (index.native_f32) {
      assert.equal(index.native_f32.numeric_valid, false);
      assert.equal(index.native_f32.outside, 20);
      assert.equal(index.native_f32.elements, 1029504);
    }
    for (const field of ['hardware_verified', 'timed', 'deployable']) assert.equal(index[field], false);
    assert.equal(index.cases.length, 12);
    assert.equal(index.totals.long.workload_batches, 86382080);
    assert.equal(index.totals.attention.checked_f32, 3732480);
    assert.equal(index.totals.smollm2.routes, 60);
    assert.equal(index.totals.tiny.routes, 60);
    const halRows = index.hal_review ?
      JSON.parse(readFileSync(join(archive, 'd9387a0/review.json'), 'utf8')).runs : [];
    let paths = 0, positions = 0, probes = 0;
    for (const { key, has_long } of index.cases) {
      const raw = await (await fetch(url + '/' + key)).text();
      assert.ok(Buffer.byteLength(raw) < 220 * 1024);
      assert.doesNotMatch(raw, /heads_f32le_hex|actual-heads|\/home\/|\.log"|\.json"|validation\.json/);
      const item = JSON.parse(raw);
      assert.equal(item.key, key);
      assert.equal(item.archive, index.archive);
      const nativeLong = await fetch(url + '/' + key + '/native');
      if (!index.native_long || key !== 'canonical-f32') assert.equal(nativeLong.status, 404);
      else {
        assert.equal(nativeLong.status, 200);
        const native = await nativeLong.json();
        assert.equal(native.key, key);
        assert.equal(native.cpu_threads, 1);
        assert.equal(native.full_sha256, index.sha256.full);
        assert.equal(native.report_sha256, index.native_long.report_sha256);
        assert.equal(native.firmware_sha256, item.long.checkpoints_sha256);
        assert.equal(native.double_sha256, index.native_long.double_sha256);
        if (native.double_sha256) {
          assert.equal(native.double.report_sha256, native.double_sha256);
          assert.equal(native.double.original_sha256, native.report_sha256);
          assert.equal(native.double.original_numeric_valid, false);
        } else assert.equal(native.double, undefined);
        for (const field of ['hardware_verified','deployable','numeric_valid','measured_hardware','timed']) {
          assert.equal(native[field], false);
        }
        assert.equal(index.native_long.sha256, createHash('sha256').update(JSON.stringify(native)).digest('hex'));
      }
      const timing = await fetch(url + '/' + key + '/timing');
      if (!index.stream_timing || !['canonical-f32','canonical-w8a8','canonical-w4a8'].includes(key)) {
        assert.equal(timing.status, 404);
      } else {
        assert.equal(timing.status, 200);
        const group = await timing.json();
        assert.equal(group.key, key);
        assert.equal(group.archive, 'f5277be');
        assert.equal(group.base_archive, item.archive);
        assert.equal(group.image_sha256, item.image_sha256);
        assert.equal(group.full_sha256, index.sha256.full);
        assert.equal(group.view_sha256, index.stream_timing.view_sha256);
        assert.equal(group.mode, 'timing');
        assert.equal(group.norm_policy, 'stream');
        for (const field of ['hardware_verified','deployable','numeric']) assert.equal(group[field], false);
        assert.deepEqual(index.stream_timing.records[key], {
          count: 4, sha256: createHash('sha256').update(JSON.stringify(group)).digest('hex'),
        });
        assert.equal(group.runs.length, 4);
        if (key === 'canonical-w4a8' && index.stream_timing.sensitivity) {
          const view = group.sensitivity;
          assert.equal(view.summary_sha256, index.stream_timing.sensitivity.summary_sha256);
          assert.equal(view.reference_sha256, group.runs[3].result_sha256);
          assert.equal(view.firmware_sha256, item.long.schedules[1].report_sha256);
          assert.equal(view.totals.frames, 5115392);
          assert.equal(view.totals.request_bytes, 481122304);
          assert.equal(view.totals.reply_bytes, 266000384);
          assert.equal(view.cases[0].ttft_ns, group.runs[3].ttft_ns);
          assert.equal(view.cases[0].steady_ns, sum(group.runs[3].elapsed_ns.slice(5)));
          assert.deepEqual(view.cases.map(row => row.name), ['baseline','command','payload','ddr','gemv','setup']);
          assert.equal(view.measured_hardware, false);
          assert.equal(view.numeric, false);
        } else assert.equal(group.sensitivity, undefined);
        for (const [i, row] of group.runs.entries()) {
          assert.equal(row.elapsed_ns.length, 512);
          assert.equal(row.schedule, i % 2 ? 'paired' : 'pipeline');
          assert.equal(row.data_Bps, i < 2 ? 64000000 : 52000000);
          assert.equal(row.ttft_ns, sum(row.elapsed_ns.slice(0, 5)));
          assert.equal(row.sim_time_ns, sum(row.elapsed_ns));
          assert.equal(row.steady_tokens_per_second, 507e9 / sum(row.elapsed_ns.slice(5)));
        }
      }
      const response = await fetch(url + '/' + key + '/segments');
      if (!index.hal_review || !has_long) assert.equal(response.status, 404);
      else {
        assert.equal(response.status, 200);
        const group = await response.json();
        assert.equal(group.key, key);
        assert.equal(group.archive, 'd9387a0');
        assert.equal(group.base_archive, item.archive);
        assert.equal(group.image_sha256, item.image_sha256);
        assert.equal(group.review_sha256, index.hal_review.review_sha256);
        assert.deepEqual(group.runs.map(r => r.mmio), halRows.filter(r => r.key === key).map(r => r.mmio));
        assert.equal(group.full_sha256, index.sha256.full);
        for (const field of ['hardware_verified', 'timed', 'deployable']) assert.equal(group[field], false);
        assert.deepEqual(index.hal_review.records[key], {
          count: group.runs.length, sha256: createHash('sha256').update(JSON.stringify(group)).digest('hex'),
        });
      }
      for (const field of ['hardware_verified', 'timed', 'deployable']) assert.equal(item[field], false);
      const { short, long, attention } = item;
      for (const run of short.schedules) {
        assert.equal(run.nodes.length, 4);
        assert.equal(sum(run.nodes.map(n => n.frames)), run.mcu_frames);
        assert.equal(sum(run.batches), run.workload_batches);
        assert.deepEqual(run.paths.map(r => r.id), ['direct', 'rx0', 'rx2', 'hal-rx0', 'hal-rx2']);
        paths += run.paths.length;
      }
      if (!has_long) {
        assert.equal(long, null);
        assert.equal(attention, null);
        if (key.startsWith('tiny-zero')) {
          assert.equal(short.stop_reason, 'eos');
          assert.deepEqual(short.generated_ids, [0]);
        } else assert.equal(short.steps.length, 5);
        continue;
      }
      assert.equal(short.steps.length, 7);
      assert.deepEqual(short.generated_ids, long.generated_ids.slice(0, 3));
      assert.equal(long.generated_ids.length, 508);
      assert.deepEqual(long.steps.map(s => s.input_id), [504, 3575, 282, 4649, 314, ...long.generated_ids.slice(0, -1)]);
      assert.deepEqual(long.steps.slice(4).map(s => s.top1), long.generated_ids);
      for (const [i, run] of long.schedules.entries()) {
        assert.equal(run.batches.length, 512);
        assert.equal(sum(run.batches), run.workload_batches);
        assert.deepEqual(run.batches, run.batches.map((_, j) => run.batches[0] + (i ? 270 : 450) * Math.floor(j / 128)));
        positions += run.batches.length;
      }
      assert.deepEqual(attention.samples.map(s => s.position), [0, 6, 127, 128, 255, 256, 383, 384, 511]);
      assert.ok(attention.samples.every(s => s.layers.length === 30 && s.keys === s.position + 1));
      for (const [i, run] of attention.schedules.entries()) {
        assert.equal(sum(run.samples.map(s => s.work_frames)), i ? 3510 : 8100);
        assert.equal(sum(run.samples.map(s => s.read_bytes)), 95500800);
        assert.equal(sum(run.samples.map(s => s.dma_segments)), 25560);
        assert.deepEqual(run.samples[3].blocks, [128, 1]);
        assert.deepEqual(run.samples.at(-1).blocks, [128, 128, 128, 128]);
        assert.deepEqual(run.paths.map(p => p.id), ['hal-rx0', 'hal-rx2']);
        probes += run.paths.length;
      }
      if (key === 'canonical-f32') {
        assert.equal(long.steps.at(-1).top1, 260);
        assert.equal(long.steps.at(-1).top1_f32le, '8b6bec41');
        assert.deepEqual(long.schedules.map(s => s.workload_batches), [13126656, 9552384]);
        assert.deepEqual(short.generated_ids, [260, 3575, 282]);
      }
    }
    assert.deepEqual([paths, positions, probes], [120, 6144, 24]);
  });

  test('feedback fails closed on altered native, HAL, long, oracle and shared or standalone M7 reports', t => {
    const root = temporary(t), reference = openFeedback(archive);
    const shared = reference.index.attention_format === 'shared';
    function copy(path) {
      const file = join(root, path);
      mkdirSync(dirname(file), { recursive: true });
      copyFileSync(join(archive, path), file);
    }
    for (const name of [hal + '/routes.json', long + '/summary.json', long + '/full512.json',
      attention + '/summary.json']) copy(name);
    for (const { key, has_long } of reference.index.cases) {
      if (has_long) {
        for (const name of ['metadata.json', 'oracle.json', ...(shared ? ['actual-heads.f32'] : [])]) {
          copy(`${attention}/${key}/${name}`);
        }
      }
      for (const mode of ['pipeline', 'paired']) {
        copy(`${native}/${key}-${mode}.json`);
        if (has_long) copy(`${long}/${key}-${mode}.json`);
        for (const rx of [0, 2]) {
          copy(`${hal}/${key}-${mode}-rx${rx}.json`);
          if (has_long) copy(`${attention}/${key}/hal-${mode}-rx${rx}${shared ? '.template' : ''}.json`);
        }
      }
    }
    const { boot_review, hal_review, stream_timing, native_long, ...prior } = reference.index;
    assert.deepEqual(openFeedback(root).index, { ...prior, native_f32: null });
    if (prior.native_f32) copy('89faa13/trace.json');
    const supplemental = 'd9387a0/review.json', reviewFile = join(root, supplemental);
    mkdirSync(dirname(reviewFile));
    assert.deepEqual(openFeedback(root).index, prior);
    writeFileSync(reviewFile, '{}');
    assert.throws(() => openFeedback(root), /review\.json SHA-256/);
    unlinkSync(reviewFile);
    symlinkSync(join(root, long, 'summary.json'), reviewFile);
    assert.throws(() => openFeedback(root), /文件类型与大小/);
    unlinkSync(reviewFile);
    const comparison = 'f5277be/comparison.json', timingFile = join(root, comparison);
    mkdirSync(dirname(timingFile));
    assert.deepEqual(openFeedback(root).index, prior);
    writeFileSync(timingFile, '{}');
    assert.throws(() => openFeedback(root), /comparison\.json SHA-256/);
    unlinkSync(timingFile);
    symlinkSync(join(root, long, 'summary.json'), timingFile);
    assert.throws(() => openFeedback(root), /文件类型与大小/);
    unlinkSync(timingFile);
    const nativeLong = 'd5-native-512/comparison.json', nativeFile = join(root, nativeLong);
    mkdirSync(dirname(nativeFile));
    assert.deepEqual(openFeedback(root).index, prior);
    writeFileSync(nativeFile, '{}');
    assert.throws(() => openFeedback(root), /comparison\.json SHA-256/);
    unlinkSync(nativeFile);
    symlinkSync(join(root, long, 'summary.json'), nativeFile);
    assert.throws(() => openFeedback(root), /文件类型与大小/);
    unlinkSync(nativeFile);
    const board = '0fbcf98', boardFile = join(root, board, 'summary.json');
    mkdirSync(dirname(boardFile));
    assert.deepEqual(openFeedback(root).index, prior);
    writeFileSync(boardFile, '{}');
    assert.throws(() => openFeedback(root), /summary\.json SHA-256/);
    unlinkSync(boardFile);
    symlinkSync(join(root, long, 'summary.json'), boardFile);
    assert.throws(() => openFeedback(root), /文件类型与大小/);
    unlinkSync(boardFile);
    if (stream_timing?.sensitivity) {
      for (const name of ['summary','reference','experiment','firmware','baseline','command','payload','ddr','gemv','setup']) {
        copy(board + '/' + name + '.json');
      }
      assert.throws(() => openFeedback(root), /流式 Timing/);
    }
    if (stream_timing) copy(comparison);
    const diagnostic = 'd5-double-512/double.json', doubleFile = join(root, diagnostic);
    mkdirSync(dirname(doubleFile));
    symlinkSync(join(root, long, 'summary.json'), doubleFile);
    assert.throws(() => openFeedback(root), /文件类型与大小/);
    unlinkSync(doubleFile);
    writeFileSync(doubleFile, '{}');
    assert.throws(() => openFeedback(root), /缺少原生对照/);
    if (native_long) {
      copy(nativeLong);
      assert.throws(() => openFeedback(root), /double\.json SHA-256/);
    }
    unlinkSync(doubleFile);
    if (native_long?.double_sha256) copy(diagnostic);
    if (hal_review) copy(supplemental);
    if (boot_review) {
      copy('5fe02d5/edges.json');
      for (const dir of ['tiny','smol0','smol2']) for (const file of ['summary.json','evidence.json','checkpoints.bin']) {
        copy('5fe02d5/' + dir + '/' + file);
      }
    }
    assert.deepEqual(openFeedback(root).index, reference.index);
    const prefix = attention + '/canonical-f32/';
    const route = prefix + 'hal-pipeline-rx2' + (shared ? '.template' : '') + '.json';
    for (const name of [native + '/tiny-zero-f32-paired.json', hal + '/canonical-f32-pipeline-rx2.json',
      long + '/canonical-f32-pipeline.json', long + '/full512.json', prefix + 'oracle.json', route,
      ...(shared ? [prefix + 'actual-heads.f32'] : []),
      ...(native_long?.double_sha256 ? [diagnostic] : []),
      ...(boot_review ? ['5fe02d5/edges.json','5fe02d5/tiny/evidence.json'] : []),
      ...(stream_timing?.sensitivity ? [board + '/reference.json', board + '/command.json'] : [])]) {
      const file = join(root, name), bytes = readFileSync(file);
      bytes[Math.floor(bytes.length / 2)] ^= 1;
      writeFileSync(file, bytes);
      assert.throws(() => openFeedback(root), /SHA-256/);
      copy(name);
    }
    unlinkSync(join(root, route));
    assert.throws(() => openFeedback(root), /hal-pipeline-rx2/);
    copy(route);
    writeFileSync(join(root, prefix, 'hal-pipeline-rx2' + (shared ? '' : '.template') + '.json'), '{}');
    assert.throws(() => openFeedback(root), /hal-pipeline-rx2/);
  });
}
