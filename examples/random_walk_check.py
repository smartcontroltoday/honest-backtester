"""Does the backtester invent profit? Repeat the walk-forward on many random walks.

    uv run python examples/random_walk_check.py

Without costs the average result must be indistinguishable from zero; with costs it must be
about minus the costs. The spread of the Sharpe ratios shows how much luck one run contains.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
from statistics import fmean, stdev

from sma_cross import SmaCross

from honest_bt import BacktestConfig, CostModel, generate_bars, parameter_grid, walk_forward


def main(seeds: int) -> None:
    grid = parameter_grid(fast=[5, 10, 20], slow=[40, 80])
    costs = CostModel(commission_bps=Decimal(2), spread=Decimal("0.02"), slippage=Decimal("0.01"))
    print(f"{seeds} random walks, 2000 out-of-sample bars each, {len(grid)} variants per window")
    print(f"{'':<14}{'mean profit':>12}{'std error':>11}{'mean costs':>12}"
          f"{'Sharpe min':>12}{'mean':>7}{'max':>7}{'profitable':>12}")  # fmt: skip
    for label, config in (
        ("no costs", BacktestConfig()),
        ("with costs", BacktestConfig(costs=costs)),
    ):
        profits, paid, sharpes = [], [], []
        for seed in range(seeds):
            m = walk_forward(
                generate_bars(3000, seed=seed), SmaCross, grid,
                train_bars=1000, test_bars=400, config=config,
            ).metrics()  # fmt: skip
            # Floats are fine here: these are summary statistics, not accounting.
            profits.append(float(m.net_profit))
            paid.append(float(m.total_commission + m.total_spread + m.total_slippage))
            sharpes.append(float(m.sharpe or 0))
        error = stdev(profits) / seeds**0.5
        wins = sum(p > 0 for p in profits)
        print(f"{label:<14}{fmean(profits):>12.2f}{error:>11.2f}{fmean(paid):>12.2f}"
              f"{min(sharpes):>12.2f}{fmean(sharpes):>7.2f}{max(sharpes):>7.2f}"
              f"{wins:>8} / {seeds}")  # fmt: skip


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=100, help="at least 2")
    args = parser.parse_args()
    if args.seeds < 2:
        parser.error("--seeds must be at least 2")
    main(args.seeds)
