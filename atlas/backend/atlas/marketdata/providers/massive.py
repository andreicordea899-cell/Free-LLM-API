"""Massive (formerly Polygon.io) futures adapter: CME, CBOT, NYMEX, COMEX.

What the data IS depends on the user's Massive plan, as Massive documents it (massive.com/futures and
the per-endpoint "Plan Recency" tables, read 2026-12-11). The adapter labels the data accordingly and
never higher:

    plan       price   recency (Massive's words)   ATLAS kind   transport
    basic      $0      "8-hour historical"          HISTORICAL   REST polling of 1-minute bars
    starter    $29/mo  "10-minute delayed"          DELAYED      WebSocket wss://delayed.massive.com/futures, AM bars
    developer  $79/mo  "10-minute delayed"          DELAYED      same host, trades (T) + top of book (Q)
    advanced   $199/mo "Real-time" (non-pro only)   LIVE         WebSocket wss://socket.massive.com/futures, T + Q

Protocol facts used (massive.com/docs/*.md):
  * REST: base https://api.massive.com, auth header "Authorization: Bearer <key>" (or ?apiKey=);
    GET /futures/v1/aggs/{ticker}?resolution=1min&window_start.gt=<ns>&sort=window_start.asc&limit=N,
    results[]: window_start (ns), open, high, low, close, volume, transactions, session_end_date;
    GET /futures/v1/contracts?ticker.any_of=...: last_trade_date, trade_tick_size, settlement_date.
    The free plan allows 5 requests per minute: the poller asks for the FRONT contract of each root
    only, once per `poll_s` (default 60 s => 3 requests/minute for NQ, ES, GC).
  * WebSocket: server sends [{"ev":"status","status":"connected"}]; client sends
    {"action":"auth","params":KEY}, expects status "auth_success"; then
    {"action":"subscribe","params":"T.ESZ6,Q.ESZ6"}. Events arrive as JSON arrays:
    T {sym,p,s,t(ms),q(seq, increasing per ticker, not contiguous)}, Q {sym,bp,bs,ap,as,t},
    AM {sym,o,h,l,c,v,n,s(ms),e(ms)}. One concurrent connection per asset class.

STATUS: implemented against the documentation; see docs/PROVIDERS.md and the probe report for what
was actually verified against Massive's servers.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from ..models import DataKind, EventKind, ProviderEvent
from ..provider import (
    Capability,
    ContractDefinition,
    MarketDataProvider,
    ProviderConfigError,
    ProviderError,
    Subscription,
)

PLANS = {
    # plan: (kind, expected delay s, websocket url or None, websocket channels)
    "basic": (DataKind.HISTORICAL, None, None, ()),
    "starter": (DataKind.DELAYED, 600.0, "wss://delayed.massive.com/futures", ("AM",)),
    "developer": (DataKind.DELAYED, 600.0, "wss://delayed.massive.com/futures", ("T", "Q")),
    "advanced": (DataKind.LIVE, 0.0, "wss://socket.massive.com/futures", ("T", "Q")),
}
RESOLUTION = {"1s": "1sec", "1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "1hour", "4h": "4hour"}


def ns_to_dt(ns: int) -> datetime:
    return datetime.fromtimestamp(ns // 1_000_000_000, tz=UTC).replace(microsecond=(ns % 1_000_000_000) // 1000)


def ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def dec(v) -> Decimal | None:
    if v is None:
        return None
    # JSON numbers arrive as float; str() gives the shortest repr (e.g. 5850.25), exact for tick prices.
    return Decimal(str(v))


def agg_to_event(r: dict, timeframe: str, recv: datetime, provider: str = "massive") -> ProviderEvent:
    """One REST aggregate (results[] of /futures/v1/aggs) -> BAR event (ts_event = bar open)."""
    return ProviderEvent(
        provider=provider,
        kind=EventKind.BAR,
        provider_symbol=str(r.get("ticker", "")),
        ts_event=ns_to_dt(int(r["window_start"])),
        ts_recv=recv,
        open=dec(r.get("open")),
        high=dec(r.get("high")),
        low=dec(r.get("low")),
        close=dec(r.get("close")),
        volume=int(r["volume"]) if r.get("volume") is not None else None,
        size=int(r.get("transactions") or 0),
        timeframe=timeframe,
        raw={"session_end_date": r.get("session_end_date"), "window_start": r.get("window_start")},
    )


def ws_to_event(m: dict, recv: datetime, provider: str = "massive") -> ProviderEvent | None:
    """One WebSocket message -> event. None for messages ATLAS does not consume."""
    ev = m.get("ev")
    sym = str(m.get("sym", ""))
    if ev == "T":
        return ProviderEvent(
            provider=provider,
            kind=EventKind.TRADE,
            provider_symbol=sym,
            ts_event=ms_to_dt(int(m["t"])),
            ts_recv=recv,
            seq=int(m["q"]) if m.get("q") is not None else None,
            price=dec(m.get("p")),
            size=int(m["s"]) if m.get("s") is not None else None,
            raw={"ev": "T"},
        )
    if ev == "Q":
        return ProviderEvent(
            provider=provider,
            kind=EventKind.QUOTE,
            provider_symbol=sym,
            ts_event=ms_to_dt(int(m["t"])),
            ts_recv=recv,
            bid=dec(m.get("bp")),
            ask=dec(m.get("ap")),
            bid_size=int(m["bs"]) if m.get("bs") is not None else None,
            ask_size=int(m["as"]) if m.get("as") is not None else None,
            raw={"ev": "Q"},
        )
    if ev in ("AM", "A"):
        return ProviderEvent(
            provider=provider,
            kind=EventKind.BAR,
            provider_symbol=sym,
            ts_event=ms_to_dt(int(m["s"])),
            ts_recv=recv,
            open=dec(m.get("o")),
            high=dec(m.get("h")),
            low=dec(m.get("l")),
            close=dec(m.get("c")),
            volume=int(m["v"]) if m.get("v") is not None else None,
            size=int(m.get("n") or 0),
            timeframe="1m" if ev == "AM" else "1s",
            raw={"ev": ev, "e": m.get("e")},
        )
    return None


def fronts(symbols: tuple[str, ...]) -> list[str]:
    """First (front) contract of each root, in subscription order."""
    from atlas.marketdata.symbols import map_contract

    seen, out = set(), []
    for s in symbols:
        root = map_contract(s, datetime.now(UTC).date()).root
        if root not in seen:
            seen.add(root)
            out.append(s)
    return out


@dataclass
class MassiveProvider(MarketDataProvider):
    api_key: str = field(default="", repr=False)
    plan: str = "basic"
    rest_url: str = "https://api.massive.com"
    poll_s: float = 60.0
    initial_bars: int = 120
    transport: object = None  # httpx transport override (tests)
    ws_url: str | None = None  # override (tests)
    ws_proxy: object = True  # websockets proxy setting: environment proxies (tests: None)
    name: str = "massive"
    # History requests: Basic allows 5 requests/minute, so one request every 12.5 s; paid plans are
    # not request-limited by Massive (a short pause is kept). None = choose by plan.
    request_pause_s: float | None = None
    rate_limit_wait_s: float = 60.0
    max_retries: int = 3
    page_limit: int = 50000

    def __post_init__(self):
        if self.plan not in PLANS:
            raise ProviderConfigError(f"unknown Massive plan '{self.plan}'")
        kind, delay, url, channels = PLANS[self.plan]
        self.data_kind = kind
        self.expected_delay_s = delay
        self.ws_url = self.ws_url or url
        self.channels = channels
        caps = {Capability.HISTORICAL_BARS, Capability.CONTRACT_DEFINITIONS, Capability.HEARTBEATS}
        if "T" in channels:
            caps |= {Capability.TRADES, Capability.SEQUENCE_NUMBERS}
        if "Q" in channels:
            caps.add(Capability.QUOTES)
        self.capabilities = frozenset(caps)
        # REST poller: liveness = one heartbeat per poll; WebSocket: market data or status messages.
        self.heartbeat_timeout_s = self.poll_s * 3 if url is None else 60.0
        self._http = None
        self._ws = None
        self._last_ns: dict[str, int] = {}
        self._requests_made = 0
        if self.request_pause_s is None:
            self.request_pause_s = 12.5 if self.plan == "basic" else 0.2

    # -- HTTP ----------------------------------------------------------------------------------------
    def _key(self) -> str:
        if not self.api_key:
            raise ProviderConfigError("ATLAS_MASSIVE_API_KEY is not set (free key: massive.com, Futures Basic plan)")
        return self.api_key

    def _client(self):
        import httpx

        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.rest_url,
                headers={"Authorization": f"Bearer {self._key()}", "Accept": "application/json"},
                timeout=20.0,
                transport=self.transport,
            )
        return self._http

    async def _get(self, path: str, params: dict | None = None) -> dict:
        import httpx

        try:
            r = await self._client().get(path, params=params)
        except httpx.HTTPError as e:
            raise ProviderError(f"massive request failed: {type(e).__name__}") from e
        if r.status_code in (401, 403):
            raise ProviderConfigError(
                f"massive refused the request ({r.status_code}): key invalid or plan '{self.plan}' does not include it"
            )
        if r.status_code == 429:
            raise ProviderError("massive rate limit reached (429)")
        if r.status_code >= 400:
            raise ProviderError(f"massive HTTP {r.status_code}: {r.text[:200]}")
        try:
            return r.json()
        except ValueError as e:
            raise ProviderError("massive returned a non-JSON response") from e

    async def connect(self) -> None:
        self._key()
        if self.ws_url is None:
            self._client()
            return
        try:
            import websockets
        except ImportError as e:  # pragma: no cover - websockets ships with uvicorn[standard]
            raise ProviderConfigError("the websockets package is required for Massive streaming") from e
        try:
            self._ws = await websockets.connect(self.ws_url, open_timeout=15, max_size=2**22, proxy=self.ws_proxy)
            await self._expect_status({"connected"}, "connect")
            await self._ws.send(json.dumps({"action": "auth", "params": self._key()}))
            await self._expect_status({"auth_success"}, "auth")
        except (ProviderConfigError, ProviderError):
            raise
        except Exception as e:
            raise ProviderError(f"massive websocket connect failed: {type(e).__name__}: {e}") from e

    async def _expect_status(self, ok: set[str], step: str) -> None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=15)
            for m in json.loads(raw):
                if m.get("ev") != "status":
                    continue
                st = m.get("status")
                if st in ok:
                    return
                if st in ("auth_failed", "auth_timeout", "max_connections", "not_authorized"):
                    raise ProviderConfigError(f"massive {step}: {st} ({m.get('message', '')})")
        raise ProviderError(f"massive {step}: no status reply")

    # -- streaming -----------------------------------------------------------------------------------
    async def stream(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        if self.ws_url is None:
            async for ev in self._poll(sub):
                yield ev
            return
        if self._ws is None:
            raise ProviderError("not connected")
        params = ",".join(f"{ch}.{s}" for s in sub.symbols for ch in self.channels)
        await self._ws.send(json.dumps({"action": "subscribe", "params": params}))
        try:
            async for raw in self._ws:
                now = datetime.now(UTC)
                for m in json.loads(raw):
                    if m.get("ev") == "status":
                        if m.get("status") in ("auth_failed", "not_authorized"):
                            raise ProviderConfigError(f"massive: {m.get('status')} ({m.get('message', '')})")
                        yield ProviderEvent(self.name, EventKind.HEARTBEAT, "", now, now, raw=m)
                        continue
                    ev = ws_to_event(m, now, self.name)
                    if ev is not None:
                        yield ev
        except ProviderConfigError:
            raise
        except Exception as e:
            raise ProviderError(f"massive websocket closed: {type(e).__name__}") from e
        raise ProviderError("massive websocket closed by the server")

    async def _poll(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        symbols = fronts(sub.symbols)
        while True:
            for sym in symbols:
                for ev in await self._new_bars(sym):
                    yield ev
            now = datetime.now(UTC)
            yield ProviderEvent(self.name, EventKind.HEARTBEAT, "", now, now)
            await asyncio.sleep(self.poll_s)

    async def _new_bars(self, sym: str) -> list[ProviderEvent]:
        last = self._last_ns.get(sym)
        if last is None:
            params = {"resolution": "1min", "sort": "window_start.desc", "limit": self.initial_bars}
        else:
            params = {"resolution": "1min", "sort": "window_start.asc", "limit": 1000, "window_start.gt": last}
        data = await self._get(f"/futures/v1/aggs/{sym}", params)
        rows = [r for r in data.get("results") or [] if r.get("window_start") is not None]
        rows.sort(key=lambda r: int(r["window_start"]))
        if last is not None:
            rows = [r for r in rows if int(r["window_start"]) > last]
        if not rows:
            return []
        recv = datetime.now(UTC)
        self._last_ns[sym] = int(rows[-1]["window_start"])
        return [agg_to_event({"ticker": sym, **r}, "1m", recv, self.name) for r in rows]

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: S110 - best effort
                pass
            self._ws = None
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # -- history / metadata -------------------------------------------------------------------------
    async def _get_paced(self, path: str, params: dict | None) -> dict:
        """One request within the plan's rate limit: waits `request_pause_s` between requests and
        retries a 429 after `rate_limit_wait_s` (at most `max_retries` times)."""
        for attempt in range(self.max_retries + 1):
            if self._requests_made and self.request_pause_s > 0:
                await asyncio.sleep(self.request_pause_s)
            self._requests_made += 1
            try:
                return await self._get(path, params)
            except ProviderError as e:
                if "429" not in str(e) or attempt == self.max_retries:
                    raise
                await asyncio.sleep(self.rate_limit_wait_s)
        raise ProviderError("unreachable")  # pragma: no cover

    async def historical_bar_pages(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> AsyncIterator[list[ProviderEvent]]:
        """Bars of `symbol` in [start, end), oldest first, one list per response page. Massive pages
        long ranges with `next_url` (a cursor URL on the same host); every page is one request."""
        if timeframe not in RESOLUTION:
            raise ProviderConfigError(f"massive: unsupported timeframe {timeframe}")
        params: dict | None = {
            "resolution": RESOLUTION[timeframe],
            "window_start.gte": int(start.timestamp() * 1e9),
            "window_start.lt": int(end.timestamp() * 1e9),
            "sort": "window_start.asc",
            "limit": self.page_limit,
        }
        path = f"/futures/v1/aggs/{symbol}"
        end_ns = int(end.timestamp() * 1e9)
        while True:
            data = await self._get_paced(path, params)
            recv = datetime.now(UTC)
            rows = [r for r in data.get("results") or [] if r.get("window_start") is not None]
            rows = [r for r in rows if int(r["window_start"]) < end_ns]
            yield [agg_to_event({"ticker": symbol, **r}, timeframe, recv, self.name) for r in rows]
            nxt = data.get("next_url")
            if not nxt or not rows:
                return
            if not str(nxt).startswith(self.rest_url.rstrip("/") + "/"):
                raise ProviderError(f"massive next_url points to another host: {str(nxt)[:80]}")
            path, params = str(nxt), None

    async def historical_bars(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> list[ProviderEvent]:
        out: list[ProviderEvent] = []
        async for page in self.historical_bar_pages(symbol, timeframe, start, end):
            out.extend(page)
        return out

    async def contract_definitions(self, symbols: list[str]) -> list[ContractDefinition]:
        from atlas.marketdata.symbols import map_contract

        # The contracts endpoint is point-in-time: without `date` it returns one row per day.
        params = {"ticker.any_of": ",".join(symbols), "date": date.today().isoformat(), "limit": 1000}
        data = await self._get("/futures/v1/contracts", params)
        out = []
        for r in data.get("results") or []:
            sym = str(r.get("ticker", ""))
            try:
                root = map_contract(sym, date.today()).root
            except ValueError:
                continue
            ltd = r.get("last_trade_date")
            out.append(
                ContractDefinition(
                    symbol=sym,
                    root=root,
                    last_trade_date=(datetime.fromisoformat(ltd).replace(tzinfo=UTC) if ltd else None),
                    tick_size=str(dec(r["trade_tick_size"])) if r.get("trade_tick_size") is not None else None,
                    source="massive",
                )
            )
        return out

    def describe(self) -> dict:
        return {
            **super().describe(),
            "plan": self.plan,
            "transport": "rest_poll" if self.ws_url is None else "websocket",
        }
