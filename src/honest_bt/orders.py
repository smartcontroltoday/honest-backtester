"""What a strategy returns and what the engine records about it."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import Any, NamedTuple, Protocol, Self

from honest_bt.data import Bars


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class Reason(StrEnum):
    """Order type, or for protective exits the level that caused the fill."""

    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LOSS = "stop_loss"
    TAKE_PROFIT = "take_profit"
    END_OF_RUN = "end_of_run"


class OrderStatus(StrEnum):
    FILLED = "filled"
    EXPIRED = "expired"  # the bar ended without reaching the price
    CANCELLED = "cancelled"  # a protective exit came first


def _price(value: Decimal | int | str | None, name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, float):
        raise TypeError(f"{name} must be a Decimal, int or str, not float")
    price = Decimal(value)
    if not price.is_finite() or price <= 0:
        raise ValueError(f"{name} must be a finite price > 0, got {value}")
    return price


class Target(Decimal):
    """A target position in signed units, optionally with prices for getting there.

    ``Target`` IS a ``Decimal``, so the plain contract "return the target position" is unchanged:
    ``return Decimal(1)`` means "be long 1 unit, by market order at the next open".

    limit        reach the target with a limit order at this price
    stop         reach the target with a stop (breakout) order at this price
    stop_loss    protective stop for a position in the direction of the target
    take_profit  protective limit for a position in the direction of the target

    Every return value replaces all previous instructions: an order works for one bar, so return
    it again to keep it working. Arithmetic on a ``Target`` gives a plain ``Decimal`` without
    prices, so build the ``Target`` last.
    """

    __slots__ = ("limit", "stop", "stop_loss", "take_profit")

    limit: Decimal | None
    stop: Decimal | None
    stop_loss: Decimal | None
    take_profit: Decimal | None

    def __new__(
        cls,
        value: Decimal | int | str,
        *,
        limit: Decimal | int | str | None = None,
        stop: Decimal | int | str | None = None,
        stop_loss: Decimal | int | str | None = None,
        take_profit: Decimal | int | str | None = None,
    ) -> Self:
        if isinstance(value, float):
            raise TypeError("target must be a Decimal, int or str, not float")
        self = super().__new__(cls, value)
        self.limit = _price(limit, "limit")
        self.stop = _price(stop, "stop")
        self.stop_loss = _price(stop_loss, "stop_loss")
        self.take_profit = _price(take_profit, "take_profit")
        if self.limit is not None and self.stop is not None:
            raise ValueError("use either limit or stop, not both (stop-limit is not supported)")
        protected = self.stop_loss is not None or self.take_profit is not None
        if protected and not self:
            raise ValueError("stop_loss/take_profit need a non-zero target")
        # Along the trade direction the levels must be ordered: stop_loss < entry < take_profit.
        entry = self.limit if self.limit is not None else self.stop
        levels = [p for p in (self.stop_loss, entry, self.take_profit) if p is not None]
        if self < 0:
            levels.reverse()
        if self and any(a >= b for a, b in pairwise(levels)):
            raise ValueError(
                "levels must satisfy stop_loss < entry < take_profit for a long target "
                "and the reverse for a short one"
            )
        return self

    def _prices(self) -> dict[str, Decimal | None]:
        return {name: getattr(self, name) for name in Target.__slots__}

    # Decimal's own copy and pickle support would silently drop the prices.
    def __copy__(self) -> Self:
        return self

    def __deepcopy__(self, memo: Any, /) -> Self:
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        return (_rebuild_target, (str(self), self._prices()))

    def __repr__(self) -> str:
        prices = "".join(f", {k}={v}" for k, v in self._prices().items() if v is not None)
        return f"Target({self}{prices})"


def _rebuild_target(value: str, prices: dict[str, Decimal | None]) -> Target:
    return Target(value, **prices)


class Strategy(Protocol):
    """Anything with ``on_bar``. ``history`` holds closed bars only; ``history[-1]`` is newest."""

    def on_bar(self, history: Bars, /) -> Decimal:
        """Return the desired position in signed units after seeing the bar that just closed."""
        ...


class Signal(NamedTuple):
    """The engine's immutable copy of one strategy decision, taken at the close of bar ``ts``."""

    ts: datetime
    target: Decimal
    limit: Decimal | None = None
    stop: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None


class Order(NamedTuple):
    """One row per entry/adjustment order and one per protective exit that was triggered."""

    order_id: int
    signal_ts: datetime
    active_ts: datetime  # the bar in which the order worked
    side: Side
    qty: Decimal
    type: Reason
    price: Decimal | None
    status: OrderStatus


class Trade(NamedTuple):
    """One execution. The first seven fields are the shared Trades contract.

    ``ts`` is the open time of the bar in which the fill happened: bar data cannot say more.
    ``price`` already includes spread and slippage; the two cost fields show how much.
    """

    trade_id: int
    symbol: str
    side: Side
    qty: Decimal
    price: Decimal
    ts: datetime
    commission: Decimal
    reason: Reason
    spread_cost: Decimal
    slippage_cost: Decimal


class RoundTrip(NamedTuple):
    """From flat to flat (or to a reversal), including scale-ins and partial exits.

    ``net_pnl = gross_pnl - commission - financing``. Spread and slippage are inside the prices
    and therefore inside ``gross_pnl``. For a position still open at the end, ``exit_ts``,
    ``avg_exit_price`` and ``exit_reason`` are ``None`` and the PnL is marked at the last close.
    """

    direction: str  # "long" or "short"
    entry_ts: datetime
    exit_ts: datetime | None
    max_qty: Decimal
    avg_entry_price: Decimal
    avg_exit_price: Decimal | None
    gross_pnl: Decimal
    commission: Decimal
    financing: Decimal
    net_pnl: Decimal
    bars_held: int
    entry_reason: Reason
    exit_reason: Reason | None
