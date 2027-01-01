from __future__ import annotations

import json
from decimal import Decimal as D
from pathlib import Path

import pytest
from helpers import Scripted

from honest_bt import (
    BacktestConfig,
    Bars,
    CostModel,
    HoldoutLockedError,
    RunLog,
    compute_metrics,
    generate_bars,
    parameter_grid,
    run_backtest,
    run_holdout,
    split_holdout,
    walk_forward,
)
from honest_bt.validation import poison_future

BARS = generate_bars(300, seed=11)
CONFIG = BacktestConfig(costs=CostModel(commission_bps=D(2)))


class Momentum:
    def __init__(self, lookback: int) -> None:
        self.lookback = lookback

    def on_bar(self, history: Bars) -> D:
        if len(history) <= self.lookback:
            return D(0)
        return D(1) if history[-1].close > history[-1 - self.lookback].close else D(-1)


GRID = parameter_grid(lookback=[2, 5, 9])


def test_windows_roll_without_overlap_and_account_for_every_bar() -> None:
    result = walk_forward(BARS, Momentum, GRID, train_bars=100, test_bars=60, config=CONFIG)
    assert len(result.windows) == 3
    assert result.unused_bars == 20
    assert (result.variants_tried, result.train_runs) == (3, 9)
    for i, w in enumerate(result.windows):
        assert w.train_start == BARS[i * 60].ts
        assert w.train_end == BARS[i * 60 + 99].ts < w.test_start == BARS[i * 60 + 100].ts
        assert w.test_end == BARS[i * 60 + 159].ts
    assert [p.ts for p in result.out_of_sample.equity] == list(BARS[100:280].timestamps())


def test_best_training_variant_is_chosen_and_then_traded() -> None:
    result = walk_forward(BARS, Momentum, GRID, train_bars=100, test_bars=60, config=CONFIG)
    first = result.windows[0]
    flat = BacktestConfig(costs=CONFIG.costs, flatten_at_end=True)
    scores = {
        p["lookback"]: compute_metrics(run_backtest(BARS[:100], Momentum(**p), flat)).sharpe
        for p in GRID
    }
    assert first.train_score == max(s for s in scores.values() if s is not None)
    assert scores[first.params["lookback"]] == first.train_score


def test_parameter_choice_ignores_the_test_window() -> None:
    poisoned = poison_future(BARS, 99, D("1.05"))
    args = {"train_bars": 100, "test_bars": 60, "config": CONFIG}
    a = walk_forward(BARS[:160], Momentum, GRID, **args)  # type: ignore[arg-type]
    b = walk_forward(poisoned[:160], Momentum, GRID, **args)  # type: ignore[arg-type]
    assert a.windows[0].params == b.windows[0].params
    assert a.windows[0].train_metrics == b.windows[0].train_metrics
    assert a.out_of_sample != b.out_of_sample


def test_out_of_sample_equity_is_continuous_and_adds_up() -> None:
    oos = walk_forward(
        BARS, Momentum, GRID, train_bars=100, test_bars=60, config=CONFIG
    ).out_of_sample
    assert oos.open_position is None
    pnl = sum(t.net_pnl for t in oos.round_trips)
    assert abs(oos.final_equity - 10_000 - pnl) < D("1e-20")
    for i in (60, 120):  # a new window starts flat with the cash of the previous one
        assert oos.equity[i].position == 0
        assert oos.equity[i].equity == oos.equity[i - 1].equity
    assert [t.trade_id for t in oos.trades] == list(range(1, len(oos.trades) + 1))


def test_warmup_bars_are_seen_but_not_traded() -> None:
    result = run_backtest(BARS[:50], Momentum(5), trade_from=BARS[20].ts)
    assert result.signals[0].ts == result.equity[0].ts == BARS[20].ts
    assert result.signals[0].target != 0  # warm from the first bar
    assert result.trades[0].ts == BARS[21].ts


@pytest.mark.parametrize(
    "change", [{"grid": []}, {"train_bars": 1}, {"test_bars": 1}, {"train_bars": 299}]
)
def test_walk_forward_rejects_impossible_settings(change: dict[str, object]) -> None:
    args: dict[str, object] = {"grid": GRID, "train_bars": 100, "test_bars": 60, **change}
    with pytest.raises(ValueError):  # noqa: PT011
        walk_forward(BARS, Momentum, **args)  # type: ignore[arg-type]


# ------------------------------------------------------------------------- holdout


def test_holdout_needs_the_flag_and_is_logged(tmp_path: Path) -> None:
    research, sealed = split_holdout(BARS, fraction=D("0.2"))
    assert (len(research), len(sealed)) == (240, 60)
    log = RunLog(tmp_path / "runs.jsonl")
    with pytest.raises(HoldoutLockedError):
        run_holdout(sealed, Momentum, {"lookback": 5}, log=log)
    assert log.records() == []

    first = run_holdout(sealed, Momentum, {"lookback": 5}, CONFIG, log=log, open_holdout=True)
    assert first.previous_openings == 0
    assert first.result.equity[0].ts == sealed.start
    assert len(first.result.equity) == 60
    assert (
        run_holdout(sealed, Momentum, {"lookback": 9}, log=log, open_holdout=True).previous_openings
        == 1
    )
    kinds = [json.loads(line)["kind"] for line in log.path.read_text().splitlines()]
    assert kinds == ["holdout", "holdout"]


def test_opening_is_logged_even_if_the_run_crashes(tmp_path: Path) -> None:
    class Broken:
        def on_bar(self, history: Bars) -> D:
            raise RuntimeError("boom")

    log = RunLog(tmp_path / "runs.jsonl")
    sealed = split_holdout(BARS, fraction=D("0.2")).holdout
    with pytest.raises(RuntimeError, match="boom"):
        run_holdout(sealed, Broken, log=log, open_holdout=True)
    assert len(log.records()) == 1


def test_overlapping_holdout_with_another_border_still_counts(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "runs.jsonl")
    for count, fraction in enumerate(("0.2", "0.3")):
        sealed = split_holdout(BARS, fraction=D(fraction)).holdout
        opened = run_holdout(sealed, lambda: Scripted([D(1)]), log=log, open_holdout=True)
        assert opened.previous_openings == count


def test_split_by_date_and_bad_splits() -> None:
    split = split_holdout(BARS, start=BARS[250].ts)
    assert split.holdout.start == BARS[250].ts
    assert split.research[-1] == BARS[249]
    for bad in ({}, {"fraction": D(1)}, {"start": BARS[0].ts}, {"fraction": D("0.0001")}):
        with pytest.raises(ValueError):  # noqa: PT011
            split_holdout(BARS, **bad)  # type: ignore[arg-type]


# ------------------------------------------------------------------------- counting variants


def test_variants_are_counted_once_across_runs(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "runs.jsonl")
    for grid in (GRID, GRID, parameter_grid(lookback=[9, 20])):
        walk_forward(BARS, Momentum, grid, train_bars=100, test_bars=60, log=log)
    log.add("backtest", "Other", [{"lookback": "9"}], BARS)
    assert log.variants_tried("Momentum") == 4
    assert log.variants_tried() == 5


def test_duplicate_grid_entries_are_one_variant() -> None:
    result = walk_forward(BARS, Momentum, GRID + GRID, train_bars=100, test_bars=60)
    assert result.variants_tried == 3
