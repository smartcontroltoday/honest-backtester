from __future__ import annotations

import math
import statistics
from decimal import Decimal as D

import pytest
from helpers import Scripted, make_bars

from honest_bt.costs import CostModel
from honest_bt.data import generate_bars
from honest_bt.engine import BacktestConfig, run_backtest
from honest_bt.metrics import compute_metrics, drawdowns


def flat(price: object) -> tuple[object, object, object, object]:
    return (price, price, price, price)


def test_metrics_of_a_small_run_checked_by_hand() -> None:
    # Long 1 from 100: closes 100, 110, 99, then out at 99; short 1 from 99, out at 89.
    bars = make_bars(*map(flat, (100, 100, 110, 99, 99, 89, 89)))
    script = Scripted([D(1), D(1), D(0), D(-1), D(0), D(0)])
    result = run_backtest(bars, script, BacktestConfig(initial_cash=D(100)))
    assert [p.equity for p in result.equity] == [100, 100, 110, 99, 99, 109, 109]
    m = compute_metrics(result, periods_per_year=252)
    assert m.net_return == D("0.09")
    assert m.net_profit == 9
    assert m.max_drawdown == D("0.1")  # 110 -> 99
    assert m.trade_count == 2
    assert m.win_rate == D("0.5")
    assert m.profit_factor == 10  # +10 and -1
    assert m.exposure == D("0.4285714286")  # 3 of 7 closes
    returns = [0, 0.1, -0.1, 0, 10 / 99, 0]
    mean = statistics.fmean(returns)
    assert float(m.sharpe or 0) == pytest.approx(mean / statistics.stdev(returns) * math.sqrt(252))
    assert float(m.sortino or 0) == pytest.approx(mean / math.sqrt(0.01 / 6) * math.sqrt(252))


def test_undefined_metrics_are_none_not_zero() -> None:
    m = compute_metrics(run_backtest(generate_bars(20, seed=1), Scripted([D(0)])))
    assert (m.sharpe, m.sortino, m.profit_factor, m.win_rate) == (None, None, None, None)
    assert (m.net_return, m.trade_count, m.exposure) == (0, 0, 0)


def test_profit_factor_is_undefined_without_losses() -> None:
    bars = make_bars(*map(flat, (100, 100, 110, 110)))
    m = compute_metrics(run_backtest(bars, Scripted([D(1), D(0)])))
    assert m.profit_factor is None
    assert m.win_rate == 1


def test_drawdown_counts_from_the_starting_balance() -> None:
    assert drawdowns([D(90), D(120), D(60)], D(100)) == [D("0.1"), D(0), D("0.5")]


def test_annualisation_follows_the_data() -> None:
    hourly = compute_metrics(run_backtest(generate_bars(50, seed=1), Scripted([D(1)])))
    assert hourly.periods_per_year == 8766


def test_cost_totals_and_leverage() -> None:
    bars = make_bars(*map(flat, (100, 100, 100)))
    costs = CostModel(commission_per_unit=D("0.5"), spread=D("0.2"), slippage=D("0.05"))
    config = BacktestConfig(initial_cash=D(1000), costs=costs, contract_multiplier=D(10))
    m = compute_metrics(run_backtest(bars, Scripted([D(2), D(0)]), config))
    assert (m.total_commission, m.total_spread, m.total_slippage) == (2, 4, 2)
    assert m.net_profit == -8
    assert D("2.0") < m.max_leverage < D("2.01")
