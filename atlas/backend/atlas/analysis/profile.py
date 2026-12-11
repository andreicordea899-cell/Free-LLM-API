"""Volume Profile (supporting analytical module): point of control and value area from bars.

From bars (not ticks) the exact price of each traded contract is unknown, so each bar's volume is
spread evenly over the ticks between its low and high. This is the standard approximation for a
bar-built profile; a tick-built profile (phase 4, with trade data) replaces it where available.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Profile:
    poc: float  # price with the most volume
    vah: float  # value area high
    val: float  # value area low
    total_volume: float


def volume_profile(high, low, volume, tick: float, value_share: float = 0.70) -> Profile | None:
    h, lo, v = (np.asarray(a, dtype=np.float64) for a in (high, low, volume))
    if len(h) == 0 or float(v.sum()) <= 0:
        return None
    base = float(np.floor(lo.min() / tick))
    n = int(round(h.max() / tick - base)) + 1
    vol = np.zeros(n)
    for hi_, lo_, v_ in zip(h, lo, v, strict=True):
        a = int(round(lo_ / tick - base))
        b = int(round(hi_ / tick - base))
        vol[a : b + 1] += v_ / (b - a + 1)
    poc = int(np.argmax(vol))
    target = value_share * vol.sum()
    a = b = poc
    acc = vol[poc]
    # CME value area convention: extend towards the side with more volume, one level at a time
    while acc < target and (a > 0 or b < n - 1):
        up = vol[b + 1] if b < n - 1 else -1.0
        dn = vol[a - 1] if a > 0 else -1.0
        if up >= dn:
            b += 1
            acc += up
        else:
            a -= 1
            acc += dn
    return Profile((base + poc) * tick, (base + b) * tick, (base + a) * tick, float(vol.sum()))
