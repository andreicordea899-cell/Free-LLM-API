import { describe, expect, it } from 'vitest';
import { fetchOutcome, trackOutcome } from '../src/core/outcome.js';
import { DEFAULT_EXECUTION } from '../src/core/settings.js';
import type { Candle } from '../src/core/types.js';

const H = 3_600_000;
const noCost = { ...DEFAULT_EXECUTION, takerFee: 0, slippage: 0 };
const bar = (i: number, o: number, h: number, l: number, c: number): Candle => ({ openTime: i * H, closeTime: (i + 1) * H - 1, open: o, high: h, low: l, close: c, volume: 1 });
const sig = { side: 'LONG' as const, time: H - 1, entry: 100, stopLoss: 98, takeProfits: [102, 104, 106] as [number, number, number] };

describe('trackOutcome', () => {
  it('is pending with no later candles', () => {
    expect(trackOutcome(sig, [], noCost).status).toBe('pending');
  });

  it('full stop = -1R without costs', () => {
    const o = trackOutcome(sig, [bar(1, 100, 100.5, 97, 97.5)], noCost);
    expect(o.status).toBe('stop');
    expect(o.rMultiple).toBeCloseTo(-1);
  });

  it('all targets = +2R average (1/3 at 1R, 2R, 3R)', () => {
    const o = trackOutcome(sig, [bar(1, 100, 106.5, 99.5, 106)], noCost);
    expect(o.status).toBe('tp3');
    expect(o.rMultiple).toBeCloseTo(2);
  });

  it('TP1 then breakeven = +1/3 R', () => {
    const o = trackOutcome(sig, [bar(1, 100, 102.5, 99.5, 101), bar(2, 101, 101.5, 99, 99.5)], noCost);
    expect(o.status).toBe('breakeven');
    expect(o.rMultiple).toBeCloseTo(1 / 3);
  });

  it('stop is checked before target inside the same bar (pessimistic)', () => {
    const o = trackOutcome(sig, [bar(1, 100, 103, 97, 101)], noCost);
    expect(o.status).toBe('stop');
  });

  it('skips when the next open already gapped past the stop', () => {
    expect(trackOutcome(sig, [bar(1, 97, 98, 96, 97)], noCost).status).toBe('skipped');
  });

  it('short mirror: open position marked to market', () => {
    const s = { side: 'SHORT' as const, time: H - 1, entry: 100, stopLoss: 102, takeProfits: [98, 96, 94] as [number, number, number] };
    const o = trackOutcome(s, [bar(1, 100, 100.5, 99, 99)], noCost);
    expect(o.status).toBe('open');
    expect(o.rMultiple).toBeCloseTo(0.5);
  });

  it('fees make a stop-out slightly worse than -1R', () => {
    const o = trackOutcome(sig, [bar(1, 100, 100.5, 97, 97.5)], DEFAULT_EXECUTION);
    expect(o.rMultiple).toBeLessThan(-1);
    expect(o.rMultiple).toBeGreaterThan(-1.2);
  });
});

describe('fetchOutcome (journal window)', () => {
  // Signal at bar 10; price rallies through every target in bars 11-13, then drifts far away.
  const series: Candle[] = [];
  for (let i = 0; i < 200; i++) {
    if (i <= 10) series.push(bar(i, 100, 100.5, 99.5, 100));
    else if (i <= 13) series.push(bar(i, 100 + (i - 11) * 2, 102 + (i - 11) * 2.5, 99.6 + (i - 11) * 2, 102 + (i - 11) * 2));
    else series.push(bar(i, 150, 151, 149, 150));
  }
  const s10 = { ...sig, time: 11 * H - 1 };
  const calls: [number, number][] = [];
  const src = {
    async history(_s: string, _tf: '1h', start: number, end: number) {
      calls.push([start, end]);
      return series.filter((c) => c.openTime >= start && c.openTime < end && c.closeTime < end);
    },
  };

  it('requests the bars right after the signal, not the latest ones', async () => {
    const now = 200 * H;
    const o = await fetchOutcome(src, 'X', '1h', s10, noCost, now);
    expect(calls.at(-1)![0]).toBe(11 * H);
    expect(calls.at(-1)![1]).toBe(11 * H + (noCost.maxBarsInTrade + 1) * H);
    expect(o.status).toBe('tp3');
    expect(o.rMultiple).toBeCloseTo(2);
    // The pre-audit approach (most recent maxBars+2 candles) would have "entered" at 150 and skipped.
    const recent = series.slice(-(noCost.maxBarsInTrade + 2));
    expect(trackOutcome(s10, recent, noCost).status).toBe('skipped');
  });

  it('is pending when no bar has closed since the signal', async () => {
    expect((await fetchOutcome(src, 'X', '1h', s10, noCost, 11 * H)).status).toBe('pending');
  });
});
