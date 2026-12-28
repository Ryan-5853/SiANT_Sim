// Input rows have already passed the CSV bounds and integer checks. Keep the
// rate search independent of the fitted values and holdout observations.
const u32 = 0xffffffffn;
const ns = 1000000000n;

function intervals(train, change) {
  const rows = train.filter(row => row.change === change);
  if (!rows.length) return null;
  const first = rows.reduce((a, b) => a.bytes <= b.bytes ? a : b);
  const last = rows.reduce((a, b) => a.bytes >= b.bytes ? a : b);
  const x = BigInt(first.bytes), z = BigInt(last.bytes);
  if (z < 2n * x) return null;

  // y = a + ceil(bytes * ns / B). Eliminate the common slope from the two
  // extreme lengths. The strict interval k-z < a*(z-x) < k+x contains at
  // most three integer offsets when z >= 2*x. Never divide a negative bound.
  const span = z - x, k = z * BigInt(first.observed) - x * BigInt(last.observed);
  const start = k < z ? 0n : (k - z) / span + 1n;
  const result = [];
  for (let a = start; a * span < k + x && a <= (change ? 2n : 1n) * u32; a++) {
    let lo = 1n, hi = u32;
    for (const row of rows) {
      const t = BigInt(row.observed) - a;
      if (t <= 0n) { hi = 0n; break; }
      // ceil(N / B) = t iff (t-1)*B <= N-1 < t*B.
      const n = BigInt(row.bytes) * ns - 1n;
      const lower = n / t + 1n;
      if (lower > lo) lo = lower;
      if (t > 1n) {
        const upper = n / (t - 1n);
        if (upper < hi) hi = upper;
      }
      if (lo > hi) break;
    }
    if (lo <= hi) result.push({ a, lo, hi });
  }
  return result;
}

export function linkAmbiguity(train, { bytes, change }) {
  const same = intervals(train, 0), switched = intervals(train, 1);
  const point = { bytes, change, min_ns: null, max_ns: null };
  if (!same || !switched) return { ...point, status: 'incomplete', count: null };

  // For any one bandwidth the two offsets are fixed by the observations,
  // so all nonempty intersections are disjoint. Rate never increases time.
  let count = 0n, min, max;
  const n = BigInt(bytes) * ns - 1n;
  for (const first of same) for (const next of switched) {
    const turn = next.a - first.a;
    if (turn < 0n || turn > u32) continue;
    const lo = first.lo > next.lo ? first.lo : next.lo;
    const hi = first.hi < next.hi ? first.hi : next.hi;
    if (lo > hi) continue;
    count += hi - lo + 1n;
    const offset = change ? next.a : first.a;
    const lower = offset + n / hi + 1n, upper = offset + n / lo + 1n;
    if (min === undefined || lower < min) min = lower;
    if (max === undefined || upper > max) max = upper;
  }
  if (!count) return { ...point, status: 'no_exact', count: 0 };
  // The count fits in uint32. At 1 B/s a legal holdout can exceed 2^53 ns.
  return { bytes, change, status: 'exact', count: Number(count), min_ns: String(min), max_ns: String(max) };
}
