import { timeframeMs, type ExchangeId } from './settings.js';
import type { Candle, DerivativesContext, Timeframe } from './types.js';

/** Public market data only — no API keys, no order placement. */
export interface MarketInfo {
  symbol: string;
  tickSize: number;
  lastPrice: number;
  quoteVolume24h: number;
  change24hPct: number;
}

export interface Exchange {
  id: ExchangeId;
  /** USDT-margined perpetuals that are trading, sorted by 24h quote volume (desc). */
  markets(): Promise<MarketInfo[]>;
  /** Most recent CLOSED candles, oldest first. */
  recentCandles(symbol: string, tf: Timeframe, limit: number): Promise<Candle[]>;
  /** Closed candles in [startTime, endTime], oldest first (paginated). */
  history(symbol: string, tf: Timeframe, startTime: number, endTime: number, onProgress?: (pct: number) => void): Promise<Candle[]>;
  derivatives(symbol: string): Promise<DerivativesContext>;
}

type FetchLike = (url: string) => Promise<{ ok: boolean; status: number; json(): Promise<unknown> }>;

const EXCLUDED_BASES = new Set(['USDC', 'FDUSD', 'TUSD', 'BUSD', 'DAI', 'USDP', 'EUR', 'USDE']);

async function getJson<T>(fetcher: FetchLike, url: string, attempt = 0): Promise<T> {
  const res = await fetcher(url);
  if (res.status === 429 || res.status === 418 || res.status >= 500) {
    if (attempt < 3) {
      await new Promise((r) => setTimeout(r, 1000 * 2 ** attempt));
      return getJson<T>(fetcher, url, attempt + 1);
    }
  }
  if (!res.ok) {
    const hint = res.status === 451 || res.status === 403 ? ' (exchange-ul blochează regiunea ta — încearcă alt exchange)' : '';
    throw new Error(`HTTP ${res.status} pentru ${new URL(url).pathname}${hint}`);
  }
  return (await res.json()) as T;
}

const closedOnly = (candles: Candle[], now: number) => candles.filter((c) => c.closeTime < now);

/* ------------------------------ Binance USDT-M ------------------------------ */

export function binance(fetcher: FetchLike = (u) => fetch(u), base = 'https://fapi.binance.com'): Exchange {
  const parse = (rows: unknown[][]): Candle[] =>
    rows.map((r) => ({
      openTime: Number(r[0]),
      open: Number(r[1]),
      high: Number(r[2]),
      low: Number(r[3]),
      close: Number(r[4]),
      volume: Number(r[5]),
      closeTime: Number(r[6]),
    }));
  return {
    id: 'binance',
    async markets() {
      type Info = { symbols: { symbol: string; baseAsset: string; quoteAsset: string; contractType: string; status: string; filters: { filterType: string; tickSize?: string }[] }[] };
      type Tick = { symbol: string; quoteVolume: string; lastPrice: string; priceChangePercent: string };
      const [info, ticks] = await Promise.all([
        getJson<Info>(fetcher, `${base}/fapi/v1/exchangeInfo`),
        getJson<Tick[]>(fetcher, `${base}/fapi/v1/ticker/24hr`),
      ]);
      const byTick = new Map(ticks.map((t) => [t.symbol, t]));
      return info.symbols
        .filter((s) => s.contractType === 'PERPETUAL' && s.status === 'TRADING' && s.quoteAsset === 'USDT' && !EXCLUDED_BASES.has(s.baseAsset))
        .flatMap((s) => {
          const t = byTick.get(s.symbol);
          if (!t) return [];
          const tick = Number(s.filters.find((f) => f.filterType === 'PRICE_FILTER')?.tickSize ?? 0);
          return [{ symbol: s.symbol, tickSize: tick, lastPrice: Number(t.lastPrice), quoteVolume24h: Number(t.quoteVolume), change24hPct: Number(t.priceChangePercent) }];
        })
        .sort((a, b) => b.quoteVolume24h - a.quoteVolume24h);
    },
    async recentCandles(symbol, tf, limit) {
      const rows = await getJson<unknown[][]>(fetcher, `${base}/fapi/v1/klines?symbol=${symbol}&interval=${tf}&limit=${Math.min(limit + 1, 1500)}`);
      return closedOnly(parse(rows), Date.now()).slice(-limit);
    },
    async history(symbol, tf, startTime, endTime, onProgress) {
      const out: Candle[] = [];
      const step = timeframeMs(tf);
      let cursor = startTime;
      while (cursor < endTime) {
        const rows = await getJson<unknown[][]>(fetcher, `${base}/fapi/v1/klines?symbol=${symbol}&interval=${tf}&limit=1500&startTime=${cursor}&endTime=${endTime}`);
        const batch = parse(rows);
        if (!batch.length) break;
        out.push(...batch);
        cursor = batch[batch.length - 1].openTime + step;
        onProgress?.(Math.min(1, (cursor - startTime) / (endTime - startTime)));
        if (batch.length < 1500) break;
      }
      return closedOnly(dedupe(out), Date.now());
    },
    async derivatives(symbol) {
      const ctx: DerivativesContext = {};
      try {
        const p = await getJson<{ lastFundingRate: string }>(fetcher, `${base}/fapi/v1/premiumIndex?symbol=${symbol}`);
        ctx.fundingRate = Number(p.lastFundingRate);
      } catch { /* optional */ }
      try {
        const oi = await getJson<{ sumOpenInterest: string }[]>(fetcher, `${base}/futures/data/openInterestHist?symbol=${symbol}&period=1h&limit=25`);
        if (oi.length >= 2) {
          const first = Number(oi[0].sumOpenInterest);
          const last = Number(oi[oi.length - 1].sumOpenInterest);
          if (first > 0) ctx.openInterestChangePct = ((last - first) / first) * 100;
        }
      } catch { /* optional */ }
      return ctx;
    },
  };
}

/* ------------------------------- Bybit linear ------------------------------- */

const BYBIT_INTERVAL: Partial<Record<Timeframe, string>> = {
  '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30', '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720', '1d': 'D',
};

export function bybit(fetcher: FetchLike = (u) => fetch(u), base = 'https://api.bybit.com'): Exchange {
  const interval = (tf: Timeframe) => {
    const v = BYBIT_INTERVAL[tf];
    if (!v) throw new Error(`Bybit nu suportă timeframe-ul ${tf}`);
    return v;
  };
  type Resp<T> = { retCode: number; retMsg: string; result: { list: T[]; nextPageCursor?: string } };
  const call = async <T>(path: string) => {
    const r = await getJson<Resp<T>>(fetcher, `${base}${path}`);
    if (r.retCode !== 0) throw new Error(`Bybit: ${r.retMsg}`);
    return r.result;
  };
  const parse = (rows: string[][], tf: Timeframe): Candle[] =>
    rows
      .map((r) => ({
        openTime: Number(r[0]),
        open: Number(r[1]),
        high: Number(r[2]),
        low: Number(r[3]),
        close: Number(r[4]),
        volume: Number(r[5]),
        closeTime: Number(r[0]) + timeframeMs(tf) - 1,
      }))
      .sort((a, b) => a.openTime - b.openTime);
  return {
    id: 'bybit',
    async markets() {
      type Inst = { symbol: string; baseCoin: string; quoteCoin: string; contractType: string; status: string; priceFilter: { tickSize: string } };
      type Tick = { symbol: string; turnover24h: string; lastPrice: string; price24hPcnt: string };
      const [inst, ticks] = await Promise.all([
        call<Inst>('/v5/market/instruments-info?category=linear&limit=1000'),
        call<Tick>('/v5/market/tickers?category=linear'),
      ]);
      const byTick = new Map(ticks.list.map((t) => [t.symbol, t]));
      return inst.list
        .filter((s) => s.contractType === 'LinearPerpetual' && s.status === 'Trading' && s.quoteCoin === 'USDT' && !EXCLUDED_BASES.has(s.baseCoin))
        .flatMap((s) => {
          const t = byTick.get(s.symbol);
          if (!t) return [];
          return [{ symbol: s.symbol, tickSize: Number(s.priceFilter.tickSize), lastPrice: Number(t.lastPrice), quoteVolume24h: Number(t.turnover24h), change24hPct: Number(t.price24hPcnt) * 100 }];
        })
        .sort((a, b) => b.quoteVolume24h - a.quoteVolume24h);
    },
    async recentCandles(symbol, tf, limit) {
      const r = await call<string[]>(`/v5/market/kline?category=linear&symbol=${symbol}&interval=${interval(tf)}&limit=${Math.min(limit + 1, 1000)}`);
      return closedOnly(parse(r.list, tf), Date.now()).slice(-limit);
    },
    async history(symbol, tf, startTime, endTime, onProgress) {
      const out: Candle[] = [];
      const step = timeframeMs(tf);
      let cursor = startTime;
      while (cursor < endTime) {
        const batchEnd = Math.min(endTime, cursor + step * 1000 - 1);
        const r = await call<string[]>(`/v5/market/kline?category=linear&symbol=${symbol}&interval=${interval(tf)}&limit=1000&start=${cursor}&end=${batchEnd}`);
        out.push(...parse(r.list, tf));
        cursor = batchEnd + 1;
        onProgress?.(Math.min(1, (cursor - startTime) / (endTime - startTime)));
      }
      return closedOnly(dedupe(out), Date.now());
    },
    async derivatives(symbol) {
      const ctx: DerivativesContext = {};
      try {
        const t = await call<{ fundingRate: string }>(`/v5/market/tickers?category=linear&symbol=${symbol}`);
        if (t.list[0]) ctx.fundingRate = Number(t.list[0].fundingRate);
      } catch { /* optional */ }
      try {
        const oi = await call<{ openInterest: string }>(`/v5/market/open-interest?category=linear&symbol=${symbol}&intervalTime=1h&limit=25`);
        const list = [...oi.list].reverse(); // API returns newest first
        if (list.length >= 2) {
          const first = Number(list[0].openInterest);
          const last = Number(list[list.length - 1].openInterest);
          if (first > 0) ctx.openInterestChangePct = ((last - first) / first) * 100;
        }
      } catch { /* optional */ }
      return ctx;
    },
  };
}

function dedupe(candles: Candle[]): Candle[] {
  const seen = new Set<number>();
  return candles
    .sort((a, b) => a.openTime - b.openTime)
    .filter((c) => (seen.has(c.openTime) ? false : (seen.add(c.openTime), true)));
}

export function createExchange(id: ExchangeId): Exchange {
  return id === 'bybit' ? bybit() : binance();
}
