import { describe, expect, it } from 'vitest';
import { trackOutcome } from '../src/core/outcome.js';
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
