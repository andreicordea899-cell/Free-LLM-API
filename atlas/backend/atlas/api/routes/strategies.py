"""Strategy API (Phase 3): read-only.

The six strategies are analytical modules: these endpoints show what they are and what they said,
never trade. Every evaluation carries its data kind; on anything but LIVE data `usable_for_signals`
is false and the signal gate stays closed (signals are Phase 7 and need the LIVE data gate).
"""

from __future__ import annotations

import sys
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import current_user, get_session
from atlas.domain.instruments import INSTRUMENTS
from atlas.services.strategy_replay import LABEL
from atlas.strategies import STRATEGY_NAMES, default_strategies

router = APIRouter(prefix="/strategies", tags=["strategies"], dependencies=[Depends(current_user)])

Module = Literal[STRATEGY_NAMES]  # type: ignore[valid-type]

GATE_CLOSED = {
    "signals_enabled": False,
    "reason": "signal generation needs LIVE market data (Phase 7 gate); evaluations here are research only",
}

COLUMNS = """e.id, e.run_id, e.ts, e.root, e.contract_symbol, e.module, e.strategy_version, e.params_hash,
             e.status, e.direction, e.strength, e.confidence_calibrated, e.regime, e.setup, e.evidence,
             e.invalidation, e.data_kind, e.usable_for_signals"""


def _root(root: str) -> str:
    r = root.upper()
    if r not in INSTRUMENTS:
        raise HTTPException(404, f"unknown instrument {root}")
    return r


def _summary(strategy) -> str:
    """First paragraph of the strategy module's docstring."""
    doc = sys.modules[type(strategy).__module__].__doc__ or ""
    return " ".join(doc.strip().split("\n\n")[0].split())


def _eval(r) -> dict:
    return {
        "id": r.id,
        "run_id": r.run_id,
        "timestamp": r.ts.isoformat(),
        "instrument": r.root,
        "contract": r.contract_symbol,
        "module": r.module,
        "strategy_version": r.strategy_version,
        "params_hash": r.params_hash,
        "status": r.status,
        "direction": r.direction,
        "strength": float(r.strength),
        "strength_is_probability": False,
        "confidence_calibrated": r.confidence_calibrated,
        "regime": r.regime,
        "setup": r.setup,
        "evidence": r.evidence,
        "invalidation": r.invalidation,
        "data_kind": r.data_kind,
        "usable_for_signals": r.usable_for_signals,
    }


@router.get("")
async def catalog():
    """The six strategies, their versions and parameters. Exactly six; none of them executes."""
    return {
        "count": len(STRATEGY_NAMES),
        "strategies": [
            {**s.describe(), "description": _summary(s), "executes_orders": False} for s in default_strategies()
        ],
        "strength_is_probability": False,
        "signal_gate": GATE_CLOSED,
    }


async def _latest_run_id(session: AsyncSession, root: str | None = None) -> int | None:
    q = "SELECT id FROM strategy_runs WHERE status = 'completed'"
    params = {}
    if root:
        q += " AND :root = ANY(roots)"
        params["root"] = root
    return (await session.execute(text(q + " ORDER BY finished_at DESC, id DESC LIMIT 1"), params)).scalar()


@router.get("/runs")
async def runs(session: AsyncSession = Depends(get_session), limit: int = Query(20, ge=1, le=100)):
    rows = (
        await session.execute(
            text(
                """SELECT id, kind, label, provider, data_kind, roots, period_start, period_end, step_minutes,
                          status, started_at, finished_at, summary FROM strategy_runs ORDER BY id DESC LIMIT :n"""
            ),
            {"n": limit},
        )
    ).all()
    return {
        "runs": [
            {
                "id": r.id,
                "kind": r.kind,
                "label": r.label,
                "provider": r.provider,
                "data_kind": r.data_kind,
                "roots": r.roots,
                "period_start": r.period_start.isoformat(),
                "period_end": r.period_end.isoformat(),
                "step_minutes": r.step_minutes,
                "status": r.status,
                "started_at": r.started_at.isoformat(),
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "summary": r.summary,
            }
            for r in rows
        ]
    }


@router.get("/{root}/latest")
async def latest(root: str, run_id: int | None = None, session: AsyncSession = Depends(get_session)):
    """The six outputs of the most recent evaluation time of the latest completed run (or `run_id`)."""
    r = _root(root)
    rid = run_id or await _latest_run_id(session, r)
    base = {"instrument": r, "label": LABEL, "signal_gate": GATE_CLOSED, "strength_is_probability": False}
    if rid is None:
        return {
            **base,
            "run_id": None,
            "timestamp": None,
            "evaluations": [],
            "note": "no strategy evaluation has been run yet",
        }
    rows = (
        await session.execute(
            text(
                f"""SELECT {COLUMNS} FROM strategy_evaluations e
                    WHERE e.run_id = :rid AND e.root = :root
                      AND e.ts = (SELECT max(ts) FROM strategy_evaluations WHERE run_id = :rid AND root = :root)"""
            ),
            {"rid": rid, "root": r},
        )
    ).all()
    order = {m: i for i, m in enumerate(STRATEGY_NAMES)}
    evals = sorted((_eval(x) for x in rows), key=lambda e: order[e["module"]])
    dirs = [e["direction"] for e in evals if e["direction"] != "neutral"]
    return {
        **base,
        "run_id": rid,
        "timestamp": evals[0]["timestamp"] if evals else None,
        "contract": evals[0]["contract"] if evals else None,
        "data_kind": evals[0]["data_kind"] if evals else None,
        # disagreement stays visible; combining is the Global Decision Engine's job (phase 5)
        "agreement": {
            "bullish": dirs.count("bullish"),
            "bearish": dirs.count("bearish"),
            "neutral": len(evals) - len(dirs),
            "combined_decision": None,
        },
        "evaluations": evals,
    }


@router.get("/{root}/evaluations")
async def evaluations(
    root: str,
    module: Module | None = None,
    run_id: int | None = None,
    before: datetime | None = None,
    limit: int = Query(100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
):
    r = _root(root)
    rid = run_id or await _latest_run_id(session, r)
    if rid is None:
        return {"instrument": r, "run_id": None, "evaluations": [], "label": LABEL}
    q = f"SELECT {COLUMNS} FROM strategy_evaluations e WHERE e.run_id = :rid AND e.root = :root"
    params: dict = {"rid": rid, "root": r, "n": limit}
    if module:
        q += " AND e.module = :m"
        params["m"] = module
    if before:
        q += " AND e.ts < :before"
        params["before"] = before
    rows = (await session.execute(text(q + " ORDER BY e.ts DESC, e.module LIMIT :n"), params)).all()
    return {"instrument": r, "run_id": rid, "label": LABEL, "evaluations": [_eval(x) for x in rows]}
