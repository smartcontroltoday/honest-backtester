"""What happens inside one bar. Pure functions, no state.

A bar gives four prices and not their order. Whenever the order matters and the bar cannot
settle it, the outcome that is worse for the account is taken:

* stop loss and take profit both inside the bar -> the stop loss fills;
* a scale-in and the stop loss both reached -> the scale-in fills first, then everything stops;
* a take profit after a limit entry in the same bar counts only if the close proves it.

Fill prices: market and stop orders pay half the spread plus slippage. Limit orders pay half the
spread and no slippage, and need the market to trade THROUGH the price; a touch is not a fill.
An order that is already triggered at the open fills at the open.
"""

from __future__ import annotations

from decimal import Decimal
from typing import NamedTuple

from honest_bt.costs import CostModel
from honest_bt.data import Bar
from honest_bt.orders import OrderStatus, Reason, Signal


class Fill(NamedTuple):
    qty: Decimal  # signed: positive buys
    price: Decimal
    reason: Reason
    half_spread: Decimal  # per unit, already inside price
    slippage: Decimal  # per unit, already inside price


class BarOutcome(NamedTuple):
    fills: tuple[Fill, ...]
    entry_qty: Decimal  # signed size of the entry/adjustment order, 0 if none was needed
    entry_status: OrderStatus | None


def sign(value: Decimal) -> int:
    return (value > 0) - (value < 0)


def market_fill(qty: Decimal, mid: Decimal, reason: Reason, costs: CostModel) -> Fill:
    half, slip = costs.half_spread(mid), costs.slippage_at(mid)
    return Fill(qty, mid + sign(qty) * (half + slip), reason, half, slip)


def simulate_bar(position: Decimal, signal: Signal, bar: Bar, costs: CostModel) -> BarOutcome:
    """Work the instructions of ``signal`` (given at the previous close) through ``bar``."""
    target = signal.target
    delta = target - position
    side = sign(delta)  # direction of the entry/adjustment order
    way = sign(target)  # direction protected by stop_loss / take_profit
    kind = (
        Reason.LIMIT
        if signal.limit is not None
        else Reason.STOP
        if signal.stop is not None
        else Reason.MARKET
    )
    fills: list[Fill] = []
    status: OrderStatus | None = OrderStatus.EXPIRED if side else None

    def touch(mid: Decimal, direction: int) -> Decimal:
        """Best price available to a passive order: ask for a buyer, bid for a seller."""
        return mid + direction * costs.half_spread(mid)

    def limit_fill(qty: Decimal, price: Decimal, reason: Reason) -> Fill:
        return Fill(qty, price, reason, costs.half_spread(price), Decimal(0))

    def enter(fill: Fill) -> None:
        nonlocal position, status
        fills.append(fill)
        position = target
        status = OrderStatus.FILLED

    def leave(fill: Fill) -> BarOutcome:
        fills.append(fill)
        final = OrderStatus.CANCELLED if status is OrderStatus.EXPIRED else status
        return BarOutcome(tuple(fills), delta, final)

    def limit_reached(price: Decimal, mid: Decimal, direction: int) -> bool:
        return direction * (price - touch(mid, direction)) > 0

    # --- 1. The open: the one moment whose price is known without guessing.
    if side:
        if kind is Reason.MARKET:
            enter(market_fill(delta, bar.open, kind, costs))
        elif signal.limit is not None and limit_reached(signal.limit, bar.open, side):
            enter(limit_fill(delta, touch(bar.open, side), kind))
        elif signal.stop is not None and side * (bar.open - signal.stop) >= 0:
            enter(market_fill(delta, bar.open, kind, costs))

    loss, profit = signal.stop_loss, signal.take_profit
    held_from_open = position * way > 0
    if held_from_open:
        if loss is not None and way * (loss - bar.open) >= 0:
            return leave(market_fill(-position, bar.open, Reason.STOP_LOSS, costs))
        if profit is not None and limit_reached(profit, bar.open, -way):
            return leave(limit_fill(-position, touch(bar.open, -way), Reason.TAKE_PROFIT))

    # --- 2. Inside the bar: which levels does the range reach?
    entry: Fill | None = None
    if status is OrderStatus.EXPIRED:
        if signal.limit is not None:
            if limit_reached(signal.limit, bar.low if side > 0 else bar.high, side):
                entry = limit_fill(delta, signal.limit, kind)
        elif signal.stop is not None:
            extreme = bar.high if side > 0 else bar.low
            if side * (extreme - signal.stop) >= 0:
                entry = market_fill(delta, signal.stop, kind, costs)
    adverse, favourable = (bar.low, bar.high) if way > 0 else (bar.high, bar.low)
    loss_reached = loss is not None and way * (loss - adverse) >= 0
    profit_reached = profit is not None and limit_reached(profit, favourable, -way)

    # --- 3. Order the events, worst case first.
    adding = side == way
    if held_from_open and loss_reached:
        # A scale-out limit lies on the far side of the open, so assume the stop came first.
        # Any other entry order either lies before the stop or makes the loss bigger.
        entry_first = adding or kind is Reason.STOP
        profit_reached = False
    elif held_from_open and profit_reached:
        # A scale-in limit would only add a winning trade: assume the profit came first.
        entry_first = not adding or kind is Reason.STOP
    else:
        entry_first = True
    if entry is not None and entry_first:
        enter(entry)
    if position * way <= 0:
        return BarOutcome(tuple(fills), delta, status)

    if not held_from_open and kind is Reason.LIMIT and profit is not None:
        # The favourable extreme may have come before the entry. Only a close beyond the
        # target proves that the price went there afterwards.
        profit_reached = limit_reached(profit, bar.close, -way)
    if loss is not None and loss_reached:
        return leave(market_fill(-position, loss, Reason.STOP_LOSS, costs))
    if profit is not None and profit_reached:
        return leave(limit_fill(-position, profit, Reason.TAKE_PROFIT))
    return BarOutcome(tuple(fills), delta, status)
