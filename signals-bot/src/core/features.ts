import type { Candle } from './types.js';
import { adx, atr, bollinger, donchianPrev, ema, macd, percentRank, rsi, volumeZ } from './indicators.js';

/** All indicator series for one candle series. Every array has candles.length entries. */
export interface Features {
  candles: Candle[];
  close: number[];
  high: number[];
  low: number[];
  open: number[];
  ema21: number[];
  ema50: number[];
  ema200: number[];
  rsi: number[];
  atr: number[];
  macdHist: number[];
  adx: number[];
  plusDI: number[];
  minusDI: number[];
  bbWidthRank: number[]; // 0..1 percentile of Bollinger width over 120 bars (low = squeeze)
  donUpper: number[]; // previous 20-bar high
  donLower: number[]; // previous 20-bar low
  volZ: number[];
}

/** Bars needed before all features are defined. */
export const WARMUP_BARS = 220;

export function computeFeatures(candles: Candle[]): Features {
  const close = candles.map((c) => c.close);
  const high = candles.map((c) => c.high);
  const low = candles.map((c) => c.low);
  const open = candles.map((c) => c.open);
  const volume = candles.map((c) => c.volume);
  const m = macd(close);
  const a = adx(high, low, close, 14);
  const bb = bollinger(close, 20, 2);
  const don = donchianPrev(high, low, 20);
  return {
    candles,
    close,
    high,
    low,
    open,
    ema21: ema(close, 21),
    ema50: ema(close, 50),
    ema200: ema(close, 200),
    rsi: rsi(close, 14),
    atr: atr(high, low, close, 14),
    macdHist: m.hist,
    adx: a.adx,
    plusDI: a.plusDI,
    minusDI: a.minusDI,
    bbWidthRank: percentRank(bb.width, 120),
    donUpper: don.upper,
    donLower: don.lower,
    volZ: volumeZ(volume, 20),
  };
}

/**
 * Index of the last higher-timeframe bar that is fully closed at time `t`
 * (closeTime <= t). Returns -1 if none. Binary search; htf must be sorted.
 */
export function lastClosedIndex(htf: Candle[], t: number): number {
  let lo = 0;
  let hi = htf.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (htf[mid].closeTime <= t) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

/**
 * Aggregate candles into a higher timeframe. Only complete buckets are kept,
 * so a partially formed HTF bar never leaks into the result.
 */
export function resample(candles: Candle[], baseMs: number, targetMs: number): Candle[] {
  if (targetMs % baseMs !== 0) throw new Error('target timeframe must be a multiple of the base timeframe');
  const per = targetMs / baseMs;
  const out: Candle[] = [];
  let bucket: Candle[] = [];
  let bucketKey = NaN;
  const flush = () => {
    if (bucket.length === per) {
      out.push({
        openTime: bucketKey * targetMs,
        closeTime: bucketKey * targetMs + targetMs - 1,
        open: bucket[0].open,
        high: Math.max(...bucket.map((c) => c.high)),
        low: Math.min(...bucket.map((c) => c.low)),
        close: bucket[bucket.length - 1].close,
        volume: bucket.reduce((s, c) => s + c.volume, 0),
      });
    }
    bucket = [];
  };
  for (const c of candles) {
    const key = Math.floor(c.openTime / targetMs);
    if (key !== bucketKey) {
      flush();
      bucketKey = key;
    }
    bucket.push(c);
  }
  flush();
  return out;
}
