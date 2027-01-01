"""Trading costs. Input prices are treated as mid prices."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import timedelta
from decimal import Decimal

_BPS = Decimal(10_000)
_YEAR_MICROSECONDS = Decimal(365 * 24 * 3600 * 10**6)


@dataclass(frozen=True, slots=True)
class CostModel:
    """All costs default to zero, so a run states every cost it assumes.

    Pairs like ``spread`` and ``spread_bps`` are added together: use price units, basis points
    of price, or both. ``spread`` is the full bid-ask spread; each fill pays half of it.
    Slippage applies to market and stop fills only. Financing rates are annual (actual/365);
    positive means the holder pays, negative means the holder receives.
    """

    commission_per_unit: Decimal = Decimal(0)
    commission_bps: Decimal = Decimal(0)  # of notional
    commission_min: Decimal = Decimal(0)  # per fill
    spread: Decimal = Decimal(0)
    spread_bps: Decimal = Decimal(0)
    slippage: Decimal = Decimal(0)
    slippage_bps: Decimal = Decimal(0)
    financing_long: Decimal = Decimal(0)
    financing_short: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise TypeError(f"{field.name} must be a finite Decimal, got {value!r}")
            if value < 0 and not field.name.startswith("financing"):
                raise ValueError(f"{field.name} must be >= 0")

    def half_spread(self, price: Decimal) -> Decimal:
        return (self.spread + price * self.spread_bps / _BPS) / 2

    def slippage_at(self, price: Decimal) -> Decimal:
        return self.slippage + price * self.slippage_bps / _BPS

    def commission(self, qty: Decimal, price: Decimal, multiplier: Decimal) -> Decimal:
        """Commission of one fill of ``qty`` (positive) units."""
        notional = qty * price * multiplier
        raw = qty * self.commission_per_unit + notional * self.commission_bps / _BPS
        return max(raw, self.commission_min)

    def financing(self, signed_notional: Decimal, held: timedelta) -> Decimal:
        """Cost of carrying a position for ``held``; negative means income."""
        rate = self.financing_long if signed_notional > 0 else self.financing_short
        microseconds = Decimal(held // timedelta(microseconds=1))
        return abs(signed_notional) * rate * microseconds / _YEAR_MICROSECONDS
