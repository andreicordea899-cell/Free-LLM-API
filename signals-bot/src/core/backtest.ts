import { computeFeatures, lastClosedIndex, WARMUP_BARS } from './features.js';
import type { ExecutionConfig, RiskConfig, StrategyConfig } from './settings.js';
import { evaluate } from './strategy.js';
import type { Candle, Side, Timeframe } from './types.js';

export interface Trade {
  symbol: string;
  side: Side;
  setup: 'pullback' | 'breakout';
  score: number;
  entryTime: number;
  exitTime: number;
  entry: number;
  stop: number;
  rMultiple: number; // net of fees, in units of initial risk
  pnl: number; // account currency, sized with riskPct of equity at entry
  exitReason: 'tp3' | 'stop' | 'breakeven' | 'time' | 'end';
  tpsHit: number;
  bars: number;
}

export interface BacktestStats {
  trades: number;
  wins: number;
  winRate: number;
  avgR: number; // expectancy per trade, in R
  profitFactor: number;
  totalR: number;
  maxDrawdownPct: number;
  startEquity: number;
  endEquity: number;
  returnPct: number;
  avgBars: number;
  longs: number;
  shorts: number;
}

export interface BacktestResult {
  trades: Trade[];
  stats: BacktestStats;
  equityCurve: { time: number; equity: number }[];
}

export interface BacktestInput {
  symbol: string;
  ltf: Candle[];
  htf: Candle[];
  timeframe: Timeframe;
  htfTimeframe: Timeframe;
  strategy: StrategyConfig;
  risk: RiskConfig;
  execution: ExecutionConfig;
}

interface OpenPosition {
  side: Side;
  setup: 'pullback' | 'breakout';
  score: number;
  entryTime: number;
  entryIndex: number;
  entry: number;
  initialStop: number;
  stop: number;
  riskPerUnit: number;
  tps: [number, number, number];
  qty: number; // initial quantity
  remaining: number; // fraction of qty still open (1, 2/3, 1/3)
  tpsHit: number;
  realized: number; // realized PnL in price*qty units, net of fees
  equityAtEntry: number;
}

/**
 * Bar-by-bar simulation with no look-ahead:
 *  - a signal is computed on the CLOSE of bar i using only closed bars;
 *  - entry is at the OPEN of bar i+1 (plus slippage), levels re-anchored to the fill;
 *  - inside a bar the stop is checked before targets (pessimistic);
 *  - 1/3 closes at each TP; after TP1 the stop moves to breakeven (+fees);
 *  - every fill pays taker fee + slippage.
 */
export function runBacktest(inp: BacktestInput): BacktestResult {
  const { ltf, htf, execution: ex, risk } = inp;
  const f = computeFeatures(ltf);
  const h = computeFeatures(htf);
  const trades: Trade[] = [];
  let equity = risk.equity;
  const curve: { time: number; equity: number }[] = [];
  let pos: OpenPosition | null = null;
  let cooldownUntil = -1;

  const fillPrice = (price: number, side: Side, opening: boolean) => {
    // Buying pays up, selling gets less.
    const buying = (side === 'LONG') === opening;
    return buying ? price * (1 + ex.slippage) : price * (1 - ex.slippage);
  };

  const closePart = (p: OpenPosition, fraction: number, price: number) => {
    const qty = p.qty * fraction;
    const px = fillPrice(price, p.side, false);
    const dir = p.side === 'LONG' ? 1 : -1;
    p.realized += dir * (px - p.entry) * qty - ex.takerFee * px * qty;
    p.remaining -= fraction;
  };

  const finish = (p: OpenPosition, i: number, reason: Trade['exitReason']) => {
    const riskCash = p.riskPerUnit * p.qty;
    const r = p.realized / riskCash;
    // Scale PnL to the account: the trade was sized to risk riskPct of equity at entry.
    const pnl = r * ((p.equityAtEntry * risk.riskPct) / 100);
    equity += pnl;
    trades.push({
      symbol: inp.symbol,
      side: p.side,
      setup: p.setup,
      score: p.score,
      entryTime: p.entryTime,
      exitTime: ltf[i].closeTime,
      entry: p.entry,
      stop: p.initialStop,
      rMultiple: r,
      pnl,
      exitReason: reason,
      tpsHit: p.tpsHit,
      bars: i - p.entryIndex + 1,
    });
    curve.push({ time: ltf[i].closeTime, equity });
    cooldownUntil = i + ex.cooldownBars;
  };

  const start = Math.max(WARMUP_BARS, 1);
  for (let i = start; i < ltf.length; i++) {
    const bar = ltf[i];

    // 1) Manage the open position on this bar.
    if (pos) {
      const p = pos;
      const dir = p.side === 'LONG' ? 1 : -1;
      const adverse = p.side === 'LONG' ? bar.low : bar.high;
      const favorable = p.side === 'LONG' ? bar.high : bar.low;
      let done = false;

      if (dir * (adverse - p.stop) <= 0) {
        // Gap through the stop fills at the open.
        const px = dir * (bar.open - p.stop) < 0 ? bar.open : p.stop;
        const reason = p.tpsHit > 0 ? 'breakeven' : 'stop';
        closePart(p, p.remaining, px);
        finish(p, i, reason);
        done = true;
      } else {
        while (p.tpsHit < 3 && dir * (favorable - p.tps[p.tpsHit]) >= 0) {
          const isLast = p.tpsHit === 2;
          closePart(p, isLast ? p.remaining : 1 / 3, p.tps[p.tpsHit]);
          p.tpsHit++;
          if (p.tpsHit === 1 && ex.moveStopToBreakevenAfterTp1) {
            // Breakeven including round-trip fees on the remainder.
            p.stop = p.entry * (1 + dir * 2 * (ex.takerFee + ex.slippage));
          }
        }
        if (p.tpsHit === 3) {
          finish(p, i, 'tp3');
          done = true;
        } else if (i - p.entryIndex + 1 >= ex.maxBarsInTrade) {
          closePart(p, p.remaining, bar.close);
          finish(p, i, 'time');
          done = true;
        }
      }
      if (done) pos = null;
    }

    // 2) Look for a new signal on this bar's close; enter next bar's open.
    if (!pos && i > cooldownUntil && i + 1 < ltf.length) {
      const j = lastClosedIndex(htf, bar.closeTime);
      if (j < 0) continue;
      const { signal } = evaluate({
        symbol: inp.symbol,
        ltf: f,
        i,
        htf: h,
        j,
        timeframe: inp.timeframe,
        htfTimeframe: inp.htfTimeframe,
        cfg: inp.strategy,
      });
      if (signal) {
        const next = ltf[i + 1];
        const dir = signal.side === 'LONG' ? 1 : -1;
        const entry = fillPrice(next.open, signal.side, true);
        // Skip if the open already gapped past the stop or the first target.
        if (dir * (next.open - signal.stopLoss) <= 0 || dir * (next.open - signal.takeProfits[0]) >= 0) continue;
        const shift = entry - signal.entry;
        const riskPerUnit = signal.riskPerUnit;
        const riskCash = (equity * risk.riskPct) / 100;
        const qty = riskCash / riskPerUnit;
        pos = {
          side: signal.side,
          setup: signal.setup,
          score: signal.score,
          entryTime: next.openTime,
          entryIndex: i + 1,
          entry,
          initialStop: signal.stopLoss + shift,
          stop: signal.stopLoss + shift,
          riskPerUnit,
          tps: signal.takeProfits.map((t) => t + shift) as [number, number, number],
          qty,
          remaining: 1,
          tpsHit: 0,
          realized: -ex.takerFee * entry * qty,
          equityAtEntry: equity,
        };
      }
    }
  }
  if (pos) {
    const last = ltf.length - 1;
    closePart(pos, pos.remaining, ltf[last].close);
    finish(pos, last, 'end');
  }
  return { trades, stats: computeStats(trades, risk.equity, curve), equityCurve: curve };
}

export function computeStats(trades: Trade[], startEquity: number, curve: { equity: number }[]): BacktestStats {
  const wins = trades.filter((t) => t.rMultiple > 0);
  const grossWin = wins.reduce((s, t) => s + t.rMultiple, 0);
  const grossLoss = -trades.filter((t) => t.rMultiple <= 0).reduce((s, t) => s + t.rMultiple, 0);
  const totalR = trades.reduce((s, t) => s + t.rMultiple, 0);
  let peak = startEquity;
  let maxDd = 0;
  for (const p of curve) {
    peak = Math.max(peak, p.equity);
    maxDd = Math.max(maxDd, (peak - p.equity) / peak);
  }
  const endEquity = curve.length ? curve[curve.length - 1].equity : startEquity;
  return {
    trades: trades.length,
    wins: wins.length,
    winRate: trades.length ? wins.length / trades.length : 0,
    avgR: trades.length ? totalR / trades.length : 0,
    profitFactor: grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? Infinity : 0,
    totalR,
    maxDrawdownPct: maxDd * 100,
    startEquity,
    endEquity,
    returnPct: ((endEquity - startEquity) / startEquity) * 100,
    avgBars: trades.length ? trades.reduce((s, t) => s + t.bars, 0) / trades.length : 0,
    longs: trades.filter((t) => t.side === 'LONG').length,
    shorts: trades.filter((t) => t.side === 'SHORT').length,
  };
}

/** Combine per-symbol trades into one portfolio-level stats view (sequential by exit time). */
export function aggregate(results: BacktestResult[], startEquity: number, riskPct: number): BacktestStats {
  const all = results.flatMap((r) => r.trades).sort((a, b) => a.exitTime - b.exitTime);
  let eq = startEquity;
  const curve = all.map((t) => {
    eq += t.rMultiple * ((eq * riskPct) / 100);
    return { equity: eq };
  });
  return computeStats(all, startEquity, curve);
}
