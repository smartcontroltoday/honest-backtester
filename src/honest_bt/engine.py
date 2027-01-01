"""The event loop and the ledger.

For every bar, in this order: charge financing for the time since the previous bar, execute the
instructions given at the previous close, mark equity at this close, and only then append the bar
to the strategy's feed and ask for the next decision. The feed is the only data the strategy is
given, and it never contains a bar that has not closed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import NamedTuple

from honest_bt.costs import CostModel
from honest_bt.data import Bar, Bars
from honest_bt.execution import Fill, market_fill, sign, simulate_bar
from honest_bt.orders import (
    Order,
    OrderStatus,
    Reason,
    RoundTrip,
    Side,
    Signal,
    Strategy,
    Target,
    Trade,
)

_ZERO = Decimal(0)


def engine_context(prec: int = 50) -> Context:
    """A fresh decimal context, so results do not depend on the caller's settings."""
    return Context(
        prec=prec,
        rounding=ROUND_HALF_EVEN,
        traps=[DivisionByZero, InvalidOperation, Overflow],
    )


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    """``contract_multiplier`` converts units x price into money (100 for a 100 oz lot).

    ``flatten_at_end`` closes an open position at the last close, paying market costs. It is off
    by default: an open position is then marked at the last close and reported as open.
    """

    initial_cash: Decimal = Decimal(10_000)
    costs: CostModel = field(default_factory=CostModel)
    contract_multiplier: Decimal = Decimal(1)
    flatten_at_end: bool = False

    def __post_init__(self) -> None:
        for name in ("initial_cash", "contract_multiplier"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a finite Decimal > 0, got {value!r}")


class EquityPoint(NamedTuple):
    """Account state at the CLOSE of the bar that opened at ``ts``."""

    ts: datetime
    equity: Decimal
    cash: Decimal
    position: Decimal
    close: Decimal


@dataclass(frozen=True, slots=True)
class BacktestResult:
    symbol: str
    config: BacktestConfig
    data_fingerprint: str
    equity: tuple[EquityPoint, ...]
    signals: tuple[Signal, ...]
    orders: tuple[Order, ...]
    trades: tuple[Trade, ...]
    round_trips: tuple[RoundTrip, ...]
    open_position: RoundTrip | None
    financing: Decimal
    ruined_at: datetime | None  # equity reached zero here and the run stopped

    @property
    def final_equity(self) -> Decimal:
        return self.equity[-1].equity if self.equity else self.config.initial_cash


@dataclass(slots=True)
class _Trip:
    way: int
    entry_ts: datetime
    entry_index: int
    entry_reason: Reason
    qty_in: Decimal = _ZERO
    value_in: Decimal = _ZERO
    qty_out: Decimal = _ZERO
    value_out: Decimal = _ZERO
    max_qty: Decimal = _ZERO
    commission: Decimal = _ZERO
    financing: Decimal = _ZERO


class _Ledger:
    """Cash, position and round trips. Exact: averages are derived, never accumulated."""

    def __init__(self, symbol: str, config: BacktestConfig) -> None:
        self.symbol = symbol
        self.costs = config.costs
        self.multiplier = config.contract_multiplier
        self.cash = config.initial_cash
        self.position = _ZERO
        self.financing = _ZERO
        self.trades: list[Trade] = []
        self.round_trips: list[RoundTrip] = []
        self.trip: _Trip | None = None

    def equity(self, price: Decimal) -> Decimal:
        return self.cash + self.position * price * self.multiplier

    def charge_financing(self, previous: Bar, bar: Bar) -> None:
        if self.trip is None:
            return
        notional = self.position * previous.close * self.multiplier
        cost = self.costs.financing(notional, bar.ts - previous.ts)
        self.cash -= cost
        self.financing += cost
        self.trip.financing += cost

    def apply(self, fill: Fill, bar: Bar, index: int) -> None:
        qty = abs(fill.qty)
        commission = self.costs.commission(qty, fill.price, self.multiplier)
        self.cash -= fill.qty * fill.price * self.multiplier + commission
        self.trades.append(
            Trade(
                trade_id=len(self.trades) + 1,
                symbol=self.symbol,
                side=Side.BUY if fill.qty > 0 else Side.SELL,
                qty=qty,
                price=fill.price,
                ts=bar.ts,
                commission=commission,
                reason=fill.reason,
                spread_cost=fill.half_spread * qty * self.multiplier,
                slippage_cost=fill.slippage * qty * self.multiplier,
            )
        )
        closing = min(qty, abs(self.position)) if self.position * fill.qty < 0 else _ZERO
        opening = qty - closing
        closing_commission = commission * closing / qty
        self.position += fill.qty
        if closing:
            assert self.trip is not None
            self.trip.qty_out += closing
            self.trip.value_out += closing * fill.price
            self.trip.commission += closing_commission
            if self.trip.qty_out == self.trip.qty_in:
                self.round_trips.append(self._summary(self.trip, index, bar.ts, fill.reason))
                self.trip = None
        if opening:
            if self.trip is None:
                self.trip = _Trip(sign(fill.qty), bar.ts, index, fill.reason)
            self.trip.qty_in += opening
            self.trip.value_in += opening * fill.price
            self.trip.commission += commission - closing_commission
            self.trip.max_qty = max(self.trip.max_qty, abs(self.position))

    def open_summary(self, bar: Bar, index: int) -> RoundTrip | None:
        if self.trip is None:
            return None
        return self._summary(self.trip, index, None, None, mark=bar.close)

    def _summary(
        self,
        trip: _Trip,
        index: int,
        exit_ts: datetime | None,
        exit_reason: Reason | None,
        mark: Decimal = _ZERO,
    ) -> RoundTrip:
        remaining = trip.qty_in - trip.qty_out
        proceeds = trip.value_out + remaining * mark
        gross = trip.way * (proceeds - trip.value_in) * self.multiplier
        return RoundTrip(
            direction="long" if trip.way > 0 else "short",
            entry_ts=trip.entry_ts,
            exit_ts=exit_ts,
            max_qty=trip.max_qty,
            avg_entry_price=trip.value_in / trip.qty_in,
            avg_exit_price=trip.value_out / trip.qty_out if exit_ts is not None else None,
            gross_pnl=gross,
            commission=trip.commission,
            financing=trip.financing,
            net_pnl=gross - trip.commission - trip.financing,
            bars_held=index - trip.entry_index,
            entry_reason=trip.entry_reason,
            exit_reason=exit_reason,
        )


def _ask(strategy: Strategy, history: Bars, ts: datetime) -> Signal:
    """Call the strategy and take an immutable copy of its answer."""
    with localcontext(engine_context(28)):
        answer = strategy.on_bar(history)
    if not isinstance(answer, Decimal):
        raise TypeError(
            f"on_bar must return a Decimal target position, got {type(answer).__name__}"
        )
    target = Decimal(answer)
    if not target.is_finite():
        raise ValueError(f"on_bar returned {answer} at {ts.isoformat()}")
    if isinstance(answer, Target):
        # Rebuild it: this validates prices a strategy may have assigned after construction.
        t = Target(
            target,
            limit=answer.limit,
            stop=answer.stop,
            stop_loss=answer.stop_loss,
            take_profit=answer.take_profit,
        )
        return Signal(ts, target, t.limit, t.stop, t.stop_loss, t.take_profit)
    return Signal(ts, target)


def run_backtest(
    bars: Bars,
    strategy: Strategy,
    config: BacktestConfig | None = None,
    *,
    trade_from: datetime | None = None,
) -> BacktestResult:
    """Run ``strategy`` over ``bars``.

    A decision taken at the close of bar t is executed no earlier than the open of bar t+1.
    Bars before ``trade_from`` are warm-up: the strategy sees them, but its decisions are
    discarded and equity is not recorded. The first decision that counts is the one at the close
    of the first bar with ``ts >= trade_from``.

    After a stop loss or take profit the engine stays flat until the strategy's target changes
    direction or goes to zero; otherwise "still long" would re-enter at the next open.
    """
    config = config or BacktestConfig()
    if not len(bars):
        raise ValueError("no bars")
    with localcontext(engine_context()):
        return _run(bars, strategy, config, trade_from)


def _run(
    bars: Bars, strategy: Strategy, config: BacktestConfig, trade_from: datetime | None
) -> BacktestResult:
    ledger = _Ledger(bars.symbol, config)
    feed: list[Bar] = []  # everything the strategy can ever see
    equity: list[EquityPoint] = []
    signals: list[Signal] = []
    orders: list[Order] = []
    working: Signal | None = None
    latch = 0  # direction in which re-entry is blocked after a protective exit
    ruined_at: datetime | None = None
    previous: Bar | None = None
    last_index = len(bars) - 1

    for index, bar in enumerate(bars):
        live = trade_from is None or bar.ts >= trade_from
        if previous is not None:
            ledger.charge_financing(previous, bar)

        if working is not None:
            way = sign(working.target)
            if latch and way != latch:
                latch = 0
            if not latch:
                outcome = simulate_bar(ledger.position, working, bar, config.costs)
                if outcome.entry_status is not None:
                    limit_or_stop = working.limit if working.limit is not None else working.stop
                    orders.append(
                        Order(
                            order_id=len(orders) + 1,
                            signal_ts=working.ts,
                            active_ts=bar.ts,
                            side=Side.BUY if outcome.entry_qty > 0 else Side.SELL,
                            qty=abs(outcome.entry_qty),
                            type=Reason.LIMIT
                            if working.limit is not None
                            else Reason.STOP
                            if working.stop is not None
                            else Reason.MARKET,
                            price=limit_or_stop,
                            status=outcome.entry_status,
                        )
                    )
                for fill in outcome.fills:
                    ledger.apply(fill, bar, index)
                    if fill.reason in (Reason.STOP_LOSS, Reason.TAKE_PROFIT):
                        latch = way
                        orders.append(
                            Order(
                                order_id=len(orders) + 1,
                                signal_ts=working.ts,
                                active_ts=bar.ts,
                                side=Side.BUY if fill.qty > 0 else Side.SELL,
                                qty=abs(fill.qty),
                                type=fill.reason,
                                price=working.stop_loss
                                if fill.reason is Reason.STOP_LOSS
                                else working.take_profit,
                                status=OrderStatus.FILLED,
                            )
                        )

        if index == last_index and config.flatten_at_end and ledger.position:
            exit_fill = market_fill(-ledger.position, bar.close, Reason.END_OF_RUN, config.costs)
            ledger.apply(exit_fill, bar, index)

        if live:
            value = ledger.equity(bar.close)
            equity.append(EquityPoint(bar.ts, value, ledger.cash, ledger.position, bar.close))
            if value <= 0:
                ruined_at = bar.ts
                break

        feed.append(bar)
        signal = _ask(strategy, Bars._view(feed, len(feed)), bar.ts)
        if live:
            signals.append(signal)
            working = signal
        previous = bar

    return BacktestResult(
        symbol=bars.symbol,
        config=config,
        data_fingerprint=bars.fingerprint(),
        equity=tuple(equity),
        signals=tuple(signals),
        orders=tuple(orders),
        trades=tuple(ledger.trades),
        round_trips=tuple(ledger.round_trips),
        open_position=ledger.open_summary(bar, index),
        financing=ledger.financing,
        ruined_at=ruined_at,
    )
