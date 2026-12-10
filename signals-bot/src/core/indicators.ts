/**
 * Causal technical indicators. Every output value at index i depends only on
 * inputs at indices <= i, so a series can be computed once over a whole
 * history and indexed bar-by-bar in the backtest without look-ahead.
 * Values that are not yet defined (warm-up) are NaN.
 */

export function sma(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= period) sum -= values[i - period];
    if (i >= period - 1) out[i] = sum / period;
  }
  return out;
}

/** EMA seeded with the SMA of the first `period` values. */
export function ema(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN);
  if (values.length < period) return out;
  const k = 2 / (period + 1);
  let prev = 0;
  for (let i = 0; i < period; i++) prev += values[i];
  prev /= period;
  out[period - 1] = prev;
  for (let i = period; i < values.length; i++) {
    prev = values[i] * k + prev * (1 - k);
    out[i] = prev;
  }
  return out;
}

/** Wilder's smoothing (RMA), seeded with an SMA. Skips leading NaNs. */
export function rma(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN);
  let start = 0;
  while (start < values.length && Number.isNaN(values[start])) start++;
  if (values.length - start < period) return out;
  let prev = 0;
  for (let i = start; i < start + period; i++) prev += values[i];
  prev /= period;
  out[start + period - 1] = prev;
  for (let i = start + period; i < values.length; i++) {
    prev = (prev * (period - 1) + values[i]) / period;
    out[i] = prev;
  }
  return out;
}

/** RSI (Wilder). */
export function rsi(closes: number[], period = 14): number[] {
  const gains = new Array<number>(closes.length).fill(NaN);
  const losses = new Array<number>(closes.length).fill(NaN);
  for (let i = 1; i < closes.length; i++) {
    const d = closes[i] - closes[i - 1];
    gains[i] = Math.max(d, 0);
    losses[i] = Math.max(-d, 0);
  }
  const ag = rma(gains, period);
  const al = rma(losses, period);
  return ag.map((g, i) => {
    const l = al[i];
    if (Number.isNaN(g) || Number.isNaN(l)) return NaN;
    if (l === 0) return g === 0 ? 50 : 100;
    return 100 - 100 / (1 + g / l);
  });
}

export function trueRange(high: number[], low: number[], close: number[]): number[] {
  return high.map((h, i) => {
    if (i === 0) return h - low[i];
    const pc = close[i - 1];
    return Math.max(h - low[i], Math.abs(h - pc), Math.abs(low[i] - pc));
  });
}

export function atr(high: number[], low: number[], close: number[], period = 14): number[] {
  return rma(trueRange(high, low, close), period);
}

export interface MacdResult {
  macd: number[];
  signal: number[];
  hist: number[];
}

export function macd(closes: number[], fast = 12, slow = 26, signalPeriod = 9): MacdResult {
  const ef = ema(closes, fast);
  const es = ema(closes, slow);
  const line = ef.map((v, i) => v - es[i]);
  const firstValid = line.findIndex((v) => !Number.isNaN(v));
  const signal = new Array<number>(closes.length).fill(NaN);
  if (firstValid >= 0) {
    const tail = ema(line.slice(firstValid), signalPeriod);
    for (let i = 0; i < tail.length; i++) signal[firstValid + i] = tail[i];
  }
  const hist = line.map((v, i) => v - signal[i]);
  return { macd: line, signal, hist };
}

export interface AdxResult {
  adx: number[];
  plusDI: number[];
  minusDI: number[];
}

/** ADX / +DI / -DI (Wilder). */
export function adx(high: number[], low: number[], close: number[], period = 14): AdxResult {
  const n = high.length;
  const plusDM = new Array<number>(n).fill(NaN);
  const minusDM = new Array<number>(n).fill(NaN);
  const tr = new Array<number>(n).fill(NaN);
  for (let i = 1; i < n; i++) {
    const up = high[i] - high[i - 1];
    const down = low[i - 1] - low[i];
    plusDM[i] = up > down && up > 0 ? up : 0;
    minusDM[i] = down > up && down > 0 ? down : 0;
    tr[i] = Math.max(high[i] - low[i], Math.abs(high[i] - close[i - 1]), Math.abs(low[i] - close[i - 1]));
  }
  const sTR = rma(tr, period);
  const sP = rma(plusDM, period);
  const sM = rma(minusDM, period);
  const plusDI = sP.map((v, i) => (sTR[i] ? (100 * v) / sTR[i] : NaN));
  const minusDI = sM.map((v, i) => (sTR[i] ? (100 * v) / sTR[i] : NaN));
  const dx = plusDI.map((p, i) => {
    const m = minusDI[i];
    const s = p + m;
    if (Number.isNaN(s)) return NaN;
    return s === 0 ? 0 : (100 * Math.abs(p - m)) / s;
  });
  return { adx: rma(dx, period), plusDI, minusDI };
}

export function stdev(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN);
  for (let i = period - 1; i < values.length; i++) {
    let s = 0;
    for (let j = i - period + 1; j <= i; j++) s += values[j];
    const m = s / period;
    let v = 0;
    for (let j = i - period + 1; j <= i; j++) v += (values[j] - m) ** 2;
    out[i] = Math.sqrt(v / period);
  }
  return out;
}

export interface BollingerResult {
  mid: number[];
  upper: number[];
  lower: number[];
  width: number[]; // (upper - lower) / mid
}

export function bollinger(closes: number[], period = 20, mult = 2): BollingerResult {
  const mid = sma(closes, period);
  const sd = stdev(closes, period);
  const upper = mid.map((m, i) => m + mult * sd[i]);
  const lower = mid.map((m, i) => m - mult * sd[i]);
  const width = mid.map((m, i) => (upper[i] - lower[i]) / m);
  return { mid, upper, lower, width };
}

/** Highest high / lowest low of the previous `period` bars, EXCLUDING the current bar. */
export function donchianPrev(high: number[], low: number[], period: number): { upper: number[]; lower: number[] } {
  const n = high.length;
  const upper = new Array<number>(n).fill(NaN);
  const lower = new Array<number>(n).fill(NaN);
  for (let i = period; i < n; i++) {
    let hh = -Infinity;
    let ll = Infinity;
    for (let j = i - period; j < i; j++) {
      if (high[j] > hh) hh = high[j];
      if (low[j] < ll) ll = low[j];
    }
    upper[i] = hh;
    lower[i] = ll;
  }
  return { upper, lower };
}

/** Z-score of volume vs. the previous `period` bars (current bar excluded from the baseline). */
export function volumeZ(volume: number[], period = 20): number[] {
  const out = new Array<number>(volume.length).fill(NaN);
  for (let i = period; i < volume.length; i++) {
    let s = 0;
    for (let j = i - period; j < i; j++) s += volume[j];
    const m = s / period;
    let v = 0;
    for (let j = i - period; j < i; j++) v += (volume[j] - m) ** 2;
    const sd = Math.sqrt(v / period);
    out[i] = sd === 0 ? 0 : (volume[i] - m) / sd;
  }
  return out;
}

/** Percentile rank (0..1) of values[i] within the trailing `period` window (inclusive). */
export function percentRank(values: number[], period: number): number[] {
  const out = new Array<number>(values.length).fill(NaN);
  for (let i = period - 1; i < values.length; i++) {
    const x = values[i];
    if (Number.isNaN(x)) continue;
    let below = 0;
    let count = 0;
    for (let j = i - period + 1; j <= i; j++) {
      if (Number.isNaN(values[j])) continue;
      count++;
      if (values[j] < x) below++;
    }
    out[i] = count > 1 ? below / (count - 1) : NaN;
  }
  return out;
}
