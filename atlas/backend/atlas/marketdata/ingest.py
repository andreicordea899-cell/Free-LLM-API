"""Historical ingestion and maintenance commands.

    python -m atlas.marketdata.ingest file --path data.csv [--kind historical|delayed|simulated]
    python -m atlas.marketdata.ingest provider --symbols ESH7,NQH7 --start 2026-12-01T00:00:00+00:00 --end ...
    python -m atlas.marketdata.ingest continuous --root ES --timeframe 1m --provider file --method back_adjusted
    python -m atlas.marketdata.ingest sessions --start 2026-12-01 --end 2027-03-31
    python -m atlas.marketdata.ingest reconcile --symbols ESH7,NQH7,GCG7

Every command prints a JSON report. Imported data keeps its declared kind (never LIVE).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import text

from atlas.core.config import Settings, get_settings
from atlas.core.logging import configure_logging
from atlas.db.session import Database
from atlas.domain.instruments import INSTRUMENTS

from .continuous import build_continuous
from .models import Bar, DataKind, QualityEvent, QualityIssue, Severity
from .pipeline import MarketDataPipeline
from .provider import MarketDataProvider
from .providers.file import FileProvider
from .providers.registry import create_provider
from .repository import MarketDataWriter


def _report(p: MarketDataPipeline, w: MarketDataWriter) -> dict:
    issues = {k.split(":", 1)[1]: v for k, v in p.stats.items() if k.startswith("issue:")}
    return {
        "provider": p.provider.name,
        "data_kind": p.data_kind.value,
        "received": p.stats["received"],
        "accepted": p.stats["accepted"],
        "rejected": p.stats["rejected"],
        "bars": p.stats["bars"],
        "issues": dict(sorted(issues.items())),
        "written": w.written,
        "unwritten_buffer": w.size(),
        "write_error": w.last_error if w.size() else None,
    }


async def import_file(
    db: Database,
    path: Path,
    kind: DataKind = DataKind.HISTORICAL,
    roots: list[str] | None = None,
    timeframe: str = "1m",
) -> dict:
    provider = FileProvider(path=path, declared_kind=kind)
    writer = MarketDataWriter(db.sessionmaker, provider.name)
    p = MarketDataPipeline(provider, roots or list(INSTRUMENTS), writer, bar_timeframe=timeframe, housekeeping_s=0.5)
    await p.run(max_connections=1)
    return _report(p, writer)


async def import_provider_history(
    db: Database,
    provider: MarketDataProvider,
    symbols: list[str],
    start: datetime,
    end: datetime,
    roots: list[str] | None = None,
    timeframe: str = "1m",
) -> dict:
    writer = MarketDataWriter(db.sessionmaker, provider.name)
    kind = DataKind.SIMULATED if provider.data_kind == DataKind.SIMULATED else DataKind.HISTORICAL
    p = MarketDataPipeline(provider, roots or list(INSTRUMENTS), writer, bar_timeframe=timeframe, data_kind=kind)
    for sym in symbols:
        events = await provider.historical_trades(sym, start, end)
        for ev in sorted(events, key=lambda e: (e.ts_event, e.seq or 0)):
            await p.process(ev)
    for b in p.candles.flush_all():
        writer.add_bar(b)
        p.stats["bars"] += 1
    await writer.flush()
    return _report(p, writer)


async def build_continuous_series(
    db: Database,
    root: str,
    timeframe: str,
    provider: str,
    method: str,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict:
    q = """SELECT * FROM market_bars WHERE root = :root AND timeframe = :tf AND provider = :provider
           AND series = 'contract' AND (CAST(:start AS timestamptz) IS NULL OR ts >= :start)
           AND (CAST(:end AS timestamptz) IS NULL OR ts < :end) ORDER BY ts"""
    async with db.sessionmaker() as s:
        rows = (
            (
                await s.execute(
                    text(q), {"root": root, "tf": timeframe, "provider": provider, "start": start, "end": end}
                )
            )
            .mappings()
            .all()
        )
    bars = [
        Bar(
            ts=r["ts"],
            timeframe=r["timeframe"],
            root=r["root"],
            contract_symbol=r["contract_symbol"],
            provider=r["provider"],
            data_kind=DataKind(r["quality"]),
            open=r["open"],
            high=r["high"],
            low=r["low"],
            close=r["close"],
            volume=r["volume"],
            trade_count=r["trade_count"],
            trading_date=r["trading_date"],
            has_gaps=r["has_gaps"],
            complete=r["complete"],
        )
        for r in rows
        if r["trading_date"] is not None
    ]
    out, rolls = build_continuous(root, bars, method)
    writer = MarketDataWriter(db.sessionmaker, provider)
    for b in out:
        writer.add_bar(b)
    ok = await writer.flush()
    return {
        "root": root,
        "timeframe": timeframe,
        "method": method,
        "input_bars": len(bars),
        "output_bars": len(out),
        "written": ok,
        "executable": False,
        "rolls": [
            {
                "trading_date": r.trading_date.isoformat(),
                "from": r.from_contract,
                "to": r.to_contract,
                "adjustment": str(r.adjustment),
                "reference": r.reference,
            }
            for r in rolls
        ],
    }


async def reconcile(db: Database, provider: MarketDataProvider, symbols: list[str]) -> dict:
    from atlas.services.market_calendar import reconcile_contracts

    defs = await provider.contract_definitions(symbols)
    async with db.sessionmaker() as s:
        mismatches = await reconcile_contracts(s, defs, provider.name)
    writer = MarketDataWriter(db.sessionmaker, provider.name)
    for m in mismatches:
        writer.add_quality(
            QualityEvent(
                datetime.now(tz=datetime.now().astimezone().tzinfo),
                provider.name,
                QualityIssue.CONTRACT_METADATA_MISMATCH,
                Severity.ERROR,
                None,
                m["symbol"],
                f"{m['symbol']} {m['field']}: computed {m.get('computed')} vs provider {m.get('provider')}",
                m,
            )
        )
    await writer.flush()
    return {"definitions": len(defs), "mismatches": mismatches}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m atlas.marketdata.ingest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("file")
    f.add_argument("--path", required=True, type=Path)
    f.add_argument("--kind", default="historical", choices=["historical", "delayed", "simulated"])
    f.add_argument("--timeframe", default="1m")
    pr = sub.add_parser("provider")
    pr.add_argument("--symbols", required=True)
    pr.add_argument("--start", required=True, type=datetime.fromisoformat)
    pr.add_argument("--end", required=True, type=datetime.fromisoformat)
    c = sub.add_parser("continuous")
    c.add_argument("--root", required=True)
    c.add_argument("--timeframe", default="1m")
    c.add_argument("--provider", required=True)
    c.add_argument("--method", default="back_adjusted", choices=["back_adjusted", "unadjusted"])
    se = sub.add_parser("sessions")
    se.add_argument("--start", required=True, type=date.fromisoformat)
    se.add_argument("--end", required=True, type=date.fromisoformat)
    rc = sub.add_parser("reconcile")
    rc.add_argument("--symbols", required=True)
    return ap


async def _main(a: argparse.Namespace, settings: Settings) -> dict:
    db = Database(settings.database_url)
    try:
        if a.cmd == "file":
            return await import_file(db, a.path, DataKind(a.kind), settings.market_data_roots, a.timeframe)
        if a.cmd == "continuous":
            return await build_continuous_series(db, a.root.upper(), a.timeframe, a.provider, a.method)
        if a.cmd == "sessions":
            from atlas.services.market_calendar import load_overrides, sync_trading_sessions

            async with db.sessionmaker() as s:
                n_over = await load_overrides(s)
                n = await sync_trading_sessions(s, a.start, a.end, settings.market_data_roots)
            return {"sessions_written": n, "overrides_loaded": n_over}
        provider = create_provider(settings)
        if provider is None:
            raise SystemExit("ATLAS_MARKET_DATA_PROVIDER is 'none'")
        symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
        if a.cmd == "provider":
            for t in (a.start, a.end):
                if t.tzinfo is None:
                    raise SystemExit("--start/--end need a UTC offset")
            return await import_provider_history(db, provider, symbols, a.start, a.end, settings.market_data_roots)
        return await reconcile(db, provider, symbols)
    finally:
        await db.dispose()


def main() -> None:
    args = build_parser().parse_args(sys.argv[1:])  # --help and usage errors need no configuration
    settings = get_settings()
    configure_logging(settings.log_level)
    print(json.dumps(asyncio.run(_main(args, settings)), indent=2, default=str))


if __name__ == "__main__":
    main()
