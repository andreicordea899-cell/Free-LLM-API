"""Protocol tests for the Massive, Tradovate and IBKR adapters.

These run the adapters against LOCAL stand-ins that speak each provider's documented protocol
(messages shaped like the samples in the providers' documentation). They prove the adapters'
protocol handling and labelling logic; they are NOT a connection to the provider and never mark an
adapter as verified (see docs/PROVIDERS.md and the probe report for real connection status).
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import websockets

from atlas.marketdata.models import DataKind, EventKind
from atlas.marketdata.provider import ProviderConfigError, ProviderError, Subscription
from atlas.marketdata.providers.ibkr import IbkrProvider, kind_from_types
from atlas.marketdata.providers.massive import MassiveProvider, agg_to_event, ws_to_event
from atlas.marketdata.providers.tradovate import (
    QuoteTranslator,
    TradovateCredentials,
    TradovateProvider,
    parse_frame,
    request,
)

NS = 1_000_000_000


# --- Massive: plans ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "plan, kind, delay, ws",
    [
        ("basic", DataKind.HISTORICAL, None, None),
        ("starter", DataKind.DELAYED, 600.0, "wss://delayed.massive.com/futures"),
        ("developer", DataKind.DELAYED, 600.0, "wss://delayed.massive.com/futures"),
        ("advanced", DataKind.LIVE, 0.0, "wss://socket.massive.com/futures"),
    ],
)
def test_massive_plan_decides_the_label(plan, kind, delay, ws):
    p = MassiveProvider(api_key="k", plan=plan)
    assert p.data_kind == kind and p.expected_delay_s == delay and p.ws_url == ws


def test_massive_free_plan_is_never_live_or_delayed():
    p = MassiveProvider(api_key="k", plan="basic")
    assert p.data_kind == DataKind.HISTORICAL and p.describe()["transport"] == "rest_poll"


# --- Massive: REST poller ----------------------------------------------------------------------------------------
def _aggs(start_ns: int, n: int, ticker="ESZ6"):
    tick = 0.1 if ticker.startswith("GC") else 0.25  # prices on each contract's tick grid
    return [
        {
            "close": round(6000.0 + (i + 1) * tick, 2),
            "dollar_volume": 1.0,
            "high": round(6000.0 + (i + 3) * tick, 2),
            "low": round(6000.0 + (i - 1) * tick, 2),
            "open": round(6000.0 + i * tick, 2),
            "session_end_date": "2026-12-08",
            "ticker": ticker,
            "transactions": 10 + i,
            "volume": 100 + i,
            "window_start": start_ns + i * 60 * NS,
        }
        for i in range(n)
    ]


def massive_transport(log: list, status=200, rows=None):
    def handler(req: httpx.Request) -> httpx.Response:
        log.append(req)
        if status != 200:
            return httpx.Response(status, json={"status": "ERROR"})
        return httpx.Response(200, json={"status": "OK", "results": rows if rows is not None else []})

    return httpx.MockTransport(handler)


def test_massive_rest_poll_emits_bars_once_and_sends_auth_header():
    start = int(datetime(2026, 12, 8, 7, 0, tzinfo=UTC).timestamp()) * NS
    log: list = []
    rows = _aggs(start, 3)
    p = MassiveProvider(api_key="secret-key", plan="basic", transport=massive_transport(log, rows=rows))

    async def go():
        await p.connect()
        first = await p._new_bars("ESZ6")
        again = await p._new_bars("ESZ6")  # server returns the same rows: nothing re-emitted
        await p.close()
        return first, again

    first, again = asyncio.run(go())
    assert [e.kind for e in first] == [EventKind.BAR] * 3 and again == []
    assert str(first[0].open) == "6000.0" and first[0].volume == 100 and first[0].timeframe == "1m"
    assert first[0].ts_event == datetime(2026, 12, 8, 7, 0, tzinfo=UTC)
    assert log[0].headers["Authorization"] == "Bearer secret-key"
    assert log[0].url.path == "/futures/v1/aggs/ESZ6" and log[0].url.params["resolution"] == "1min"
    assert log[1].url.params["window_start.gt"] == str(start + 2 * 60 * NS)


@pytest.mark.parametrize("status, exc", [(401, ProviderConfigError), (403, ProviderConfigError), (429, ProviderError)])
def test_massive_rest_errors(status, exc):
    p = MassiveProvider(api_key="k", plan="basic", transport=massive_transport([], status=status))
    with pytest.raises(exc):
        asyncio.run(p._new_bars("ESZ6"))


def test_massive_without_key_is_a_configuration_error():
    with pytest.raises(ProviderConfigError, match="ATLAS_MASSIVE_API_KEY"):
        asyncio.run(MassiveProvider(api_key="", plan="basic").connect())


def test_massive_poller_requests_front_contracts_only():
    log: list = []
    p = MassiveProvider(api_key="k", plan="basic", poll_s=15, transport=massive_transport(log, rows=[]))

    async def go():
        await p.connect()
        agen = p.stream(Subscription(("ESZ6", "ESH7", "NQZ6", "NQH7", "GCG7", "GCJ7")))
        hb = await agen.__anext__()
        await agen.aclose()
        return hb

    hb = asyncio.run(go())
    assert hb.kind == EventKind.HEARTBEAT
    assert [r.url.path.rsplit("/", 1)[1] for r in log] == ["ESZ6", "NQZ6", "GCG7"]  # 3 requests per poll


def test_massive_message_translation():
    recv = datetime.now(UTC)
    t = ws_to_event({"ev": "T", "sym": "ESZ6", "p": 6000.25, "s": 2, "t": 1765206000000, "q": 42}, recv)
    assert t.kind == EventKind.TRADE and str(t.price) == "6000.25" and t.seq == 42 and t.size == 2
    q = ws_to_event({"ev": "Q", "sym": "ESZ6", "bp": 6000.0, "bs": 5, "ap": 6000.25, "as": 7, "t": 1765206000000}, recv)
    assert q.kind == EventKind.QUOTE and str(q.ask) == "6000.25" and q.ask_size == 7
    am = ws_to_event(
        {
            "ev": "AM",
            "sym": "ESZ6",
            "o": 6000,
            "h": 6001,
            "l": 5999.5,
            "c": 6000.5,
            "v": 91,
            "n": 10,
            "s": 0,
            "e": 60000,
        },
        recv,
    )
    assert am.kind == EventKind.BAR and am.timeframe == "1m" and am.volume == 91
    assert ws_to_event({"ev": "status", "status": "success"}, recv) is None
    bar = agg_to_event(_aggs(0, 1)[0], "1m", recv)
    assert bar.kind == EventKind.BAR and bar.size == 10


# --- Massive: WebSocket protocol ---------------------------------------------------------------------------------
async def _massive_server(good_key: str, received: list):
    async def handler(ws):
        await ws.send(json.dumps([{"ev": "status", "status": "connected", "message": "Connected Successfully"}]))
        auth = json.loads(await ws.recv())
        received.append(auth)
        if auth.get("params") != good_key:
            await ws.send(json.dumps([{"ev": "status", "status": "auth_failed", "message": "authentication failed"}]))
            return
        await ws.send(json.dumps([{"ev": "status", "status": "auth_success", "message": "authenticated"}]))
        sub = json.loads(await ws.recv())
        received.append(sub)
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        await ws.send(
            json.dumps(
                [
                    {"ev": "T", "sym": "ESZ6", "p": 6000.25, "s": 1, "t": now_ms, "q": 1},
                    {"ev": "Q", "sym": "ESZ6", "bp": 6000.0, "bs": 3, "ap": 6000.25, "as": 4, "t": now_ms},
                ]
            )
        )
        await ws.close()

    return await websockets.serve(handler, "127.0.0.1", 0)


def test_massive_websocket_auth_subscribe_and_events():
    received: list = []

    async def go():
        server = await _massive_server("good", received)
        port = server.sockets[0].getsockname()[1]
        p = MassiveProvider(api_key="good", plan="developer", ws_url=f"ws://127.0.0.1:{port}", ws_proxy=None)
        await p.connect()
        events = []
        with pytest.raises(ProviderError):  # the server closes: a disconnect, to be retried
            async for ev in p.stream(Subscription(("ESZ6",))):
                events.append(ev)
        await p.close()
        server.close()
        return events

    events = asyncio.run(go())
    assert received[0] == {"action": "auth", "params": "good"}
    assert received[1] == {"action": "subscribe", "params": "T.ESZ6,Q.ESZ6"}
    assert [e.kind for e in events] == [EventKind.TRADE, EventKind.QUOTE]


def test_massive_websocket_bad_key_is_not_retried():
    async def go():
        server = await _massive_server("good", [])
        port = server.sockets[0].getsockname()[1]
        p = MassiveProvider(api_key="bad", plan="developer", ws_url=f"ws://127.0.0.1:{port}", ws_proxy=None)
        try:
            await p.connect()
        finally:
            await p.close()
            server.close()

    with pytest.raises(ProviderConfigError, match="auth_failed"):
        asyncio.run(go())


# --- Tradovate -----------------------------------------------------------------------------------------------------
CREDS = TradovateCredentials("user", "pw", 8, "sec", "ATLAS", "0.1", "device-1")


def test_tradovate_frames_and_requests():
    assert parse_frame("o") == ("o", [])
    assert parse_frame("h") == ("h", [])
    assert parse_frame('a[{"s":200,"i":1}]') == ("a", [{"s": 200, "i": 1}])
    assert parse_frame('c[1000,"bye"]') == ("c", [1000, "bye"])
    assert request("authorize", 1, "TOKEN") == "authorize\n1\n\nTOKEN"
    assert request("md/subscribeQuote", 2, {"symbol": "ESZ6"}) == 'md/subscribeQuote\n2\n\n{"symbol": "ESZ6"}'


def test_tradovate_quote_translation_derives_trades_from_volume():
    tr = QuoteTranslator("tradovate", {123: "ESZ6"})
    recv = datetime.now(UTC)
    q = {
        "timestamp": "2026-12-08T15:00:00.000Z",
        "contractId": 123,
        "entries": {
            "Bid": {"price": 6000.0, "size": 12},
            "Offer": {"price": 6000.25, "size": 8},
            "Trade": {"price": 6000.25, "size": 3},
            "TotalTradeVolume": {"size": 841200},
        },
    }
    first = tr.translate(q, recv)
    assert [e.kind for e in first] == [EventKind.QUOTE]  # first volume = baseline, no trade invented
    q2 = {**q, "entries": {**q["entries"], "TotalTradeVolume": {"size": 841205}}}
    second = tr.translate(q2, recv)
    trade = [e for e in second if e.kind == EventKind.TRADE][0]
    assert trade.size == 5 and str(trade.price) == "6000.25" and trade.raw["aggregated"] is True
    assert tr.translate({**q, "contractId": 999}, recv) == []  # unknown contract ignored


def test_tradovate_refuses_without_licensing_confirmation():
    p = TradovateProvider(creds=CREDS, md_licensed=False)
    with pytest.raises(ProviderConfigError, match="sub-vendor"):
        asyncio.run(p.connect())


def test_tradovate_missing_credentials():
    p = TradovateProvider(creds=TradovateCredentials(), md_licensed=True)
    with pytest.raises(ProviderConfigError, match="ATLAS_TRADOVATE_USERNAME"):
        asyncio.run(p.connect())


def _tv_rest(auth_body: dict, log: list):
    def handler(req: httpx.Request) -> httpx.Response:
        log.append(req)
        if req.url.path.endswith("/auth/accesstokenrequest"):
            return httpx.Response(200, json=auth_body)
        if req.url.path.endswith("/contract/find"):
            return httpx.Response(200, json={"id": 123, "name": req.url.params["name"]})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


TOKEN = {
    "accessToken": "AT",
    "mdAccessToken": "MDT",
    "expirationTime": (datetime.now(UTC) + timedelta(minutes=80)).isoformat().replace("+00:00", "Z"),
    "userStatus": "Active",
    "hasLive": True,
    "hasMarketData": True,
}


@pytest.mark.parametrize(
    "body, exc, match",
    [
        ({"errorText": "Incorrect username or password"}, ProviderConfigError, "Incorrect"),
        ({"p-ticket": "x", "p-time": 15}, ProviderError, "penalty"),
        ({**TOKEN, "hasMarketData": False}, ProviderConfigError, "hasMarketData"),
    ],
)
def test_tradovate_auth_failures(body, exc, match):
    p = TradovateProvider(creds=CREDS, md_licensed=True, transport=_tv_rest(body, []))
    with pytest.raises(exc, match=match):
        asyncio.run(p.connect())


def test_tradovate_websocket_protocol():
    seen: list = []

    async def handler(ws):
        await ws.send("o")
        msg = await ws.recv()
        seen.append(msg)
        rid = int(msg.split("\n")[1])
        await ws.send("a" + json.dumps([{"s": 200, "i": rid}]))
        sub = await ws.recv()
        seen.append(sub)
        await ws.send("a" + json.dumps([{"s": 200, "i": int(sub.split("\n")[1]), "d": {}}]))
        ts = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        for vol in (1000, 1004):
            quote = {
                "timestamp": ts,
                "contractId": 123,
                "entries": {
                    "Bid": {"price": 6000.0, "size": 5},
                    "Offer": {"price": 6000.25, "size": 6},
                    "Trade": {"price": 6000.25, "size": 1},
                    "TotalTradeVolume": {"size": vol},
                },
            }
            await ws.send("a" + json.dumps([{"e": "md", "d": {"quotes": [quote]}}]))
        await ws.send("h")
        try:  # the client must keep sending "[]" heartbeats
            seen.append(await asyncio.wait_for(ws.recv(), timeout=4))
        except TimeoutError:
            seen.append(None)
        await ws.send('c[1000,"done"]')

    async def go():
        server = await websockets.serve(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        log: list = []
        p = TradovateProvider(
            creds=CREDS,
            md_licensed=True,
            transport=_tv_rest(TOKEN, log),
            md_url=f"ws://127.0.0.1:{port}",
            ws_proxy=None,
        )
        await p.connect()
        events = []
        with pytest.raises(ProviderError, match="closed"):
            async for ev in p.stream(Subscription(("ESZ6",))):
                events.append(ev)
        await p.close()
        server.close()
        return events, log

    events, log = asyncio.run(go())
    assert seen[0] == "authorize\n1\n\nMDT"
    assert seen[1].startswith("md/subscribeQuote\n2\n\n") and '"ESZ6"' in seen[1]
    assert seen[2] == "[]"
    kinds = [e.kind for e in events]
    assert kinds.count(EventKind.QUOTE) == 2 and kinds.count(EventKind.TRADE) == 1 and EventKind.HEARTBEAT in kinds
    assert [e for e in events if e.kind == EventKind.TRADE][0].size == 4
    auth_req = json.loads(log[0].content)
    assert auth_req["name"] == "user" and auth_req["cid"] == 8 and auth_req["deviceId"] == "device-1"


# --- IBKR ------------------------------------------------------------------------------------------------------------
class _Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, h):
        self.handlers.append(h)
        return self

    def __isub__(self, h):
        self.handlers.remove(h)
        return self

    def emit(self, *a):
        for h in list(self.handlers):
            h(*a)


class _Ticker:
    def __init__(self, mdt):
        self.marketDataType = mdt
        self.bid = self.ask = float("nan")
        self.bidSize = self.askSize = float("nan")
        self.time = None
        self.tickByTicks = []


class _Tick:
    def __init__(self, time, price, size):
        self.time, self.price, self.size, self.exchange = time, price, size, "CME"


class FakeIB:
    """Stand-in for ib_async.IB with the calls the adapter makes. Market data types per contract
    are what IBKR would report (1 live, 3 delayed)."""

    def __init__(self, types: dict[str, int], connect_error: Exception | None = None, errors=()):
        self.types = types
        self.connect_error = connect_error
        self.errors = list(errors)
        self.errorEvent = _Event()
        self.pendingTickersEvent = _Event()
        self.requested_type = None
        self.tickers: dict[str, _Ticker] = {}
        self.tbt: list[str] = []
        self.connected = False

    async def connectAsync(self, host, port, clientId, timeout, readonly):  # noqa: N802, ASYNC109 - ib_async API
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    def reqMarketDataType(self, t):  # noqa: N802
        self.requested_type = t

    async def qualifyContractsAsync(self, *cs):  # noqa: N802
        return list(cs)

    def reqMktData(self, c, *a):  # noqa: N802
        t = _Ticker(self.types[c["localSymbol"]])
        self.tickers[c["localSymbol"]] = t
        for code, msg in self.errors:
            self.errorEvent.emit(1, code, msg)
        return t

    def reqTickByTickData(self, c, kind, n, ignore):  # noqa: N802
        self.tbt.append(c["localSymbol"])

    def isConnected(self):  # noqa: N802
        return self.connected

    def disconnect(self):
        self.connected = False

    def push(self, sym, bid=None, ask=None, ticks=(), mdt=None):
        t = self.tickers[sym]
        if mdt is not None:
            t.marketDataType = mdt
        if bid is not None:
            t.bid, t.ask, t.bidSize, t.askSize = bid, ask, 5.0, 6.0
            t.time = datetime.now(UTC)
        t.tickByTicks = list(ticks)
        self.pendingTickersEvent.emit({t})
        t.tickByTicks = []  # ib_async clears tick-by-tick data at the end of each cycle


@pytest.mark.parametrize(
    "types, kind",
    [
        ({"ESZ6": 1, "NQZ6": 1}, DataKind.LIVE),
        ({"ESZ6": 2, "NQZ6": 1}, DataKind.LIVE),
        ({"ESZ6": 1, "NQZ6": 3}, DataKind.DELAYED),
        ({"ESZ6": 4, "NQZ6": 3}, DataKind.DELAYED),
        ({"ESZ6": 1, "NQZ6": None}, DataKind.DELAYED),  # no answer: never assumed live
    ],
)
def test_ibkr_kind_is_what_ibkr_reports(types, kind):
    assert kind_from_types(types)[0] == kind


def _ibkr(fake):
    return IbkrProvider(ib_factory=lambda: fake, type_wait_s=0.5)


def test_ibkr_delayed_account_streams_quotes_only():
    fake = FakeIB({"ESZ6": 3})
    p = _ibkr(fake)

    async def go():
        await p.connect()
        assert p.data_kind == DataKind.DELAYED  # nothing confirmed yet
        await p.prepare(Subscription(("ESZ6",)))
        agen = p.stream(Subscription(("ESZ6",)))
        fake.push("ESZ6", bid=6000.0, ask=6000.25, ticks=[_Tick(datetime.now(UTC), 6000.25, 2)])
        ev = await agen.__anext__()
        await agen.aclose()
        await p.close()
        return ev

    ev = asyncio.run(go())
    assert fake.requested_type == 3 and p.data_kind == DataKind.DELAYED and p.expected_delay_s == 600.0
    assert ev.kind == EventKind.QUOTE and str(ev.bid) == "6000.0"
    assert fake.tbt == []  # no tick-by-tick request without live data


def test_ibkr_live_account_streams_tick_by_tick_trades():
    fake = FakeIB({"ESZ6": 1})
    p = _ibkr(fake)

    async def go():
        await p.connect()
        await p.prepare(Subscription(("ESZ6",)))
        kind = p.data_kind
        agen = p.stream(Subscription(("ESZ6",)))
        ts = datetime.now(UTC)
        fake.push("ESZ6", bid=6000.0, ask=6000.25, ticks=[_Tick(ts, 6000.25, 2), _Tick(ts, 6000.5, 1)])
        evs = [await agen.__anext__() for _ in range(3)]
        await agen.aclose()
        await p.close()
        return kind, evs

    kind, evs = asyncio.run(go())
    assert kind == DataKind.LIVE and p.expected_delay_s == 0.0 and fake.tbt == ["ESZ6"]
    assert [e.kind for e in evs] == [EventKind.QUOTE, EventKind.TRADE, EventKind.TRADE]
    assert [e.size for e in evs[1:]] == [2, 1]


def test_ibkr_type_change_forces_relabel():
    fake = FakeIB({"ESZ6": 1})
    p = _ibkr(fake)

    async def go():
        await p.connect()
        await p.prepare(Subscription(("ESZ6",)))
        agen = p.stream(Subscription(("ESZ6",)))
        fake.push("ESZ6", bid=6000.0, ask=6000.25, mdt=3)  # IBKR switched this request to delayed
        try:
            await agen.__anext__()
        finally:
            await p.close()

    with pytest.raises(ProviderError, match="changed"):
        asyncio.run(go())


def test_ibkr_no_gateway_is_a_retryable_error():
    p = _ibkr(FakeIB({"ESZ6": 1}, connect_error=ConnectionRefusedError()))
    with pytest.raises(ProviderError, match="TWS"):
        asyncio.run(p.connect())


def test_ibkr_no_permission_is_a_configuration_error():
    fake = FakeIB({"ESZ6": None}, errors=[(354, "Requested market data is not subscribed.")])
    p = _ibkr(fake)

    async def go():
        await p.connect()
        await p.prepare(Subscription(("ESZ6",)))

    with pytest.raises(ProviderConfigError, match="354"):
        asyncio.run(go())


def test_ib_async_exposes_the_calls_the_adapter_uses():
    ib_async = pytest.importorskip("ib_async")
    ib = ib_async.IB()
    for name in (
        "connectAsync",
        "reqMarketDataType",
        "qualifyContractsAsync",
        "reqMktData",
        "reqTickByTickData",
        "pendingTickersEvent",
        "errorEvent",
        "isConnected",
        "disconnect",
    ):
        assert hasattr(ib, name), name
    t = ib_async.Ticker()
    for name in ("marketDataType", "bid", "ask", "bidSize", "askSize", "time", "tickByTicks"):
        assert hasattr(t, name), name


# --- verification status is per plan, never inferred from mocked tests ------------------------


def test_massive_verified_only_for_the_plan_with_real_proof():
    from pathlib import Path

    from atlas.marketdata.providers.registry import describe_known
    from tests.conftest import make_settings

    basic = describe_known("massive", make_settings(massive_plan="basic"))
    assert basic["verified"] is True and basic["status"] == "verified"
    # The proof file the claim rests on is part of the repository.
    assert (Path(__file__).parents[3] / basic["proof"]).is_file()
    for plan in ("starter", "developer", "advanced"):
        info = describe_known("massive", make_settings(massive_plan=plan))
        assert info["verified"] is False and info["status"] == "implemented_unverified"
        assert info["verified_plans"] == ["basic"]
    for name in ("ibkr", "tradovate", "databento"):
        assert describe_known(name, make_settings())["verified"] is False
