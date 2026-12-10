export interface Candle {
  openTime: number; // ms epoch
  closeTime: number; // ms epoch (inclusive end of the bar)
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export type Side = 'LONG' | 'SHORT';

export type Timeframe = '1m' | '3m' | '5m' | '15m' | '30m' | '1h' | '2h' | '4h' | '6h' | '8h' | '12h' | '1d';

/** Derivatives context that only exists live (not in the backtest). */
export interface DerivativesContext {
  fundingRate?: number; // e.g. 0.0001 = 0.01% per 8h
  openInterestChangePct?: number; // OI change over the lookback window, in %
}

export interface ScoreItem {
  name: string;
  points: number; // signed contribution to the score
  note: string;
}

export interface Signal {
  symbol: string;
  side: Side;
  setup: 'pullback' | 'breakout';
  time: number; // close time of the trigger bar
  entry: number;
  stopLoss: number;
  takeProfits: [number, number, number];
  riskPerUnit: number; // |entry - stopLoss|
  score: number; // 0..100
  breakdown: ScoreItem[];
  atr: number;
  timeframe: Timeframe;
  htfTimeframe: Timeframe;
  sizing?: PositionSizing;
  commentary?: string;
}

export interface PositionSizing {
  equity: number;
  riskPct: number;
  riskAmount: number;
  quantity: number;
  notional: number;
  leverage: number; // suggested isolated leverage
  marginRequired: number;
  liquidationPrice: number;
  liqToStopRatio: number; // distance(entry, liq) / distance(entry, stop); must be > 1 by a margin
  warnings: string[];
}
