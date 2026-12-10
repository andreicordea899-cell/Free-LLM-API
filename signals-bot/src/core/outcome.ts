import { timeframeMs, type ExecutionConfig } from './settings.js';
import type { Candle, Side, Timeframe } from './types.js';

export type OutcomeStatus = 'pending' | 'open' | 'tp1' | 'tp2' | 'tp3' | 'stop' | 'breakeven' | 'time' | 'skipped';

export interface Outcome {
  status: OutcomeStatus;
  rMultiple: number; // realized (closed) + open portion marked at last close, net of fees
  tpsHit: number;
  closed: boolean;
  lastPrice?: number;
}

export interface TrackedSignal {
  side: Side;
  time: number; // close time of the signal bar
  entry: number;
  stopLoss: number;
  takeProfits: [number, number, number];
}

/**
 * Follow a live signal through the candles that came after it, with the same
 * management rules as the backtest (entry next open, stop before targets,
 * 1/3 per TP, breakeven after TP1, time stop).
 */
export function trackOutcome(sig: TrackedSignal, after: Candle[], ex: ExecutionConfig): Outcome {
  const bars = after.filter((c) => c.openTime > sig.time).sort((a, b) => a.openTime - b.openTime);
  if (!bars.length) return { status: 'pending', rMultiple: 0, tpsHit: 0, closed: false };
  const dir = sig.side === 'LONG' ? 1 : -1;
  const first = bars[0];
  if (dir * (first.open - sig.stopLoss) <= 0 || dir * (first.open - sig.takeProfits[0]) >= 0) {
    return { status: 'skipped', rMultiple: 0, tpsHit: 0, closed: true, lastPrice: first.open };
  }
  const slip = (p: number, opening: boolean) => ((sig.side === 'LONG') === opening ? p * (1 + ex.slippage) : p * (1 - ex.slippage));
  const entry = slip(first.open, true);
  const shift = entry - sig.entry;
  const risk = Math.abs(sig.entry - sig.stopLoss);
  const tps = sig.takeProfits.map((t) => t + shift);
  let stop = sig.stopLoss + shift;
  let remaining = 1;
  let realized = -ex.takerFee * entry; // per unit of initial quantity
  let tpsHit = 0;
  const close = (fraction: number, price: number) => {
    const px = slip(price, false);
    realized += fraction * (dir * (px - entry) - ex.takerFee * px);
    remaining -= fraction;
  };
  for (let k = 0; k < bars.length; k++) {
    const b = bars[k];
    const adverse = sig.side === 'LONG' ? b.low : b.high;
    const favorable = sig.side === 'LONG' ? b.high : b.low;
    if (dir * (adverse - stop) <= 0) {
      close(remaining, dir * (b.open - stop) < 0 ? b.open : stop);
      return { status: tpsHit ? 'breakeven' : 'stop', rMultiple: realized / risk, tpsHit, closed: true, lastPrice: b.close };
    }
    while (tpsHit < 3 && dir * (favorable - tps[tpsHit]) >= 0) {
      close(tpsHit === 2 ? remaining : 1 / 3, tps[tpsHit]);
      tpsHit++;
      if (tpsHit === 1 && ex.moveStopToBreakevenAfterTp1) stop = entry * (1 + dir * 2 * (ex.takerFee + ex.slippage));
    }
    if (tpsHit === 3) return { status: 'tp3', rMultiple: realized / risk, tpsHit, closed: true, lastPrice: b.close };
    if (k + 1 >= ex.maxBarsInTrade) {
      close(remaining, b.close);
      return { status: 'time', rMultiple: realized / risk, tpsHit, closed: true, lastPrice: b.close };
    }
  }
  const last = bars[bars.length - 1].close;
  const openR = (realized + remaining * dir * (last - entry)) / risk;
  const status: OutcomeStatus = tpsHit === 2 ? 'tp2' : tpsHit === 1 ? 'tp1' : 'open';
  return { status, rMultiple: openR, tpsHit, closed: false, lastPrice: last };
}

/** Anything that can return closed candles for a time range (the exchange clients implement this). */
export interface CandleHistory {
  history(symbol: string, tf: Timeframe, startTime: number, endTime: number): Promise<Candle[]>;
}

/**
 * Fetch exactly the candles that follow the signal (up to the time stop) and track the outcome.
 * Asking for the most recent N candles instead would, for a signal older than N bars, evaluate the
 * trade on a window that starts long after the real entry bar.
 */
export async function fetchOutcome(
  src: CandleHistory,
  symbol: string,
  tf: Timeframe,
  sig: TrackedSignal,
  ex: ExecutionConfig,
  now: number = Date.now(),
): Promise<Outcome> {
  const startTime = sig.time + 1; // open time of the first bar after the signal bar
  const endTime = Math.min(now, startTime + (ex.maxBarsInTrade + 1) * timeframeMs(tf));
  if (endTime <= startTime) return { status: 'pending', rMultiple: 0, tpsHit: 0, closed: false };
  return trackOutcome(sig, await src.history(symbol, tf, startTime, endTime), ex);
}
