import { createHash } from 'node:crypto';
import { verifyHalReview } from '../../apps/manager/hal-review.mjs';

// Generated in memory, never placed under runs or accepted by the CLI.
// Small counters and predictable IDs are deliberately unlike real evidence.
const sha = value => createHash('sha256').update(value).digest('hex');
const firstKey = 'canonical-f32', otherKey = 'canonical-w8a8';
const flags = { hardware_verified: false, deployable: false, timed: false };
const base = { archive: '0aaad35', ...flags };

function fixture() {
  const cases = new Map(), full = sha('synthetic Full');
  const steps = Array.from({ length: 512 }, (_, position) => ({
    position, sha256: sha('synthetic ' + position), logits_sha256: sha('scores ' + position),
    input_id: position, top1: position + 1, top2: 0, top1_f32le: '0000803f', top2_f32le: '00000000',
  }));
  const schedules = ['pipeline','paired'].map((schedule, n) => ({
    schedule, paths: [0,2].map(rx => ({ id: 'hal-rx' + rx, elf_sha256: sha('test ELF ' + rx) })),
    batches: Array(512).fill(10 - n), workload_batches: 512 * (10 - n), mcu_frames: 512 * 5 + 8,
    nodes: [], dma_segments: 16, dma_commits: 8, load_bytes: 64, store_bytes: 32, received: 96,
    report_sha256: sha('fixture'), replay_sha256: sha('requests'), replies_sha256: sha('responses'),
  }));
  for (const key of [firstKey, otherKey, 'canonical-w4a8','balanced-w8a8','balanced-w4a8','fitted-w4a8']) cases.set(key, {
    ...base, key, image_sha256: sha('fixture ' + key), precision: key.split('-')[1],
    short: { positions: 7, steps: steps.slice(0, 7), schedules },
    long: { steps, schedules, positions: 512, generated_ids: steps.slice(4).map(s => s.top1), vocab: 1024,
      checkpoints_sha256: sha('synthetic state'), resident: { batches: 4096, reused_bytes: 1024 } },
    attention: { samples: [0,6,127,128,255,256,383,384,511].map(position => ({ position })) },
  });
  const doc = {
    schema: 'siant-hal-segments-review-v1', revision: 'd9387a005d8565e5448cb9ccab3fb05f0cec44b8',
    ...flags, complete: true, full_sha256: full, runs: [],
  };
  function add(first, last, rx = 0, schedule = 'pipeline', kind = 'segment', key = firstKey) {
    const hashes = steps.slice(first, last + 1).map(step => step.sha256).join('');
    doc.runs.push({ kind, first, last, key, rx, schedule, image_sha256: cases.get(key).image_sha256,
      elf_sha256: sha('test ELF ' + rx), report_sha256: sha('test report ' + doc.runs.length),
      restore_sha256: kind === 'segment' ? sha('metadata ' + first) : null,
      restore_frames: 900 * Math.ceil(first / 128), steps_sha256: sha(Buffer.from(hashes, 'hex')),
      workload_batches: (last - first + 1) * (schedule === 'pipeline' ? 10 : 9),
      mcu_frames: (last - first + 1) * 5 });
  }
  add(0, 511, 0, 'pipeline', 'continuous');
  for (const [from, to] of [[0,15],[127,128],[255,255],[256,257],[384,384],[510,511],[511,511]]) add(from, to);
  for (let i = 0; i < 512; i += 16) add(i, i + 15, 2);
  add(127, 128, 0, 'paired');
  function verify(data = doc) {
    const bytes = Buffer.from(JSON.stringify(data));
    return verifyHalReview(bytes, sha(bytes), cases, full);
  }
  return { cases, full, doc, verify, add };
}

function indexFor(cases, full, extra) {
  const keys = [...cases.keys(), ...['tiny-zero','tiny-dense'].flatMap(type =>
    ['f32','w8a8','w4a8'].map(p => type + '-' + p))];
  return {
    ...base, available: true, hal_review: extra?.index, sha256: { full, long: sha('fixture') },
    cases: keys.map(key => ({ key, precision: key.split('-').at(-1), short_positions: 7, has_long: cases.has(key) })),
    totals: { tiny: { routes: 0 }, smollm2: { routes: 0 }, long: { positions: 512 },
      attention: { routes: 0, checked_f32: 0 } },
  };
}

export { fixture, firstKey, otherKey, indexFor, sha };
