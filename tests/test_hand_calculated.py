"""Six round trips worked out by hand. The arithmetic is written out in
docs/hand_calculated_example.md; the numbers below were typed from there, not from a run."""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

from helpers import Scripted

from honest_bt.costs import CostModel
from honest_bt.data import load_bars
from honest_bt.engine import BacktestConfig, BacktestResult, run_backtest
from honest_bt.orders import Target

SHORT = Target(-10, stop_loss=108, take_profit=100)
LONG_LIMIT = Target(10, limit=100, stop_loss=95, take_profit=104)
LONG_STOPPED = Target(10, stop_loss=97)

SIGNALS = [
    D(10), D(10), D(0),  # 01-03 Jan
    SHORT, SHORT, SHORT,  # 04-06
    LONG_LIMIT, LONG_LIMIT,  # 07-08
    D(0), Target(5, stop=106), D(10), D(-10), D(0),  # 09-13
    LONG_STOPPED, LONG_STOPPED, D(0),  # 14-16
]  # fmt: skip


def run() -> BacktestResult:
    costs = CostModel(
        commission_bps=D(10),
        spread=D("0.20"),
        slippage=D("0.05"),
        financing_long=D("0.0365"),
    )
    bars = load_bars(Path(__file__).parent / "fixtures" / "hand_calculated.csv")
    return run_backtest(bars, Scripted(SIGNALS), BacktestConfig(D(10_000), costs))


def test_every_fill_matches_the_hand_calculation() -> None:
    fills = [
        (t.ts.day, t.side.value, t.qty, t.price, t.commission, t.reason.value) for t in run().trades
    ]
    assert fills == [
        (2, "buy", D(10), D("100.15"), D("1.0015"), "market"),
        (4, "sell", D(10), D("105.85"), D("1.0585"), "market"),
        (5, "sell", D(10), D("104.85"), D("1.0485"), "market"),
        (6, "buy", D(10), D("108.15"), D("1.0815"), "stop_loss"),
        (8, "buy", D(10), D("100.00"), D("1.0000"), "limit"),
        (9, "sell", D(10), D("104.00"), D("1.0400"), "take_profit"),
        (11, "buy", D(5), D("106.15"), D("0.53075"), "stop"),
        (12, "buy", D(5), D("107.15"), D("0.53575"), "market"),
        (13, "sell", D(20), D("103.85"), D("2.0770"), "market"),
        (14, "buy", D(10), D("100.15"), D("1.0015"), "market"),
        (15, "buy", D(10), D("99.15"), D("0.9915"), "market"),
        (16, "sell", D(10), D("94.85"), D("0.9485"), "stop_loss"),
    ]


def test_every_round_trip_matches_the_hand_calculation() -> None:
    trips = [
        (t.direction, t.gross_pnl, t.commission, t.financing, t.net_pnl) for t in run().round_trips
    ]
    assert trips == [
        ("long", D("57.00"), D("2.06"), D("0.208"), D("54.732")),
        ("short", D("-33.00"), D("2.13"), D(0), D("-35.13")),
        ("long", D("40.00"), D("2.04"), D("0.101"), D("37.859")),
        ("long", D("-28.00"), D("2.105"), D("0.158"), D("-30.263")),
        ("short", D("37.00"), D("2.04"), D(0), D("34.96")),
        ("long", D("-43.00"), D("1.94"), D("0.0995"), D("-45.0395")),
    ]


def test_totals_match_the_hand_calculation() -> None:
    result = run()
    assert result.final_equity == D("10017.1185")
    assert sum(t.commission for t in result.trades) == D("12.315")
    assert sum(t.spread_cost for t in result.trades) == D("12.00")
    assert sum(t.slippage_cost for t in result.trades) == D("5.00")
    assert result.financing == D("0.5665")
    assert result.open_position is None
