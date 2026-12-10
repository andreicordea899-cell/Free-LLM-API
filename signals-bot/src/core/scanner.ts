import type { Exchange, MarketInfo } from './exchange.js';
import { computeFeatures, lastClosedIndex, WARMUP_BARS } from './features.js';
import { sizePosition } from './risk.js';
import type { AppSettings } from './settings.js';
import { evaluate } from './strategy.js';
import type { ScoreItem, Side, Signal } from './types.js';

export interface WatchItem {
  symbol: string;
  side: Side;
  score: number;
  reason?: string;
  breakdown: ScoreItem[];
  lastPrice: number;
  change24hPct: number;
}

export interface ScanResult {
  time: number;
  signals: (Signal & { tickSize: number })[];
  watch: WatchItem[];
  errors: { symbol: string; message: string }[];
  scanned: number;
}

async function mapLimit<T, R>(items: T[], limit: number, fn: (item: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) {
      const idx = next++;
      out[idx] = await fn(items[idx]);
    }
  });
  await Promise.all(workers);
  return out;
}

export async function pickUniverse(ex: Exchange, settings: AppSettings): Promise<MarketInfo[]> {
  const markets = await ex.markets();
  if (settings.symbols.length) {
    const wanted = new Set(settings.symbols.map((s) => s.toUpperCase()));
    return markets.filter((m) => wanted.has(m.symbol));
  }
  return markets.slice(0, settings.topN);
}

export async function scan(ex: Exchange, settings: AppSettings, onProgress?: (done: number, total: number) => void): Promise<ScanResult> {
  const universe = await pickUniverse(ex, settings);
  const result: ScanResult = { time: Date.now(), signals: [], watch: [], errors: [], scanned: universe.length };
  let done = 0;
  await mapLimit(universe, 4, async (m) => {
    try {
      const [ltfC, htfC] = await Promise.all([
        ex.recentCandles(m.symbol, settings.timeframe, WARMUP_BARS + 280),
        ex.recentCandles(m.symbol, settings.htfTimeframe, WARMUP_BARS + 80),
      ]);
      if (ltfC.length < WARMUP_BARS || htfC.length < WARMUP_BARS) throw new Error('Istoric insuficient (monedă listată recent)');
      const ltf = computeFeatures(ltfC);
      const htf = computeFeatures(htfC);
      const i = ltfC.length - 1;
      const j = lastClosedIndex(htfC, ltfC[i].closeTime);
      const base = { symbol: m.symbol, ltf, i, htf, j, timeframe: settings.timeframe, htfTimeframe: settings.htfTimeframe, cfg: settings.strategy };
      let ev = evaluate(base);
      // Only spend extra requests on derivatives data for near-threshold candidates.
      if (ev.candidate && !ev.candidate.reason && ev.candidate.score >= settings.strategy.minScore - 10) {
        const deriv = await ex.derivatives(m.symbol);
        ev = evaluate({ ...base, deriv });
      }
      if (ev.signal) {
        const s = ev.signal;
        s.sizing = sizePosition(s.side, s.entry, s.stopLoss, settings.risk, settings.execution.takerFee);
        result.signals.push({ ...s, tickSize: m.tickSize });
      } else if (ev.candidate) {
        result.watch.push({
          symbol: m.symbol,
          side: ev.candidate.side,
          score: ev.candidate.score,
          reason: ev.candidate.reason,
          breakdown: ev.candidate.breakdown,
          lastPrice: m.lastPrice,
          change24hPct: m.change24hPct,
        });
      }
    } catch (e) {
      result.errors.push({ symbol: m.symbol, message: e instanceof Error ? e.message : String(e) });
    } finally {
      onProgress?.(++done, universe.length);
    }
  });
  result.signals.sort((a, b) => b.score - a.score);
  result.watch.sort((a, b) => b.score - a.score);
  return result;
}

/** Round to the instrument tick and format without float noise. */
export function formatPrice(price: number, tickSize: number): string {
  if (!(tickSize > 0)) return price.toPrecision(6);
  let decimals = 0;
  while (decimals < 12 && Math.abs(Math.round(tickSize * 10 ** decimals) - tickSize * 10 ** decimals) > 1e-9) decimals++;
  return (Math.round(price / tickSize) * tickSize).toFixed(decimals);
}
