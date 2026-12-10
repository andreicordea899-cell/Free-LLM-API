import type { Timeframe } from './types.js';

export interface StrategyConfig {
  /** Minimum confluence score (0..100) to emit a signal. */
  minScore: number;
  /** Stop distance bounds, in ATRs of the trigger timeframe. */
  minStopAtr: number;
  maxStopAtr: number;
  /** Lookback for the swing low/high used as structural stop. */
  swingLookback: number;
  /** Take-profit targets as R multiples. */
  tpR: [number, number, number];
  /** Allowed ATR% of price (volatility regime). Outside => heavy penalty. */
  minAtrPct: number;
  maxAtrPct: number;
  /** Max distance from EMA21 (in ATRs) before a setup counts as chasing. */
  maxExtensionAtr: number;
  /** Funding rate above which longs are considered crowded (mirrored for shorts). */
  crowdedFunding: number;
}

export interface RiskConfig {
  equity: number;
  riskPct: number; // % of equity risked per trade
  maxLeverage: number;
  /** Max share of equity a single trade may lock as isolated margin. */
  maxMarginFraction: number;
  /** Maintenance margin rate used for the liquidation estimate. */
  maintenanceMarginRate: number;
  /** Liquidation must be at least this many stop-distances away from entry. */
  minLiqToStop: number;
}

export interface ExecutionConfig {
  takerFee: number; // fraction, 0.0005 = 0.05%
  slippage: number; // fraction per fill
  maxBarsInTrade: number; // time stop
  cooldownBars: number; // bars to wait on a symbol after an exit
  moveStopToBreakevenAfterTp1: boolean;
}

export type ExchangeId = 'binance' | 'bybit';

export interface AppSettings {
  exchange: ExchangeId;
  timeframe: Timeframe;
  htfTimeframe: Timeframe;
  /** Explicit watchlist; empty => top-N by 24h volume. */
  symbols: string[];
  topN: number;
  autoScan: boolean;
  notifications: boolean;
  strategy: StrategyConfig;
  risk: RiskConfig;
  execution: ExecutionConfig;
}

export const DEFAULT_STRATEGY: StrategyConfig = {
  minScore: 70,
  minStopAtr: 1.0,
  maxStopAtr: 3.0,
  swingLookback: 10,
  tpR: [1, 2, 3],
  minAtrPct: 0.15,
  maxAtrPct: 6,
  maxExtensionAtr: 2.5,
  crowdedFunding: 0.0005,
};

export const DEFAULT_RISK: RiskConfig = {
  equity: 1000,
  riskPct: 1,
  maxLeverage: 10,
  maxMarginFraction: 0.3,
  maintenanceMarginRate: 0.005,
  minLiqToStop: 2,
};

export const DEFAULT_EXECUTION: ExecutionConfig = {
  takerFee: 0.0005,
  slippage: 0.0002,
  maxBarsInTrade: 48,
  cooldownBars: 6,
  moveStopToBreakevenAfterTp1: true,
};

export const DEFAULT_SETTINGS: AppSettings = {
  exchange: 'binance',
  timeframe: '1h',
  htfTimeframe: '4h',
  symbols: [],
  topN: 25,
  autoScan: true,
  notifications: true,
  strategy: DEFAULT_STRATEGY,
  risk: DEFAULT_RISK,
  execution: DEFAULT_EXECUTION,
};

const TF_MS: Record<Timeframe, number> = {
  '1m': 60_000,
  '3m': 180_000,
  '5m': 300_000,
  '15m': 900_000,
  '30m': 1_800_000,
  '1h': 3_600_000,
  '2h': 7_200_000,
  '4h': 14_400_000,
  '6h': 21_600_000,
  '8h': 28_800_000,
  '12h': 43_200_000,
  '1d': 86_400_000,
};

export const TIMEFRAMES = Object.keys(TF_MS) as Timeframe[];

export function timeframeMs(tf: Timeframe): number {
  return TF_MS[tf];
}

export function isTimeframe(v: string): v is Timeframe {
  return v in TF_MS;
}

/** Validates settings and returns a list of human-readable problems (empty = ok). */
export function validateSettings(s: AppSettings): string[] {
  const errors: string[] = [];
  if (timeframeMs(s.htfTimeframe) <= timeframeMs(s.timeframe)) {
    errors.push('Timeframe-ul mare (HTF) trebuie să fie mai mare decât cel de semnal.');
  }
  if (!(s.risk.riskPct > 0 && s.risk.riskPct <= 5)) errors.push('Riscul pe trade trebuie să fie între 0 și 5%.');
  if (!(s.risk.equity > 0)) errors.push('Capitalul trebuie să fie pozitiv.');
  if (!(s.risk.maxLeverage >= 1 && s.risk.maxLeverage <= 125)) errors.push('Levierul maxim trebuie să fie între 1 și 125.');
  if (!(s.strategy.minScore >= 0 && s.strategy.minScore <= 100)) errors.push('Scorul minim trebuie să fie între 0 și 100.');
  if (!(s.topN >= 1 && s.topN <= 100)) errors.push('Top N trebuie să fie între 1 și 100.');
  return errors;
}

/** Deep-merge stored (possibly older/partial) settings over the defaults. */
export function mergeSettings(stored: unknown): AppSettings {
  const s = (stored && typeof stored === 'object' ? stored : {}) as Partial<AppSettings>;
  return {
    ...DEFAULT_SETTINGS,
    ...s,
    symbols: Array.isArray(s.symbols) ? s.symbols : [],
    strategy: { ...DEFAULT_STRATEGY, ...(s.strategy ?? {}) },
    risk: { ...DEFAULT_RISK, ...(s.risk ?? {}) },
    execution: { ...DEFAULT_EXECUTION, ...(s.execution ?? {}) },
  };
}
