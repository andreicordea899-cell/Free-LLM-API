"""Strategy 6 - Macro & Intermarket.

Macro (Fed policy, rates, inflation, employment, growth, scheduled events and surprises) comes from
the Macro / News / Economic Surprise engines of phase 6. Until they exist the snapshot carries no
macro context and this strategy reports status PARTIAL, with every missing input listed.

Intermarket, computed now from the other instruments' bars (NQ, ES, GC and, when imported, the ZN
reference series), without assuming that any relationship is stable:
  * for each related market: the correlation of daily returns over the recent window and over the
    window before it, with a Fisher-z test for a change (a "relationship break");
  * a related market counts only when its recent correlation is significant (95 % interval excludes
    0) AND did not break (p >= 0.05); its contribution is sign(correlation) * its own trend
    (regression t-stat of log price over the recent window, |t| >= 2 to count);
  * NQ vs ES relative strength is reported for the equity indices.
Each instrument is analysed independently; the result is a context direction with NO price levels
(setup is always None): it tells the decision engine whether related markets confirm or contradict.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from atlas.analysis import indicators as ind
from atlas.analysis import stats as st

from .common import clip01
from .contracts import BaseStrategy, Direction, MarketSnapshot, Status, ev
from .series import BarSeries

MACRO_INPUTS = (
    "fed_policy",
    "rates",
    "inflation_cpi_pce_ppi",
    "employment_nfp",
    "growth_gdp",
    "dollar_index",
    "vix",
    "economic_calendar",
    "economic_surprises",
    "central_bank_communication",
)


@dataclass(frozen=True)
class MacroParams:
    recent_days: int = 20
    prior_days: int = 60
    trend_t: float = 2.0
    break_alpha: float = 0.05
    min_overlap: int = 15


def _daily_returns(s: BarSeries) -> dict[int, float]:
    c = s.close
    out = {}
    for i in range(1, len(c)):
        if c[i - 1] > 0 and c[i] > 0:
            out[int(s.trading_date[i])] = math.log(c[i] / c[i - 1])
    return out


class MacroIntermarket(BaseStrategy):
    name = "macro_intermarket"
    version = "1.0"
    Params = MacroParams
    needs = {"1d": 60}

    def _evaluate(self, snap: MarketSnapshot):
        p: MacroParams = self.params
        evidence = []
        if snap.macro is None:
            evidence += [ev(name, None, "data_unavailable: macro engines are phase 6") for name in MACRO_INPUTS]
        else:
            evidence.append(ev("macro_regime", snap.macro.regime, "provided, not yet weighted (phase 6)"))

        mine = snap.bars["1d"]
        my_r = _daily_returns(mine)
        votes, used = [], []
        for root, tfs in sorted(snap.references.items()):
            other = tfs.get("1d")
            if other is None or len(other) < p.recent_days + 2:
                evidence.append(ev(f"intermarket_{root}", None, "not enough daily bars"))
                continue
            o_r = _daily_returns(other)
            days = sorted(set(my_r) & set(o_r))[-(p.recent_days + p.prior_days) :]
            if len(days) < p.recent_days + p.min_overlap:
                evidence.append(ev(f"intermarket_{root}", None, f"{len(days)} common days, too few"))
                continue
            x = np.array([my_r[d] for d in days])
            y = np.array([o_r[d] for d in days])
            split = len(days) - p.recent_days
            recent = st.corr_test(x[split:], y[split:])
            brk = st.corr_break(x, y, split)
            lp = np.log(other.close[-p.recent_days :])
            reg = ind.rolling_regression(lp, len(lp))
            t_other = float(reg.tstat[-1])
            significant = recent.ci95[0] > 0 or recent.ci95[1] < 0
            broken = brk["p"] == brk["p"] and brk["p"] < p.break_alpha
            trending = t_other == t_other and abs(t_other) >= p.trend_t
            info = {
                "corr_recent": round(recent.r, 3),
                "ci95": [round(v, 3) for v in recent.ci95],
                "corr_prior": round(brk["before"], 3) if brk["before"] == brk["before"] else None,
                "break_p": round(brk["p"], 4) if brk["p"] == brk["p"] else None,
                "trend_t": round(t_other, 2) if t_other == t_other else None,
            }
            if broken:
                note = "relationship changed (Fisher z): ignored"
            elif not significant:
                note = "correlation not significant: ignored"
            elif not trending:
                note = "related market not trending: no vote"
            else:
                vote = float(np.sign(recent.r) * np.sign(t_other))
                votes.append(vote * abs(recent.r))
                used.append(root)
                note = f"counts: {'confirms up' if vote > 0 else 'points down'}"
            evidence.append(ev(f"intermarket_{root}", info, note))

        if snap.root in ("NQ", "ES"):
            other = "ES" if snap.root == "NQ" else "NQ"
            o = snap.references.get(other, {}).get("1d")
            if o is not None and len(o) > p.recent_days and len(mine) > p.recent_days:
                rs = math.log(mine.close[-1] / mine.close[-p.recent_days - 1]) - math.log(
                    o.close[-1] / o.close[-p.recent_days - 1]
                )
                evidence.append(
                    ev(f"relative_strength_vs_{other}", rs, f"log return difference over {p.recent_days} days")
                )

        status = Status.PARTIAL if snap.macro is None else Status.OK
        if not snap.references:
            return self.output(
                snap,
                Status.DATA_UNAVAILABLE,
                evidence=evidence + [ev("references", None, "no related markets in the snapshot")],
            )
        score = float(np.sum(votes)) if votes else 0.0
        regime = "intermarket_" + ("aligned" if votes and abs(score) >= 0.5 else "mixed" if votes else "uninformative")
        if not votes or abs(score) < 0.3:
            return self.output(
                snap,
                status,
                regime=regime,
                evidence=evidence + [ev("decision", "neutral", "related markets do not give a consistent read")],
            )
        d = Direction.BULLISH if score > 0 else Direction.BEARISH
        evidence.append(ev("decision", d.value, f"confirmed by {', '.join(used)}; context only, no price levels"))
        invalid = [
            f"correlation with {', '.join(used)} breaks or stops being significant",
            "the related markets' trends reverse (|t| < 2)",
            "macro engines (phase 6) contradict",
        ]
        return self.output(snap, status, d, clip01(abs(score) / max(len(votes), 1)), regime, None, evidence, invalid)
