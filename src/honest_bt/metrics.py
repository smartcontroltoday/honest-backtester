"""Performance metrics. ``None`` means "undefined for this run", never zero."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext

from honest_bt.engine import BacktestResult, engine_context

_PLACES = Decimal("1e-10")
_YEAR = timedelta(days=365, hours=6)


@dataclass(frozen=True, slots=True)
class Metrics:
    """Ratios are fractions (0.05 is 5 %), money is in account currency.

    Trade statistics count closed round trips after commission and financing.
    """

    net_return: Decimal
    net_profit: Decimal
    max_drawdown: Decimal  # fraction of the running peak, >= 0
    sharpe: Decimal | None  # annualised, risk-free rate 0
    sortino: Decimal | None
    profit_factor: Decimal | None  # None without losing trades
    win_rate: Decimal | None
    trade_count: int
    exposure: Decimal  # share of bars closed with an open position
    max_leverage: Decimal  # largest |position value| / equity at a close
    periods_per_year: Decimal | None
    total_commission: Decimal
    total_spread: Decimal
    total_slippage: Decimal
    total_financing: Decimal


def drawdowns(equity: Sequence[Decimal], start: Decimal) -> list[Decimal]:
    """Loss from the running peak as a fraction, per bar. The peak starts at ``start``."""
    peak = start
    result = []
    for value in equity:
        peak = max(peak, value)
        result.append((peak - value) / peak)
    return result


def _ratios(returns: list[Decimal], per_year: Decimal) -> tuple[Decimal | None, Decimal | None]:
    n = len(returns)
    if n < 2:
        return None, None
    mean = sum(returns, Decimal(0)) / n
    deviation = (sum(((r - mean) ** 2 for r in returns), Decimal(0)) / (n - 1)).sqrt()
    downside = (sum((min(r, Decimal(0)) ** 2 for r in returns), Decimal(0)) / n).sqrt()
    scale = per_year.sqrt()
    return (
        mean / deviation * scale if deviation else None,
        mean / downside * scale if downside else None,
    )


def compute_metrics(
    result: BacktestResult, *, periods_per_year: Decimal | int | None = None
) -> Metrics:
    """Compute metrics from a run.

    ``periods_per_year`` defaults to the number of bars per calendar year in the data itself,
    which gives about 252 for daily stock bars and 8766 for hourly crypto bars.
    """
    with localcontext(engine_context()):
        points = result.equity
        start = result.config.initial_cash
        values = [p.equity for p in points]

        per_year = Decimal(periods_per_year) if periods_per_year is not None else None
        if per_year is None and len(points) > 1:
            micro = timedelta(microseconds=1)
            span = Decimal((points[-1].ts - points[0].ts) // micro)
            per_year = (len(points) - 1) * Decimal(_YEAR // micro) / span

        returns = [b / a - 1 for a, b in zip(values, values[1:], strict=False)]  # noqa: RUF007
        sharpe, sortino = _ratios(returns, per_year) if per_year else (None, None)

        pnl = [t.net_pnl for t in result.round_trips]
        gains = sum((x for x in pnl if x > 0), Decimal(0))
        losses = -sum((x for x in pnl if x < 0), Decimal(0))
        multiplier = result.config.contract_multiplier
        leverage = [
            abs(p.position) * p.close * multiplier / p.equity for p in points if p.equity > 0
        ]

        def rounded(value: Decimal) -> Decimal:
            return value.quantize(_PLACES)

        def optional(value: Decimal | None) -> Decimal | None:
            return None if value is None else rounded(value)

        profit = result.final_equity - start
        in_market = sum(1 for p in points if p.position)
        return Metrics(
            net_return=rounded(profit / start),
            net_profit=rounded(profit),
            max_drawdown=rounded(max(drawdowns(values, start), default=Decimal(0))),
            sharpe=optional(sharpe),
            sortino=optional(sortino),
            profit_factor=optional(gains / losses if losses else None),
            win_rate=optional(Decimal(sum(x > 0 for x in pnl)) / len(pnl) if pnl else None),
            trade_count=len(pnl),
            exposure=rounded(Decimal(in_market) / len(points) if points else Decimal(0)),
            max_leverage=rounded(max(leverage, default=Decimal(0))),
            periods_per_year=optional(per_year),
            total_commission=rounded(sum((t.commission for t in result.trades), Decimal(0))),
            total_spread=rounded(sum((t.spread_cost for t in result.trades), Decimal(0))),
            total_slippage=rounded(sum((t.slippage_cost for t in result.trades), Decimal(0))),
            total_financing=rounded(result.financing),
        )
