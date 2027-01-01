"""Moving-average crossover on synthetic data: the whole workflow in one command.

    uv run python examples/sma_cross.py

The data is a random walk, so no strategy has an edge on it. A single run can still end in
profit by luck; examples/random_walk_check.py repeats it over many seeds to show that.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

from honest_bt import Bars
from honest_bt.cli import main as honest_bt


class SmaCross:
    """Long when the fast average is above the slow one, otherwise short."""

    def __init__(self, fast: int = 10, slow: int = 40, size: int = 10) -> None:
        if fast >= slow:
            raise ValueError("fast must be shorter than slow")
        self.fast, self.slow, self.size = fast, slow, Decimal(size)

    def on_bar(self, history: Bars) -> Decimal:
        if len(history) < self.slow:
            return Decimal(0)
        fast = sum(history.closes(self.fast)) / self.fast
        slow = sum(history.closes(self.slow)) / self.slow
        return self.size if fast > slow else -self.size


def demo(out: Path) -> None:
    data, log = str(out / "synthetic.csv"), str(out / "runs.jsonl")
    strategy = ["--strategy", f"{Path(__file__)}:SmaCross"]
    costs = ["--commission-bps", "2", "--spread", "0.02", "--slippage", "0.01"]
    common = [data, *strategy, *costs]
    steps = [
        ["generate", "--out", data, "--bars", "4000", "--seed", "7"],
        ["audit", *common],
        ["backtest", *common, "--log", log, "--out", str(out / "backtest")],
        ["walk-forward", *common, "--log", log, "--out", str(out / "walk_forward"),
         "--grid", "fast=5,10,20", "--grid", "slow=40,80", "--train", "1000", "--test", "400"],
    ]  # fmt: skip
    for step in steps:
        print(f"\n== {step[0]}")
        code = honest_bt(step)
        if code:
            raise SystemExit(code)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("out/demo"))
    demo(parser.parse_args().out)
