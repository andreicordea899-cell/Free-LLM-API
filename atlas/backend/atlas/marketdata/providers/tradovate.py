"""Tradovate / NinjaTrader Market Data API adapter (real-time CME quotes over WebSocket).

Facts used, from the official documentation (docs.ninjatrader.com, read 2026-12-11):
  * REST hosts https://demo.tradovateapi.com/v1 and https://live.tradovateapi.com/v1; market data
    WebSocket wss://md-demo.tradovateapi.com/v1/websocket and wss://md.tradovateapi.com/v1/websocket;
  * POST /auth/accesstokenrequest {name, password, appId, appVersion, cid, sec, deviceId} returns
    accessToken, mdAccessToken, expirationTime, hasMarketData, ... (errorText on failure, or a
    time penalty {"p-ticket","p-time"}); tokens last 80 minutes, GET /auth/renewaccesstoken extends
    the session (at most 2 concurrent sessions per user);
  * WebSocket frames: "o" open, "h" heartbeat, "a[...]" JSON array, "c[code,reason]" close. The
    client must send "[]" about every 2.5 s. Requests are "endpoint\\nid\\n\\nbody", e.g.
    "authorize\\n1\\n\\n<mdAccessToken>" answered by {"s":200,"i":1};
  * md/subscribeQuote {"symbol":"ESZ6"} streams {"e":"md","d":{"quotes":[{"timestamp","contractId",
    "entries":{"Bid","Offer","Trade","TotalTradeVolume",...}}]}}.

Licensing: the API needs a paid API add-on, and Tradovate's application warns that real-time market
data through the API requires the user to be registered with CME as a sub-vendor (thread
community.tradovate.com/t/request-realtime-market-data/9709). ATLAS therefore refuses to start this
adapter until the operator sets ATLAS_TRADOVATE_MD_LICENSED=true, and also refuses an account whose
token says hasMarketData=false.

Events: quotes carry top of book and the LAST trade only. A TRADE event is emitted when the session
volume (TotalTradeVolume) grows, with size = the volume increase and price = the last trade price:
volume is exact, individual prints between two updates are aggregated (flagged in raw).
STATUS: implemented against the documentation, never connected (no account).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from ..models import DataKind, EventKind, ProviderEvent
from ..provider import Capability, MarketDataProvider, ProviderConfigError, ProviderError, Subscription

HOSTS = {
    "demo": ("https://demo.tradovateapi.com/v1", "wss://md-demo.tradovateapi.com/v1/websocket"),
    "live": ("https://live.tradovateapi.com/v1", "wss://md.tradovateapi.com/v1/websocket"),
}
HEARTBEAT_S = 2.5


@dataclass(frozen=True)
class TradovateCredentials:
    username: str = ""
    password: str = field(default="", repr=False)
    cid: int | None = None
    sec: str = field(default="", repr=False)
    app_id: str = "ATLAS"
    app_version: str = "0.1"
    device_id: str = ""

    def missing(self) -> list[str]:
        out = []
        for k, env in (
            ("username", "TRADOVATE_USERNAME"),
            ("password", "TRADOVATE_PASSWORD"),
            ("cid", "TRADOVATE_CID"),
            ("sec", "TRADOVATE_SEC"),
            ("device_id", "TRADOVATE_DEVICE_ID"),
        ):
            if not getattr(self, k):
                out.append(f"ATLAS_{env}")
        return out


def parse_frame(frame: str) -> tuple[str, list]:
    """('o'|'h'|'a'|'c', payload)."""
    if not frame:
        return "", []
    t = frame[0]
    if t in ("a", "c"):
        try:
            return t, json.loads(frame[1:])
        except ValueError as e:
            raise ProviderError(f"tradovate: malformed frame {frame[:80]!r}") from e
    return t, []


def request(endpoint: str, req_id: int, body=None) -> str:
    payload = "" if body is None else (body if isinstance(body, str) else json.dumps(body))
    return f"{endpoint}\n{req_id}\n\n{payload}"


def _dec(v) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class QuoteTranslator:
    """Quote messages -> QUOTE and (volume-derived) TRADE events, per contract."""

    def __init__(self, provider: str, symbols: dict[int, str]):
        self.provider = provider
        self.symbols = symbols
        self.volume: dict[int, int] = {}

    def translate(self, q: dict, recv: datetime) -> list[ProviderEvent]:
        cid = q.get("contractId")
        sym = self.symbols.get(cid)
        if sym is None or not q.get("timestamp"):
            return []
        ts = _ts(q["timestamp"])
        e = q.get("entries") or {}
        out = []
        bid, offer = e.get("Bid") or {}, e.get("Offer") or {}
        if bid or offer:
            out.append(
                ProviderEvent(
                    self.provider,
                    EventKind.QUOTE,
                    sym,
                    ts,
                    recv,
                    bid=_dec(bid.get("price")),
                    ask=_dec(offer.get("price")),
                    bid_size=int(bid["size"]) if bid.get("size") is not None else None,
                    ask_size=int(offer["size"]) if offer.get("size") is not None else None,
                    raw={"contractId": cid},
                )
            )
        vol = (e.get("TotalTradeVolume") or {}).get("size")
        trade = e.get("Trade") or {}
        if vol is not None:
            vol = int(vol)
            prev = self.volume.get(cid)
            self.volume[cid] = vol
            # First update gives the baseline; a smaller volume is a new session: new baseline.
            if prev is not None and vol > prev and trade.get("price") is not None:
                out.append(
                    ProviderEvent(
                        self.provider,
                        EventKind.TRADE,
                        sym,
                        ts,
                        recv,
                        price=_dec(trade["price"]),
                        size=vol - prev,
                        raw={"contractId": cid, "aggregated": True, "session_volume": vol},
                    )
                )
        return out


@dataclass
class TradovateProvider(MarketDataProvider):
    creds: TradovateCredentials = field(default_factory=TradovateCredentials)
    env: str = "demo"
    md_licensed: bool = False
    transport: object = None  # httpx transport override (tests)
    rest_url: str | None = None
    md_url: str | None = None
    ws_proxy: object = True  # websockets proxy setting (tests: None)
    name: str = "tradovate"

    def __post_init__(self):
        if self.env not in HOSTS:
            raise ProviderConfigError(f"unknown Tradovate environment '{self.env}'")
        rest, md = HOSTS[self.env]
        self.rest_url = self.rest_url or rest
        self.md_url = self.md_url or md
        self.data_kind = DataKind.LIVE  # only ever started with the operator's licensing confirmation
        self.expected_delay_s = 0.0
        self.capabilities = frozenset({Capability.TRADES, Capability.QUOTES, Capability.HEARTBEATS})
        self.heartbeat_timeout_s = 15.0
        self._token: dict | None = None
        self._ws = None
        self._next_id = 1

    # -- auth -----------------------------------------------------------------------------------------
    def _http(self):
        import httpx

        return httpx.AsyncClient(base_url=self.rest_url, timeout=20.0, transport=self.transport)

    async def _auth(self) -> dict:
        missing = self.creds.missing()
        if missing:
            raise ProviderConfigError(f"Tradovate credentials missing: {', '.join(missing)}")
        body = {
            "name": self.creds.username,
            "password": self.creds.password,
            "appId": self.creds.app_id,
            "appVersion": self.creds.app_version,
            "cid": self.creds.cid,
            "sec": self.creds.sec,
            "deviceId": self.creds.device_id,
        }
        async with self._http() as c:
            try:
                r = await c.post("/auth/accesstokenrequest", json=body)
            except Exception as e:
                raise ProviderError(f"tradovate auth request failed: {type(e).__name__}") from e
        if r.status_code == 429:
            raise ProviderError("tradovate rate limit (429)")
        if r.status_code >= 400:
            raise ProviderError(f"tradovate auth HTTP {r.status_code}")
        d = r.json()
        if "p-ticket" in d:
            raise ProviderError(f"tradovate time penalty: retry after {d.get('p-time')} s")
        if d.get("errorText"):
            raise ProviderConfigError(f"tradovate refused the login: {d['errorText']}")
        if not d.get("accessToken") or not d.get("mdAccessToken"):
            raise ProviderConfigError("tradovate returned no access token")
        if d.get("hasMarketData") is False:
            raise ProviderConfigError("tradovate account has no market data entitlement (hasMarketData=false)")
        return d

    async def _renew_if_needed(self) -> None:
        exp = self._token and self._token.get("expirationTime")
        if not exp or _ts(exp) - datetime.now(UTC) > timedelta(minutes=15):
            return
        async with self._http() as c:
            try:
                r = await c.get(
                    "/auth/renewaccesstoken", headers={"Authorization": f"Bearer {self._token['accessToken']}"}
                )
                d = r.json() if r.status_code == 200 else {}
            except Exception:
                d = {}
        if d.get("accessToken"):
            self._token = {**self._token, **{k: v for k, v in d.items() if v}}
        else:
            self._token = None  # next connect logs in again

    async def _contract_ids(self, symbols: tuple[str, ...]) -> dict[int, str]:
        out = {}
        async with self._http() as c:
            for sym in symbols:
                try:
                    r = await c.get(
                        "/contract/find",
                        params={"name": sym},
                        headers={"Authorization": f"Bearer {self._token['accessToken']}"},
                    )
                except Exception as e:
                    raise ProviderError(f"tradovate contract lookup failed: {type(e).__name__}") from e
                if r.status_code != 200 or not isinstance(r.json(), dict) or "id" not in r.json():
                    raise ProviderConfigError(f"tradovate does not know contract {sym}")
                out[int(r.json()["id"])] = sym
        return out

    # -- connection -----------------------------------------------------------------------------------
    async def connect(self) -> None:
        if not self.md_licensed:
            raise ProviderConfigError(
                "Tradovate real-time data through the API requires CME licensing (sub-vendor registration). "
                "Set ATLAS_TRADOVATE_MD_LICENSED=true only once that is in place."
            )
        if self._token is None:
            self._token = await self._auth()
        else:
            await self._renew_if_needed()
            if self._token is None:
                self._token = await self._auth()
        import websockets

        try:
            self._ws = await websockets.connect(self.md_url, open_timeout=15, proxy=self.ws_proxy)
            t, _ = parse_frame(await asyncio.wait_for(self._ws.recv(), timeout=15))
            if t != "o":
                raise ProviderError(f"tradovate: expected open frame, got {t!r}")
            ok = await self._call("authorize", self._token["mdAccessToken"])
            if ok.get("s") != 200:
                self._token = None
                raise ProviderConfigError(f"tradovate market data authorization failed: {ok}")
        except (ProviderError, ProviderConfigError):
            raise
        except Exception as e:
            raise ProviderError(f"tradovate websocket connect failed: {type(e).__name__}: {e}") from e

    async def _call(self, endpoint: str, body=None, wait_s: float = 15.0) -> dict:
        rid = self._next_id
        self._next_id += 1
        await self._ws.send(request(endpoint, rid, body))
        deadline = asyncio.get_running_loop().time() + wait_s
        while asyncio.get_running_loop().time() < deadline:
            t, payload = parse_frame(await asyncio.wait_for(self._ws.recv(), timeout=wait_s))
            if t == "c":
                raise ProviderError(f"tradovate closed the connection: {payload}")
            for m in payload if t == "a" else []:
                if isinstance(m, dict) and m.get("i") == rid:
                    return m
        raise ProviderError(f"tradovate: no response to {endpoint}")

    async def stream(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        if self._ws is None:
            raise ProviderError("not connected")
        ids = await self._contract_ids(sub.symbols)
        tr = QuoteTranslator(self.name, ids)
        for sym in sub.symbols:
            r = await self._call("md/subscribeQuote", {"symbol": sym})
            if r.get("s") != 200:
                raise ProviderConfigError(f"tradovate refused the quote subscription for {sym}: {r.get('d')}")

        async def beat():
            while True:
                await asyncio.sleep(HEARTBEAT_S)
                await self._ws.send("[]")

        hb = asyncio.create_task(beat())
        try:
            async for frame in self._ws:
                now = datetime.now(UTC)
                t, payload = parse_frame(frame)
                if t == "h":
                    yield ProviderEvent(self.name, EventKind.HEARTBEAT, "", now, now)
                elif t == "c":
                    raise ProviderError(f"tradovate closed the connection: {payload}")
                elif t == "a":
                    for m in payload:
                        if isinstance(m, dict) and m.get("e") == "md":
                            for q in (m.get("d") or {}).get("quotes") or []:
                                for ev in tr.translate(q, now):
                                    yield ev
                exp = self._token.get("expirationTime") if self._token else None
                if exp and _ts(exp) - now < timedelta(minutes=15):
                    raise ProviderError("tradovate token renewal due: reconnecting")
        except (ProviderError, ProviderConfigError):
            raise
        except Exception as e:
            raise ProviderError(f"tradovate websocket closed: {type(e).__name__}") from e
        finally:
            hb.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await hb
        raise ProviderError("tradovate websocket closed by the server")

    async def close(self) -> None:
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        self._ws = None

    def describe(self) -> dict:
        return {**super().describe(), "environment": self.env, "md_licensed_confirmed": self.md_licensed}
