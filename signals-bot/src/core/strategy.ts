import type { Features } from './features.js';
import type { StrategyConfig } from './settings.js';
import type { DerivativesContext, ScoreItem, Side, Signal, Timeframe } from './types.js';

export interface EvaluateInput {
  symbol: string;
  ltf: Features; // trigger timeframe
  i: number; // index of the CLOSED trigger bar
  htf: Features; // higher timeframe (trend filter)
  j: number; // index of the last CLOSED htf bar at ltf bar i's close
  timeframe: Timeframe;
  htfTimeframe: Timeframe;
  cfg: StrategyConfig;
  deriv?: DerivativesContext;
}

export interface Evaluation {
  signal: Signal | null;
  /** Best candidate even if below threshold, for the "watchlist" view. */
  candidate: { side: Side; score: number; breakdown: ScoreItem[]; reason?: string } | null;
}

const finite = (...xs: number[]) => xs.every((x) => Number.isFinite(x));

/**
 * Multi-timeframe confluence:
 *  1. Higher-timeframe trend is a hard gate (price & EMA50 vs EMA200).
 *  2. A trigger-timeframe setup is required: a pullback-and-reclaim of EMA21,
 *     or a volume-backed Donchian breakout (bonus if out of a volatility squeeze).
 *  3. Momentum, volume, extension, volatility regime and (live) funding/OI
 *     add or subtract points. Max score is 100.
 * Stops are structural (swing) clamped to [minStopAtr, maxStopAtr] ATRs;
 * targets are fixed R multiples.
 */
export function evaluate(input: EvaluateInput): Evaluation {
  const long = evaluateSide('LONG', input);
  const short = evaluateSide('SHORT', input);
  const best = [long, short].filter((x): x is SideEval => x !== null).sort((a, b) => b.score - a.score)[0];
  if (!best) return { signal: null, candidate: null };
  const candidate = { side: best.side, score: best.score, breakdown: best.breakdown, reason: best.reject };
  if (best.reject || best.score < input.cfg.minScore) return { signal: null, candidate };
  return { signal: buildSignal(best, input), candidate };
}

interface SideEval {
  side: Side;
  setup: 'pullback' | 'breakout' | null;
  score: number;
  breakdown: ScoreItem[];
  reject?: string;
}

function evaluateSide(side: Side, inp: EvaluateInput): SideEval | null {
  const { ltf: f, i, htf: h, j, cfg, deriv } = inp;
  if (i < 1 || j < 5) return null;
  const dir = side === 'LONG' ? 1 : -1;
  const close = f.close[i];
  const atr = f.atr[i];
  if (!finite(close, atr, f.ema21[i], f.ema50[i], f.ema200[i], f.rsi[i], f.macdHist[i], f.macdHist[i - 1], f.adx[i])) return null;
  if (!finite(h.close[j], h.ema50[j], h.ema200[j], h.adx[j], h.ema50[j - 5])) return null;

  const items: ScoreItem[] = [];
  const add = (name: string, points: number, note: string) => items.push({ name, points, note });

  // 1) HTF trend gate
  const htfTrend = dir * (h.close[j] - h.ema200[j]) > 0 && dir * (h.ema50[j] - h.ema200[j]) > 0;
  if (!htfTrend) return null; // only trade with the higher-timeframe trend
  add('Trend HTF', 20, `${inp.htfTimeframe}: preț și EMA50 ${side === 'LONG' ? 'peste' : 'sub'} EMA200`);
  if (h.adx[j] >= 25) add('Forță trend HTF', 15, `ADX ${h.adx[j].toFixed(1)} ≥ 25`);
  else if (h.adx[j] >= 20) add('Forță trend HTF', 10, `ADX ${h.adx[j].toFixed(1)} ≥ 20`);
  else add('Forță trend HTF', 0, `ADX ${h.adx[j].toFixed(1)} slab`);
  if (dir * (h.ema50[j] - h.ema50[j - 5]) > 0) add('Pantă EMA50 HTF', 5, 'EMA50 în direcția trendului');

  // 2) LTF alignment
  const aligned = dir * (close - f.ema50[i]) > 0 && dir * (f.ema21[i] - f.ema50[i]) > 0;
  if (aligned) add('Aliniere LTF', 10, `${inp.timeframe}: EMA21/EMA50 aliniate`);
  else if (dir * (f.ema21[i] - f.ema50[i]) < 0) add('Aliniere LTF', -10, 'EMA21 contra trendului');

  // 3) Setups
  let setup: SideEval['setup'] = null;
  // Pullback & reclaim: recent bars tagged EMA21 zone, this bar closes back beyond it with a body in our direction.
  const look = 3;
  let tagged = false;
  for (let k = Math.max(0, i - look + 1); k <= i; k++) {
    const extreme = side === 'LONG' ? f.low[k] : f.high[k];
    if (dir * (extreme - (f.ema21[k] + dir * 0.2 * f.atr[k])) <= 0) tagged = true;
  }
  const reclaim = dir * (close - f.ema21[i]) > 0 && dir * (close - f.open[i]) > 0 && dir * (close - f.ema50[i]) > 0;
  const rsiOk = side === 'LONG' ? f.rsi[i] >= 40 && f.rsi[i] <= 65 : f.rsi[i] >= 35 && f.rsi[i] <= 60;
  if (tagged && reclaim && rsiOk) {
    setup = 'pullback';
    add('Setup: pullback', 25, 'Retragere în zona EMA21 și reluare cu lumânare în direcția trendului');
    const mid = Math.abs(f.rsi[i] - 50);
    if (mid <= 7) add('RSI resetat', 5, `RSI ${f.rsi[i].toFixed(1)} în zona neutră`);
  }
  // Breakout with volume
  const level = side === 'LONG' ? f.donUpper[i] : f.donLower[i];
  if (!setup && finite(level, f.volZ[i]) && dir * (close - level) > 0 && f.volZ[i] >= 1.5 && f.adx[i] > f.adx[i - 1]) {
    setup = 'breakout';
    add('Setup: breakout', 25, `Închidere peste extrema de 20 bare cu volum z=${f.volZ[i].toFixed(1)}`);
    let squeeze = false;
    for (let k = Math.max(0, i - 10); k < i; k++) if (f.bbWidthRank[k] <= 0.3) squeeze = true;
    if (squeeze) add('Ieșire din squeeze', 5, 'Bollinger comprimat în ultimele 10 bare');
  }
  if (!setup) return { side, setup, score: clampScore(items), breakdown: items, reject: 'Niciun setup activ' };

  // 4) Momentum
  const hist = dir * f.macdHist[i];
  const histPrev = dir * f.macdHist[i - 1];
  if (hist > 0 && hist > histPrev) add('Momentum MACD', 10, 'Histogramă pozitivă și în creștere');
  else if (hist > 0) add('Momentum MACD', 5, 'Histogramă pozitivă');
  else if (hist < histPrev) add('Momentum MACD', -10, 'Histogramă contra și în scădere');

  if (side === 'LONG' && f.rsi[i] > 75) add('RSI supra-extins', -15, `RSI ${f.rsi[i].toFixed(1)}`);
  if (side === 'SHORT' && f.rsi[i] < 25) add('RSI supra-extins', -15, `RSI ${f.rsi[i].toFixed(1)}`);

  if (setup === 'pullback' && finite(f.volZ[i]) && f.volZ[i] >= 1) add('Volum', 5, `Volum peste medie (z=${f.volZ[i].toFixed(1)})`);

  // 5) Risk filters
  const ext = Math.abs(close - f.ema21[i]) / atr;
  if (ext > cfg.maxExtensionAtr) add('Extensie', -15, `${ext.toFixed(1)} ATR de EMA21 — intrare întârziată`);
  const atrPct = (atr / close) * 100;
  if (atrPct < cfg.minAtrPct || atrPct > cfg.maxAtrPct) add('Regim volatilitate', -20, `ATR ${atrPct.toFixed(2)}% în afara intervalului`);

  // 6) Derivatives (live only)
  if (deriv?.fundingRate !== undefined) {
    const fr = dir * deriv.fundingRate;
    if (fr > cfg.crowdedFunding) add('Funding', -10, `Funding ${(deriv.fundingRate * 100).toFixed(3)}% — poziție aglomerată`);
    else if (fr < 0) add('Funding', 5, `Funding ${(deriv.fundingRate * 100).toFixed(3)}% în favoarea noastră`);
  }
  if (deriv?.openInterestChangePct !== undefined && deriv.openInterestChangePct >= 3) {
    add('Open interest', 0, `OI +${deriv.openInterestChangePct.toFixed(1)}% (bani noi intră)`);
  }

  return { side, setup, score: clampScore(items), breakdown: items };
}

function clampScore(items: ScoreItem[]): number {
  const s = items.reduce((acc, x) => acc + x.points, 0);
  return Math.max(0, Math.min(100, Math.round(s)));
}

function buildSignal(ev: SideEval, inp: EvaluateInput): Signal {
  const { ltf: f, i, cfg } = inp;
  const entry = f.close[i];
  const atr = f.atr[i];
  const dir = ev.side === 'LONG' ? 1 : -1;
  const from = Math.max(0, i - cfg.swingLookback + 1);
  let swing = ev.side === 'LONG' ? Infinity : -Infinity;
  for (let k = from; k <= i; k++) swing = ev.side === 'LONG' ? Math.min(swing, f.low[k]) : Math.max(swing, f.high[k]);
  const structural = Math.abs(entry - swing) + 0.2 * atr;
  const dist = Math.min(cfg.maxStopAtr * atr, Math.max(cfg.minStopAtr * atr, structural));
  const stopLoss = entry - dir * dist;
  const tps = cfg.tpR.map((r) => entry + dir * r * dist) as [number, number, number];
  return {
    symbol: inp.symbol,
    side: ev.side,
    setup: ev.setup!,
    time: f.candles[i].closeTime,
    entry,
    stopLoss,
    takeProfits: tps,
    riskPerUnit: dist,
    score: ev.score,
    breakdown: ev.breakdown,
    atr,
    timeframe: inp.timeframe,
    htfTimeframe: inp.htfTimeframe,
  };
}
