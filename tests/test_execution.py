"""Execution rules, including a comparison with an independent price-path simulator."""

from __future__ import annotations

import copy
import pickle
from decimal import Decimal as D
from itertools import pairwise

import pytest
from helpers import T0, Scripted, make_bars
from hypothesis import given, settings
from hypothesis import strategies as st

from honest_bt.costs import CostModel
from honest_bt.data import Bar, generate_bars
from honest_bt.engine import BacktestConfig, run_backtest
from honest_bt.execution import simulate_bar
from honest_bt.orders import OrderStatus, Signal, Target

FREE = CostModel()


def fills(
    position: int, target: Target, ohlc: tuple[int, int, int, int], costs: CostModel = FREE
) -> list[tuple[str, D, D]]:
    signal = Signal(T0, D(target), target.limit, target.stop, target.stop_loss, target.take_profit)
    bar = Bar(T0, "X", *map(D, ohlc), D(1))  # type: ignore[call-arg]
    outcome = simulate_bar(D(position), signal, bar, costs)
    return [(f.reason.value, f.qty, f.price) for f in outcome.fills]


@pytest.mark.parametrize(
    ("position", "target", "ohlc", "expected"),
    [
        # Limit: must trade through, a touch is not a fill; a better open is used.
        (0, Target(1, limit=95), (100, 101, 95, 100), []),
        (0, Target(1, limit=95), (100, 101, 94, 100), [("limit", 1, 95)]),
        (0, Target(1, limit=95), (93, 96, 92, 95), [("limit", 1, 93)]),
        (0, Target(-1, limit=105), (100, 106, 99, 100), [("limit", -1, 105)]),
        # Stop: a touch triggers; a gap fills at the worse open.
        (0, Target(1, stop=105), (100, 105, 99, 100), [("stop", 1, 105)]),
        (0, Target(1, stop=105), (107, 108, 106, 107), [("stop", 1, 107)]),
        (0, Target(-1, stop=95), (100, 101, 95, 96), [("stop", -1, 95)]),
        # Both protective levels inside the bar: the loss wins.
        (1, Target(1, stop_loss=95, take_profit=105), (100, 110, 90, 109), [("stop_loss", -1, 95)]),
        (1, Target(1, stop_loss=95, take_profit=105), (100, 110, 96, 99),
         [("take_profit", -1, 105)]),
        # Gaps: the stop fills worse, the limit fills better.
        (1, Target(1, stop_loss=95), (90, 99, 89, 98), [("stop_loss", -1, 90)]),
        (1, Target(1, take_profit=105), (108, 109, 90, 98), [("take_profit", -1, 108)]),
        # Limit entry, target inside the same bar: only the close can prove the order of events.
        (0, Target(1, limit=95, take_profit=105), (100, 106, 94, 100), [("limit", 1, 95)]),
        (0, Target(1, limit=95, take_profit=105), (100, 107, 94, 106),
         [("limit", 1, 95), ("take_profit", -1, 105)]),
        # Stop entry passes through its price on the way to the target: that order is certain.
        (0, Target(1, stop=103, take_profit=105), (100, 106, 99, 100),
         [("stop", 1, 103), ("take_profit", -1, 105)]),
        (0, Target(1, stop=103, stop_loss=98), (100, 106, 97, 105),
         [("stop", 1, 103), ("stop_loss", -1, 98)]),
        # Scale-in and stop loss in one bar: the larger position is stopped.
        (1, Target(2, stop=103, stop_loss=98), (100, 104, 97, 100),
         [("stop", 1, 103), ("stop_loss", -2, 98)]),
        # Scale-in limit and take profit: the extra winner is not granted.
        (1, Target(2, limit=98, take_profit=105), (100, 106, 97, 100), [("take_profit", -1, 105)]),
        # Scale-out limit and stop loss: the full position is stopped.
        (2, Target(1, limit=104, stop_loss=98), (100, 105, 97, 100), [("stop_loss", -2, 98)]),
    ],
)  # fmt: skip
def test_rules(
    position: int,
    target: Target,
    ohlc: tuple[int, int, int, int],
    expected: list[tuple[str, int, int]],
) -> None:
    assert fills(position, target, ohlc) == expected


def test_limit_needs_the_ask_not_the_mid_to_trade_through() -> None:
    wide = CostModel(spread=D(4))
    assert fills(0, Target(1, limit=95), (100, 101, 93, 100), wide) == []
    assert fills(0, Target(1, limit=95), (100, 101, 92, 100), wide) == [("limit", 1, 95)]


def _walk(position: int, t: Target, path: list[int]) -> D:
    """Independent model: move one price unit at a time along a known path, no costs.

    Uses only 'did the price just get here' logic. Returns cash + position * close.
    """
    way = 1 if t > 0 else -1 if t < 0 else 0
    pos, cash = D(position), D(0)
    pending = pos != t
    done = False
    points = [path[0]]
    for a, b in pairwise(path):
        step = 1 if b > a else -1
        points.extend(range(a + step, b + step, step))

    for n, price in enumerate(points):
        p = D(price)
        if done:
            break
        if pending:
            side = 1 if t > pos else -1
            at: D | None = None
            if t.limit is None and t.stop is None:
                at = p
            elif t.limit is not None and side * (t.limit - p) > 0:
                at = p if n == 0 else t.limit
            elif t.stop is not None and side * (p - t.stop) >= 0:
                at = p
            if at is not None:
                cash -= (t - pos) * at
                pos, pending = D(t), False
        if way and pos * way > 0:
            if t.stop_loss is not None and way * (t.stop_loss - p) >= 0:
                cash, pos, done = cash + pos * p, D(0), True
            elif t.take_profit is not None and way * (p - t.take_profit) > 0:
                at = p if n == 0 else t.take_profit
                cash, pos, done = cash + pos * at, D(0), True
    return cash + pos * path[-1]


@st.composite
def _cases(draw: st.DrawFn) -> tuple[int, Target, tuple[int, int, int, int]]:
    price = st.integers(90, 110)
    o, c = draw(price), draw(price)
    high = draw(st.integers(max(o, c), 112))
    low = draw(st.integers(88, min(o, c)))
    position, target = draw(st.integers(-2, 2)), draw(st.integers(-2, 2))
    kind = draw(st.sampled_from(["market", "limit", "stop"]))
    # Even levels at least two apart: the walker moves in whole units.
    a, b, d = sorted(draw(st.lists(st.integers(43, 57), min_size=3, max_size=3, unique=True)))
    loss, profit = (a * 2, d * 2) if target > 0 else (d * 2, a * 2)
    kwargs: dict[str, int] = {} if kind == "market" else {kind: b * 2}
    if target:
        if draw(st.booleans()):
            kwargs["stop_loss"] = loss
        if draw(st.booleans()):
            kwargs["take_profit"] = profit
    return position, Target(target, **kwargs), (o, high, low, c)


@settings(max_examples=3000, deadline=None)
@given(_cases())
def test_engine_result_is_the_worst_path_that_can_really_happen(
    case: tuple[int, Target, tuple[int, int, int, int]],
) -> None:
    """Compare with every order of high and low, with and without a first visit to the entry."""
    position, target, (o, h, low, c) = case
    got = D(0)
    pos = D(position)
    for _, qty, price in fills(position, target, (o, h, low, c)):
        got -= qty * price
        pos += qty
    got += pos * c
    paths = [[o, h, low, c], [o, low, h, c]]
    entry = target.limit or target.stop
    if entry is not None and low < entry < h:
        # A limit needs a trade through its price, so go one unit beyond where there is room.
        beyond = int(entry) + (0 if target.stop else 1 if target < position else -1)
        paths += [[o, beyond, *path[1:]] for path in paths]
    assert got == min(_walk(position, target, path) for path in paths)


# ------------------------------------------------------------------------- engine behaviour


def test_signal_fills_at_the_next_open_never_on_its_own_bar() -> None:
    bars = make_bars((10, 11, 9, 10), (20, 21, 19, 20))
    result = run_backtest(bars, Scripted([D(1)]))
    assert [(t.ts, t.price) for t in result.trades] == [(bars[1].ts, D(20))]
    assert result.equity[0].position == 0


def test_no_reentry_after_a_stop_until_the_direction_changes() -> None:
    flat = (100, 101, 99, 100)
    bars = make_bars(flat, flat, (100, 101, 90, 100), flat, flat, flat, flat, flat)
    long = Target(1, stop_loss=95)
    result = run_backtest(bars, Scripted([long, long, long, long, D(0), long]))
    assert [(t.ts.day, t.reason.value) for t in result.trades] == [
        (2, "market"),
        (3, "stop_loss"),
        (7, "market"),
    ]


def test_order_log_records_unfilled_and_cancelled_orders() -> None:
    flat = (100, 101, 99, 100)
    bars = make_bars(flat, flat, flat, (100, 101, 90, 95))
    answers = [Target(1, limit=50), D(1), Target(2, stop=105, stop_loss=95)]
    orders = run_backtest(bars, Scripted(answers)).orders
    assert [(o.type.value, o.status) for o in orders] == [
        ("limit", OrderStatus.EXPIRED),
        ("market", OrderStatus.FILLED),
        ("stop", OrderStatus.CANCELLED),
        ("stop_loss", OrderStatus.FILLED),
    ]


def test_run_stops_when_equity_is_gone() -> None:
    bars = make_bars((100, 100, 100, 100), (100, 100, 100, 100), (50, 50, 50, 50), (99, 99, 99, 99))
    result = run_backtest(bars, Scripted([D(10)]), BacktestConfig(initial_cash=D(100)))
    assert result.ruined_at == bars[2].ts
    assert len(result.equity) == 3


def test_flatten_at_end_pays_costs() -> None:
    bars = make_bars((100, 100, 100, 100), (100, 100, 100, 100), (100, 100, 100, 100))
    costs = CostModel(spread=D(2), commission_min=D(3))
    config = BacktestConfig(costs=costs, flatten_at_end=True)
    result = run_backtest(bars, Scripted([D(1)]), config)
    assert result.final_equity == 10_000 - 2 - 6
    assert result.open_position is None


@pytest.mark.parametrize("bad", [1, 1.0, None, "1", True])
def test_wrong_return_type(bad: object) -> None:
    bars = make_bars((1, 1, 1, 1))
    with pytest.raises(TypeError, match="Decimal"):
        run_backtest(bars, Scripted([bad]))  # type: ignore[list-item]


def test_non_finite_target() -> None:
    with pytest.raises(ValueError, match="NaN"):
        run_backtest(make_bars((1, 1, 1, 1)), Scripted([D("NaN")]))


# ------------------------------------------------------------------------- Target


def test_target_is_a_decimal_and_survives_copy_and_pickle() -> None:
    target = Target("1.5", limit=10, stop_loss="9.5")
    assert isinstance(target, D)
    assert target == D("1.5")
    for clone in (copy.copy(target), copy.deepcopy(target), pickle.loads(pickle.dumps(target))):
        assert repr(clone) == "Target(1.5, limit=10, stop_loss=9.5)"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"value": 1, "limit": 10, "stop": 11},
        {"value": 0, "stop_loss": 10},
        {"value": 1, "limit": 10, "stop_loss": 10},
        {"value": 1, "limit": 10, "take_profit": 9},
        {"value": -1, "stop_loss": 9, "take_profit": 10},
        {"value": 1, "limit": 0},
    ],
)
def test_target_rejects_impossible_levels(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        Target(**kwargs)


@pytest.mark.parametrize("kwargs", [{"value": 1.5}, {"value": 1, "limit": 1.5}])
def test_target_rejects_floats(kwargs: dict[str, float]) -> None:
    with pytest.raises(TypeError, match="float"):
        Target(**kwargs)  # type: ignore[arg-type]


# ------------------------------------------------------------------------- ledger


@settings(max_examples=60, deadline=None)
@given(
    seed=st.integers(0, 10_000),
    targets=st.lists(st.integers(-3, 3), min_size=5, max_size=40),
    commission=st.integers(0, 30),
    spread=st.integers(0, 30),
    financing=st.integers(-10, 10),
    flatten=st.booleans(),
)
def test_accounting_identities(
    seed: int, targets: list[int], commission: int, spread: int, financing: int, flatten: bool
) -> None:
    costs = CostModel(
        commission_bps=D(commission),
        spread_bps=D(spread),
        slippage_bps=D(3),
        financing_long=D(financing) / 100,
    )
    config = BacktestConfig(costs=costs, contract_multiplier=D(7), flatten_at_end=flatten)
    result = run_backtest(generate_bars(40, seed=seed), Scripted([D(t) for t in targets]), config)
    tiny = D("1e-20")  # the test itself adds up at the default 28 digits
    trips = [*result.round_trips, *([result.open_position] if result.open_position else [])]
    pnl = result.final_equity - config.initial_cash
    assert abs(sum((t.net_pnl for t in trips), D(0)) - pnl) < tiny
    assert abs(sum(t.commission for t in trips) - sum(t.commission for t in result.trades)) < tiny
    signed = sum(t.qty if t.side == "buy" else -t.qty for t in result.trades)
    assert signed == result.equity[-1].position
    for point in result.equity:
        marked = point.cash + point.position * point.close * 7
        assert abs(point.equity - marked) < D("1e-20")


def test_zero_cost_and_costly_runs_differ_by_exactly_the_costs() -> None:
    bars = generate_bars(200, seed=9)
    script = Scripted([D((i // 7) % 3 - 1) for i in range(200)])
    costs = CostModel(commission_bps=D(5), spread=D("0.1"), slippage=D("0.02"))
    free = run_backtest(bars, script)
    costly = run_backtest(
        bars,
        script,
        BacktestConfig(costs=costs),
    )
    paid = sum(t.commission + t.spread_cost + t.slippage_cost for t in costly.trades)
    assert free.final_equity - costly.final_equity == paid
    assert paid > 0
