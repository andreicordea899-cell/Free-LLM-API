"""Provider symbol -> executable contract mapping.

Only exchange contract symbols (ESH7, ESH27, ESH2027) map to an executable contract.
Continuous / generic references (ES.c.0, ES.v.0, ES.FUT, @ES, ES1!) are recognised
explicitly and refused for live, executable streams.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from atlas.domain.instruments import CODE_TO_MONTH, INSTRUMENTS, Contract, contract_for, parse_symbol

_CONTINUOUS = [
    re.compile(r"^(?P<root>[A-Z]{1,4})\.[CVN]\.\d+$"),  # ES.c.0 (matched after upper-casing) / ES.v.1 / ES.n.0
    re.compile(r"^(?P<root>[A-Z]{1,4})\.FUT$"),  # parent symbology
    re.compile(r"^@(?P<root>[A-Z]{1,4})\d*$"),  # @ES
    re.compile(r"^(?P<root>[A-Z]{1,4})\d!$"),  # ES1!
]
_TWO_DIGIT = re.compile(r"^(?P<root>[A-Z]{1,4})(?P<m>[FGHJKMNQUVXZ])(?P<y>\d{2})$")


class SymbolError(ValueError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason  # "unknown_symbol" | "continuous"


@dataclass(frozen=True)
class MappedSymbol:
    root: str
    contract: Contract


def continuous_root(symbol: str) -> str | None:
    s = symbol.strip().upper()
    for rx in _CONTINUOUS:
        m = rx.match(s)
        if m:
            return m.group("root")
    return None


def map_contract(symbol: str, around: date) -> MappedSymbol:
    """Map a provider symbol to an executable contract. One-digit years resolve to the decade
    closest to `around` (the event's date), so ESH7 seen in 2026 is March 2027."""
    s = symbol.strip().upper()
    root = continuous_root(s)
    if root is not None:
        raise SymbolError("continuous", f"'{symbol}' is a continuous/generic reference, not an executable contract")
    m = _TWO_DIGIT.match(s)
    if m and m.group("root") in INSTRUMENTS:
        year = (around.year // 100) * 100 + int(m.group("y"))
        if year < around.year - 50:
            year += 100
        c = contract_for(m.group("root"), year, CODE_TO_MONTH[m.group("m")])
        return MappedSymbol(c.root, c)
    try:
        c = parse_symbol(s, around=around)
    except ValueError as e:
        raise SymbolError("unknown_symbol", str(e)) from e
    return MappedSymbol(c.root, c)
