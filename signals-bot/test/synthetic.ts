import type { Candle } from '../src/core/types.js';

/** Deterministic PRNG (mulberry32) so tests are reproducible. */
export function rng(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Random walk with drift and regime switches; OHLC consistent. */
export function makeCandles(n: number, opts: { seed?: number; drift?: number; vol?: number; start?: number; tfMs?: number; t0?: number } = {}): Candle[] {
  const r = rng(opts.seed ?? 1);
  const tfMs = opts.tfMs ?? 3_600_000;
  const t0 = opts.t0 ?? Date.UTC(2024, 0, 1);
  const vol = opts.vol ?? 0.008;
  let price = opts.start ?? 100;
  const out: Candle[] = [];
  for (let i = 0; i < n; i++) {
    // Slow sine regime on top of the drift so both trends and pullbacks occur.
    const drift = (opts.drift ?? 0) + 0.0015 * Math.sin(i / 150);
    const ret = drift + vol * (r() + r() + r() - 1.5);
    const open = price;
    const close = open * (1 + ret);
    const high = Math.max(open, close) * (1 + vol * 0.6 * r());
    const low = Math.min(open, close) * (1 - vol * 0.6 * r());
    const volume = 1000 * (0.5 + r()) * (1 + 3 * Math.abs(ret) / vol);
    out.push({ openTime: t0 + i * tfMs, closeTime: t0 + (i + 1) * tfMs - 1, open, high, low, close, volume });
    price = close;
  }
  return out;
}
