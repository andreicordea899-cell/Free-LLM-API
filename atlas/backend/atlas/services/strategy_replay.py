"""Historical replay of the six strategies (Phase 3): a DIAGNOSTIC of infrastructure, data and strategy
behaviour on stored historical bars.

What it is: at every evaluation time (each closed hour of the instrument's session by default) a
snapshot is built from the bars known at that time and the six strategies are run; every output is
written to the append-only `strategy_evaluations` journal, under one `strategy_runs` row.

What it is NOT: a backtest. There is no profit/loss, no cost, no fill and no execution simulation;
nothing here says whether a strategy makes money (that is Phase 9, with costs and out-of-sample
validation). The summary describes behaviour only: how often each strategy had data, how often it
was neutral, bullish or bearish, how stable its direction was and how often strategies agreed.

    python -m atlas.services.strategy_replay replay --roots NQ,ES,GC --start 2026-01-01 --end 2026-12-10
    python -m atlas.services.strategy_replay evaluate --roots NQ,ES,GC   # once, at the latest stored bar
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from itertools import combinations
from pathlib import Path

import numpy as np
from sqlalchemy import text

from atlas.db.session import Database
from atlas.strategies import STRATEGY_NAMES, default_strategies, run_all
from atlas.strategies.contracts import json_safe

from .strategy_data import HistoryStore

log = logging.getLogger("atlas.strategies.replay")

LABEL = (
    "Cercetare pe date istorice: NU este performanță. Fără profit/pierdere, fără costuri, fără execuție "
    "simulată, nevalidat. Research on historical data: NOT performance."
)
BATCH = 500


def _catalog() -> dict:
    return {s.name: s.describe() for s in default_strategies()}


async def _create_run(db, kind, provider, roots, start, end, step) -> int:
    async with db.sessionmaker() as s:
        r = await s.execute(
            text(
                """INSERT INTO strategy_runs (kind, label, provider, data_kind, roots, period_start, period_end,
                                              step_minutes, strategies)
                   VALUES (:k, :l, :p, 'historical', :roots, :a, :b, :step, CAST(:st AS jsonb)) RETURNING id"""
            ),
            {
                "k": kind,
                "l": LABEL,
                "p": provider,
                "roots": roots,
                "a": start,
                "b": end,
                "step": step,
                "st": json.dumps(_catalog(), default=str),
            },
        )
        await s.commit()
        return int(r.scalar())


async def _finish_run(db, run_id: int, status: str, summary: dict) -> None:
    async with db.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE strategy_runs SET status = :s, summary = CAST(:j AS jsonb), finished_at = now() WHERE id = :id"
            ),
            {"s": status, "j": json.dumps(json_safe(summary)), "id": run_id},
        )
        await s.commit()


async def _write(db, rows: list[dict]) -> None:
    if not rows:
        return
    async with db.sessionmaker() as s:
        await s.execute(
            text(
                """INSERT INTO strategy_evaluations
                   (run_id, ts, root, contract_symbol, module, strategy_version, params_hash, status, direction,
                    strength, regime, setup, evidence, invalidation, data_kind, usable_for_signals)
                   VALUES (:run_id, :ts, :root, :contract, :module, :version, :hash, :status, :direction, :strength,
                           :regime, CAST(:setup AS jsonb), CAST(:evidence AS jsonb), CAST(:invalidation AS jsonb),
                           CAST(:data_kind AS data_quality), :usable)"""
            ),
            rows,
        )
        await s.commit()


def _row(run_id: int, o) -> dict:
    d = o.as_dict()
    return {
        "run_id": run_id,
        "ts": o.timestamp,
        "root": o.instrument,
        "contract": o.contract,
        "module": o.module,
        "version": o.strategy_version,
        "hash": o.params_hash,
        "status": d["status"],
        "direction": d["direction"],
        "strength": d["strength"],
        "regime": o.regime,
        "setup": json.dumps(d["setup"]) if d["setup"] else None,
        "evidence": json.dumps(d["evidence"]),
        "invalidation": json.dumps(d["invalidation"]),
        "data_kind": o.data_kind,
        "usable": o.usable_for_signals,
    }


class Diagnostics:
    """Behaviour statistics only (no outcome of any kind)."""

    def __init__(self):
        self.status = defaultdict(Counter)
        self.direction = defaultdict(Counter)
        self.strength = defaultdict(list)
        self.flips = Counter()
        self.last = {}
        self.setups = Counter()
        self.agree = defaultdict(lambda: [0, 0])  # (root, a, b) -> [both directional, same direction]
        self.evaluations = Counter()
        self.contracts = defaultdict(set)
        self.runtime_ms = defaultdict(list)

    def add(self, root: str, outs) -> None:
        self.evaluations[root] += 1
        for o in outs:
            k = (root, o.module)
            self.status[k][o.status.value] += 1
            self.direction[k][o.direction.value] += 1
            self.contracts[root].add(o.contract)
            if o.direction.value != "neutral":
                self.strength[k].append(o.strength)
                if self.last.get(k) not in (None, o.direction.value):
                    self.flips[k] += 1
                self.last[k] = o.direction.value
            if o.setup is not None:
                self.setups[k] += 1
            rt = next((e["value"] for e in o.evidence if e["name"] == "runtime_ms"), None)
            if rt is not None:
                self.runtime_ms[o.module].append(rt)
        dirs = {o.module: o.direction.value for o in outs}
        for a, b in combinations(STRATEGY_NAMES, 2):
            if dirs.get(a, "neutral") != "neutral" and dirs.get(b, "neutral") != "neutral":
                cell = self.agree[(root, a, b)]
                cell[0] += 1
                cell[1] += dirs[a] == dirs[b]

    def summary(self) -> dict:
        out = {"label": LABEL, "instruments": {}}
        for root, n in sorted(self.evaluations.items()):
            per = {}
            for m in STRATEGY_NAMES:
                k = (root, m)
                st = self.strength[k]
                per[m] = {
                    "status": dict(self.status[k]),
                    "direction": dict(self.direction[k]),
                    "directional_share": round((n - self.direction[k]["neutral"]) / n, 4) if n else None,
                    "mean_strength_when_directional": round(float(np.mean(st)), 4) if st else None,
                    "setups": self.setups[k],
                    "direction_flips": self.flips[k],
                }
            agreement = {
                f"{a}|{b}": {
                    "both_directional": c[0],
                    "same_direction": c[1],
                    "agreement_rate": round(c[1] / c[0], 4) if c[0] else None,
                }
                for (r, a, b), c in sorted(self.agree.items())
                if r == root
            }
            out["instruments"][root] = {
                "evaluations": n,
                "contracts": sorted(self.contracts[root]),
                "strategies": per,
                "pairwise_agreement": agreement,
            }
        out["runtime_ms_p50"] = {m: round(float(np.median(v)), 2) for m, v in self.runtime_ms.items() if v}
        return out


async def evaluation_times(store: HistoryStore, root: str, start: datetime, end: datetime, step_min: int):
    """Close times of the instrument's 1h bars (hours with data) in [start, end], thinned to `step_min`."""
    seen = set()
    times = []
    for w in store.windows(root):
        fr = await store.frames(root, w.symbol)
        if fr is None:
            continue
        ct = fr["1h"].close_time
        lo, hi = np.datetime64(start.replace(tzinfo=None), "s"), np.datetime64(end.replace(tzinfo=None), "s")
        a = np.datetime64(datetime.combine(w.front_from, datetime.min.time()) - timedelta(days=1), "s")
        b = np.datetime64(datetime.combine(w.front_to + timedelta(days=1), datetime.min.time()), "s")
        for t in ct[(ct >= max(lo, a)) & (ct <= min(hi, b))]:
            ts = t.astype("datetime64[s]").astype(datetime).replace(tzinfo=UTC)
            if ts not in seen:
                seen.add(ts)
                times.append(ts)
    times.sort()
    if step_min > 60:
        k = step_min // 60
        times = [t for t in times if (t.hour % k) == 0]
    return times


async def replay(
    db,
    provider: str,
    roots: list[str],
    start: datetime,
    end: datetime,
    step_min: int = 60,
    kind: str = "replay",
    times_override: dict | None = None,
) -> dict:
    store = HistoryStore(db, provider, start.date(), end.date())
    run_id = await _create_run(db, kind, provider, roots, start, end, step_min)
    diag = Diagnostics()
    strategies = default_strategies()
    t0 = time.perf_counter()
    rows: list[dict] = []
    skipped = Counter()
    try:
        for root in roots:
            times = (times_override or {}).get(root) or await evaluation_times(store, root, start, end, step_min)
            for at in times:
                snap = await store.snapshot(root, at)
                if snap is None:
                    skipped[root] += 1
                    continue
                outs = run_all(snap, strategies)
                diag.add(root, outs)
                rows += [_row(run_id, o) for o in outs]
                if len(rows) >= BATCH:
                    await _write(db, rows)
                    rows = []
            log.info("replay_root_done", extra={"root": root, "evaluations": diag.evaluations[root]})
        await _write(db, rows)
    except Exception as e:
        await _finish_run(db, run_id, "failed", {"error": f"{type(e).__name__}: {e}"[:500]})
        raise
    summary = diag.summary()
    summary.update(
        run_id=run_id,
        provider=provider,
        data_kind="historical",
        period={"start": start.isoformat(), "end": end.isoformat(), "step_minutes": step_min},
        skipped_no_contract_data=dict(skipped),
        rolls={f"{r}:{s}": v for (r, s), v in store.rolls.items()},
        seconds=round(time.perf_counter() - t0, 1),
        signals_generated=0,
        signal_gate="closed: signals need LIVE data (phase 7); this run used HISTORICAL bars",
    )
    await _finish_run(db, run_id, "completed", summary)
    return summary


async def latest_bar_time(db, provider: str, root: str) -> datetime | None:
    async with db.sessionmaker() as s:
        r = await s.execute(
            text("""SELECT max(ts) FROM market_bars WHERE provider = :p AND root = :r AND timeframe = '1m'
                    AND series = 'contract' AND quality = 'historical'"""),
            {"p": provider, "r": root},
        )
        t = r.scalar()
    return None if t is None else t.replace(second=0, microsecond=0) + timedelta(minutes=1)


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m atlas.services.strategy_replay")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("replay")
    rp.add_argument("--roots", default="NQ,ES,GC")
    rp.add_argument("--start", required=True, type=date.fromisoformat)
    rp.add_argument("--end", required=True, type=date.fromisoformat)
    rp.add_argument("--step-minutes", type=int, default=60)
    rp.add_argument("--provider", default="massive")
    rp.add_argument("--report", type=Path)
    ev = sub.add_parser("evaluate")
    ev.add_argument("--roots", default="NQ,ES,GC")
    ev.add_argument("--provider", default="massive")
    return ap


async def _main(a, database_url: str) -> dict:
    db = Database(database_url)
    try:
        roots = [r.strip().upper() for r in a.roots.split(",") if r.strip()]
        if a.cmd == "replay":
            start = datetime.combine(a.start, datetime.min.time(), tzinfo=UTC)
            end = datetime.combine(a.end + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
            out = await replay(db, a.provider, roots, start, end, a.step_minutes)
            if a.report:
                a.report.write_text(json.dumps(json_safe(out), indent=2))
            return out
        times = {}
        for r in roots:
            t = await latest_bar_time(db, a.provider, r)
            if t is not None:
                times[r] = [t]
        if not times:
            raise SystemExit("no stored historical bars")
        t_all = [t for v in times.values() for t in v]
        return await replay(db, a.provider, list(times), min(t_all), max(t_all), 60, "evaluate", times)
    finally:
        await db.dispose()


def main() -> None:
    from atlas.core.config import get_settings
    from atlas.core.logging import configure_logging

    args = _parser().parse_args(sys.argv[1:])
    settings = get_settings()
    configure_logging(settings.log_level)
    out = asyncio.run(_main(args, settings.database_url))
    print(json.dumps(json_safe(out), indent=2)[:20000])


if __name__ == "__main__":
    main()
