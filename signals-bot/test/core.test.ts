import { describe, expect, it } from 'vitest';
import { atr, ema, rsi, sma, macd, adx, donchianPrev, volumeZ } from '../src/core/indicators.js';
import { computeFeatures, lastClosedIndex, resample } from '../src/core/features.js';
import { sizePosition } from '../src/core/risk.js';
import { runBacktest } from '../src/core/backtest.js';
import { evaluate } from '../src/core/strategy.js';
import { DEFAULT_SETTINGS, mergeSettings, validateSettings } from '../src/core/settings.js';
import { binance, bybit } from '../src/core/exchange.js';
import { formatPrice } from '../src/core/scanner.js';
import { makeCandles } from './synthetic.js';

const H = 3_600_000;

describe('indicators', () => {
  it('sma and ema basic values', () => {
    expect(sma([1, 2, 3, 4, 5], 3).slice(2)).toEqual([2, 3, 4]);
    const e = ema([1, 2, 3, 4, 5], 3);
    expect(e[2]).toBeCloseTo(2); // seeded with SMA
    expect(e[3]).toBeCloseTo(3); // 4*0.5 + 2*0.5
    expect(e[4]).toBeCloseTo(4);
    expect(Number.isNaN(e[1])).toBe(true);
  });

  it('rsi extremes', () => {
    const up = Array.from({ length: 40 }, (_, i) => 100 + i);
    expect(rsi(up, 14).at(-1)).toBe(100);
    const down = Array.from({ length: 40 }, (_, i) => 100 - i);
    expect(rsi(down, 14).at(-1)).toBe(0);
    const flat = Array.from({ length: 40 }, () => 100);
    expect(rsi(flat, 14).at(-1)).toBe(50);
  });

  it('rsi matches a reference value (Wilder, 14)', () => {
    // Classic Wilder example series: avg gain 0.23857, avg loss 0.1 => RSI 70.464 (exact, unrounded).
    const closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.1, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28];
    expect(rsi(closes, 14).at(-1)).toBeCloseTo(70.464, 3);
  });

  it('atr equals constant range', () => {
    const n = 50;
    const high = Array.from({ length: n }, () => 11);
    const low = Array.from({ length: n }, () => 9);
    const close = Array.from({ length: n }, () => 10);
    expect(atr(high, low, close, 14).at(-1)).toBeCloseTo(2);
  });

  it('donchianPrev excludes current bar', () => {
    const high = [1, 2, 3, 10];
    const low = [0, 1, 2, 3];
    expect(donchianPrev(high, low, 3).upper[3]).toBe(3);
  });

  it('all series are causal (prefix computation == full computation)', () => {
    const c = makeCandles(600, { seed: 7 });
    const full = computeFeatures(c);
    const part = computeFeatures(c.slice(0, 400));
    for (const key of ['ema21', 'ema50', 'ema200', 'rsi', 'atr', 'macdHist', 'adx', 'bbWidthRank', 'donUpper', 'volZ'] as const) {
      for (let i = 0; i < 400; i++) {
        const a = full[key][i];
        const b = part[key][i];
        if (Number.isNaN(a)) expect(Number.isNaN(b)).toBe(true);
        else expect(b).toBeCloseTo(a, 9);
      }
    }
  });

  it('macd / adx / volumeZ produce finite values after warm-up', () => {
    const c = makeCandles(300, { seed: 3 });
    const close = c.map((x) => x.close);
    expect(Number.isFinite(macd(close).hist.at(-1)!)).toBe(true);
    const a = adx(c.map((x) => x.high), c.map((x) => x.low), close);
    expect(a.adx.at(-1)!).toBeGreaterThanOrEqual(0);
    expect(a.adx.at(-1)!).toBeLessThanOrEqual(100);
    expect(Number.isFinite(volumeZ(c.map((x) => x.volume)).at(-1)!)).toBe(true);
  });
});

describe('timeframe alignment', () => {
  it('resample keeps only complete buckets', () => {
    const c = makeCandles(10, { t0: 0 });
    const r = resample(c, H, 4 * H);
    expect(r).toHaveLength(2); // 8 complete hours, 2 left over dropped
    expect(r[0].open).toBe(c[0].open);
    expect(r[0].close).toBe(c[3].close);
    expect(r[0].high).toBe(Math.max(...c.slice(0, 4).map((x) => x.high)));
    expect(r[1].closeTime).toBe(8 * H - 1);
  });

  it('lastClosedIndex never returns an HTF bar that closes after t', () => {
    const htf = resample(makeCandles(100, { t0: 0 }), H, 4 * H);
    expect(lastClosedIndex(htf, 4 * H - 2)).toBe(-1);
    expect(lastClosedIndex(htf, 4 * H - 1)).toBe(0);
    expect(lastClosedIndex(htf, 7 * H)).toBe(0);
    expect(lastClosedIndex(htf, 8 * H - 1)).toBe(1);
  });
});

describe('risk sizing', () => {
  it('loss at stop equals the risk budget (fees included)', () => {
    const s = sizePosition('LONG', 100, 98, { ...DEFAULT_SETTINGS.risk, equity: 1000, riskPct: 1 }, 0.0005);
    const loss = s.quantity * 2 + 0.0005 * s.quantity * (100 + 98);
    expect(loss).toBeCloseTo(10, 6);
    expect(s.leverage).toBeGreaterThanOrEqual(1);
    expect(s.liquidationPrice).toBeLessThan(98);
    expect(s.liqToStopRatio).toBeGreaterThanOrEqual(2);
    expect(s.warnings).toHaveLength(0);
  });

  it('short liquidation is above entry and beyond the stop', () => {
    const s = sizePosition('SHORT', 100, 101, DEFAULT_SETTINGS.risk, 0.0005);
    expect(s.liquidationPrice).toBeGreaterThan(101);
  });

  it('warns when a tight stop would need unsafe leverage', () => {
    const s = sizePosition('LONG', 100, 99.9, { ...DEFAULT_SETTINGS.risk, maxLeverage: 5, riskPct: 2 }, 0.0005);
    expect(s.warnings.length).toBeGreaterThan(0);
    expect(s.leverage).toBeLessThanOrEqual(5);
  });
});

describe('strategy', () => {
  const ltfC = makeCandles(3000, { seed: 11, drift: 0.0004 });
  const htfC = resample(ltfC, H, 4 * H);
  const ltf = computeFeatures(ltfC);
  const htf = computeFeatures(htfC);

  it('only trades in the direction of the higher-timeframe trend', () => {
    let count = 0;
    for (let i = 300; i < ltfC.length; i++) {
      const j = lastClosedIndex(htfC, ltfC[i].closeTime);
      const { signal } = evaluate({ symbol: 'TEST', ltf, i, htf, j, timeframe: '1h', htfTimeframe: '4h', cfg: DEFAULT_SETTINGS.strategy });
      if (!signal) continue;
      count++;
      const dir = signal.side === 'LONG' ? 1 : -1;
      expect(dir * (htf.close[j] - htf.ema200[j])).toBeGreaterThan(0);
      expect(signal.score).toBeGreaterThanOrEqual(DEFAULT_SETTINGS.strategy.minScore);
      expect(signal.score).toBeLessThanOrEqual(100);
      // Levels are on the correct side and R is consistent.
      expect(dir * (signal.entry - signal.stopLoss)).toBeGreaterThan(0);
      expect(dir * (signal.takeProfits[0] - signal.entry)).toBeCloseTo(signal.riskPerUnit, 6);
      expect(signal.riskPerUnit).toBeGreaterThanOrEqual(signal.atr * 0.999);
      expect(signal.riskPerUnit).toBeLessThanOrEqual(signal.atr * 3.001);
    }
    expect(count).toBeGreaterThan(0);
  });

  it('funding against a crowded side lowers the score', () => {
    for (let i = 300; i < ltfC.length; i++) {
      const j = lastClosedIndex(htfC, ltfC[i].closeTime);
      const base = { symbol: 'T', ltf, i, htf, j, timeframe: '1h' as const, htfTimeframe: '4h' as const, cfg: DEFAULT_SETTINGS.strategy };
      const a = evaluate(base);
      if (!a.signal) continue;
      const crowded = a.signal.side === 'LONG' ? 0.002 : -0.002;
      const b = evaluate({ ...base, deriv: { fundingRate: crowded } });
      expect(b.candidate!.score).toBe(a.signal.score - 10);
      return;
    }
    throw new Error('no signal found to test');
  });
});

describe('backtest', () => {
  const ltf = makeCandles(4000, { seed: 21, drift: 0.0002 });
  const htf = resample(ltf, H, 4 * H);
  const base = { symbol: 'TEST', timeframe: '1h' as const, htfTimeframe: '4h' as const, strategy: DEFAULT_SETTINGS.strategy, risk: DEFAULT_SETTINGS.risk, execution: DEFAULT_SETTINGS.execution };

  it('produces trades with consistent accounting', () => {
    const res = runBacktest({ ...base, ltf, htf });
    expect(res.stats.trades).toBeGreaterThan(0);
    const sumPnl = res.trades.reduce((s, t) => s + t.pnl, 0);
    expect(res.stats.endEquity).toBeCloseTo(base.risk.equity + sumPnl, 6);
    for (const t of res.trades) {
      // A full stop-out costs slightly more than 1R because of fees/slippage, never much more.
      expect(t.rMultiple).toBeGreaterThan(-1.6);
      if (t.exitReason === 'stop') expect(t.rMultiple).toBeLessThan(-0.95);
      if (t.exitReason === 'tp3') expect(t.rMultiple).toBeGreaterThan(1.5);
      expect(t.exitTime).toBeGreaterThan(t.entryTime);
    }
    // Positions never overlap.
    for (let k = 1; k < res.trades.length; k++) expect(res.trades[k].entryTime).toBeGreaterThan(res.trades[k - 1].exitTime);
  });

  it('has no look-ahead: truncating future data does not change past trades', () => {
    const full = runBacktest({ ...base, ltf, htf });
    const cut = 3000;
    const cutTime = ltf[cut - 1].closeTime;
    const part = runBacktest({ ...base, ltf: ltf.slice(0, cut), htf: htf.filter((c) => c.closeTime <= cutTime) });
    const closedBefore = (ts: typeof full.trades) => ts.filter((t) => t.exitTime < cutTime && t.exitReason !== 'end');
    expect(closedBefore(part.trades)).toEqual(closedBefore(full.trades));
  });
});

describe('settings', () => {
  it('merges partial stored settings over defaults and validates', () => {
    const s = mergeSettings({ timeframe: '15m', risk: { riskPct: 2 } });
    expect(s.timeframe).toBe('15m');
    expect(s.risk.riskPct).toBe(2);
    expect(s.risk.equity).toBe(DEFAULT_SETTINGS.risk.equity);
    expect(validateSettings(s)).toEqual([]);
    expect(validateSettings({ ...s, htfTimeframe: '5m' }).length).toBe(1);
    expect(validateSettings({ ...s, risk: { ...s.risk, riskPct: 10 } }).length).toBe(1);
  });
});

describe('exchange adapters', () => {
  const now = Date.now();
  const mk = (body: unknown) => async () => ({ ok: true, status: 200, json: async () => body });

  it('binance drops the still-forming candle', async () => {
    const rows = [
      [now - 2 * H, '1', '2', '0.5', '1.5', '10', now - H - 1],
      [now - H, '1.5', '2', '1', '1.8', '12', now + H], // forming
    ];
    const ex = binance(mk(rows));
    const c = await ex.recentCandles('BTCUSDT', '1h', 10);
    expect(c).toHaveLength(1);
    expect(c[0].close).toBe(1.5);
  });

  it('bybit sorts newest-first rows ascending and computes closeTime', async () => {
    const t = Math.floor((now - 5 * H) / H) * H;
    const body = { retCode: 0, retMsg: 'OK', result: { list: [[String(t + H), '2', '3', '1', '2.5', '5', '0'], [String(t), '1', '2', '0.5', '2', '4', '0']] } };
    const ex = bybit(mk(body));
    const c = await ex.recentCandles('BTCUSDT', '1h', 10);
    expect(c.map((x) => x.openTime)).toEqual([t, t + H]);
    expect(c[0].closeTime).toBe(t + H - 1);
  });

  it('surfaces a helpful message for geo-blocked responses', async () => {
    const ex = binance(async () => ({ ok: false, status: 451, json: async () => ({}) }));
    await expect(ex.recentCandles('BTCUSDT', '1h', 5)).rejects.toThrow(/regiunea/);
  });
});

describe('formatPrice', () => {
  it('rounds to tick size', () => {
    expect(formatPrice(65432.123, 0.1)).toBe('65432.1');
    expect(formatPrice(0.123456, 0.0001)).toBe('0.1235');
    expect(formatPrice(12.37, 0.25)).toBe('12.25');
    expect(formatPrice(100.4, 1)).toBe('100');
  });
});
