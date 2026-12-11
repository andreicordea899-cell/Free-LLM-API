"""Calendar entries OBSERVED in provider data that the computed CME calendar does not know.

They are written to `calendar_overrides` with source 'provider' (never 'cme_official'): they come
from trades the provider reported, not from the CME holiday notice, and should be confirmed against
that notice (CME's website refuses automated access, so this cannot be done by the system itself).
"""

from __future__ import annotations

from datetime import date, time

OBSERVED = (
    {
        "day": date(2026, 4, 3),
        "roots": ("ES", "NQ"),
        "kind": "abbreviated",
        "halt_et": time(9, 15),
        "reference": (
            "Good Friday 2026 (also the March NFP release day): Massive 1-minute ESM6/NQM6 bars show trading "
            "from Thu 2026-04-02 18:00 ET to Fri 09:14 ET (about 910 bars each); GC shows none. "
            "Observed in the Phase 3 import; confirm with the CME holiday notice."
        ),
    },
)


async def write_observed(session) -> int:
    """Insert the observed entries that are not there yet (an existing override for the same day and
    root - e.g. an official one - is never replaced). Returns the number inserted."""
    from sqlalchemy import text

    n = 0
    for e in OBSERVED:
        for root in e["roots"]:
            r = await session.execute(
                text(
                    """INSERT INTO calendar_overrides (day, root, kind, halt_et, source, reference)
                       VALUES (:d, :r, CAST(:k AS day_kind), :h, 'provider', :ref)
                       ON CONFLICT (day, root) DO NOTHING"""
                ),
                {"d": e["day"], "r": root, "k": e["kind"], "h": e["halt_et"], "ref": e["reference"]},
            )
            n += r.rowcount or 0
    await session.commit()
    return n
