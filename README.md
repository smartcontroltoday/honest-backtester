# honest-backtester

An event-driven bar backtester in Python whose main feature is that it is hard to fool.

Most backtests that look too good have one of three problems: the strategy saw data it could not
have had, the costs were missing, or the parameters were picked on the same data they were judged
on. This package addresses each one in code and tests it:

* **No look-ahead.** The strategy is called bar by bar with an object that contains closed bars
  only. A decision is filled no earlier than the next open. Tests change the future and require
  that no past signal, order or equity value moves, and run strategies that try to cheat.
* **Explicit costs.** Commission, spread, slippage, financing. When one bar reaches both the stop
  and the target, the stop is assumed.
* **Unseen data.** Walk-forward windows, a holdout that needs an explicit flag and logs every
  opening, and a count of all parameter variants tried.

## Quick start

Needs [uv](https://docs.astral.sh/uv/); it installs Python 3.12 if necessary.

```bash
git clone https://github.com/smartcontroltoday/honest-backtester.git
cd honest-backtester
uv run python examples/sma_cross.py
```

This generates 4,000 synthetic bars, audits a moving-average strategy for look-ahead, backtests it,
runs a walk-forward and writes two HTML reports to `out/demo/`.

## Example output

The last part of the output of the command above:

```text
== walk-forward
Walk-forward sma_cross:SmaCross
  Net return              1.16%
  Net profit             116.48
  Max drawdown            1.00%
  Sharpe                   1.58
  Sortino                  2.25
  Profit factor            1.36
  Win rate               39.06%
  Closed trades              64
  Exposure               99.50%
  Max leverage             0.10
  Commission              22.79
  Spread cost             12.80
  Slippage cost           12.80
  Financing                0.00
  Variants tried              7
  Out-of-sample results only: 5 windows, 6 variants each, 30 training runs, 200 bars at the end unused.
  Holdout not used: SealedHoldout(800 bars, 2020-05-13 .. 2020-06-15).
Report: out/demo/walk_forward/report.html
```

![Walk-forward report](docs/report.png)

**This profit is luck.** The data is a random walk, so there is nothing to find. An out-of-sample
Sharpe of 1.58 after costs looks publishable, but it covers 2,000 hourly bars. Repeating the same
walk-forward on 100 random walks (`uv run python examples/random_walk_check.py`, a few minutes)
shows what one such result is worth:

```text
100 random walks, 2000 out-of-sample bars each, 6 variants per window
               mean profit  std error  mean costs  Sharpe min   mean    max  profitable
no costs              3.01      18.70        0.00       -6.19   0.06   5.93      52 / 100
with costs          -38.39      18.27       45.62       -7.05  -0.45   5.56      39 / 100
```

Without costs the average profit is indistinguishable from zero, so the engine does not invent
money. With costs the average loss is about the costs paid. Single runs range from a Sharpe of -7
to above 5.

## Writing a strategy

`on_bar` returns the target position in signed units. Stop and limit prices are optional and travel
inside the return value, which is still a `Decimal`:

```python
from decimal import Decimal
from honest_bt import Bars, BacktestConfig, CostModel, Target, generate_bars, run_backtest


class Breakout:
    def on_bar(self, history: Bars) -> Decimal:
        if len(history) < 20:
            return Decimal(0)
        high, low = max(history.highs(20)), min(history.lows(20))
        return Target(1, stop=high, stop_loss=low)


costs = CostModel(commission_bps=Decimal(2), spread=Decimal("0.02"), slippage=Decimal("0.01"))
result = run_backtest(generate_bars(1000, seed=1), Breakout(), BacktestConfig(costs=costs))
print(result.final_equity, len(result.trades))
```

The full interface is in [docs/api.md](docs/api.md).

## Command line

```bash
uv run honest-bt check data.csv
uv run honest-bt audit data.csv --strategy my_strategy.py:MyStrategy
uv run honest-bt backtest data.csv --strategy my_strategy.py:MyStrategy --param size=1 \
    --commission-bps 2 --spread 0.02 --out out/run
uv run honest-bt walk-forward data.csv --strategy my_strategy.py:MyStrategy \
    --grid fast=5,10,20 --grid slow=40,80 --train 1000 --test 250 --out out/walk
uv run honest-bt holdout data.csv --strategy my_strategy.py:MyStrategy \
    --param fast=10 --param slow=40 --open-holdout --out out/final
```

Input is CSV or Parquet with `ts, open, high, low, close, volume` and optionally `symbol`. `ts` is
the bar's open time with a timezone. By default the last 20 % of the data is the holdout, and every
command except `holdout` leaves it out. Runs are recorded in `honest-bt-runs.jsonl` (`--log`).

## Architecture

```mermaid
flowchart LR
    F[CSV / Parquet / generator] --> D[data<br/>quality checks]
    D --> E[engine<br/>event loop, ledger]
    E -- closed bars only --> S[strategy.on_bar]
    S -- target position --> E
    E <--> X[execution<br/>one bar, worst case]
    C[costs] --> X
    E --> M[metrics] --> R[HTML, CSV, JSON]
    V[validation<br/>audit, walk-forward, holdout] --> E
    V --> L[(run log)]
```

## Design decisions

* The history object is a view of a list that the engine extends after each close. There is no
  array with the future behind it.
* Inside a bar the worst possible order of events is taken. A property test compares the result with
  an independent simulator that walks the price one unit at a time.
* Money, prices and metrics are `Decimal`, and the generator uses integers, so the same inputs give
  byte-identical files.
* After a stop loss or take profit the engine stays flat until the strategy's target changes
  direction or goes to zero.

[ARCHITECTURE.md](ARCHITECTURE.md) explains the trade-offs,
[docs/methodology.md](docs/methodology.md) the exact rules, and
[docs/hand_calculated_example.md](docs/hand_calculated_example.md) works through six trades by hand.

## Known limitations

* One process is not a sandbox. A strategy that walks the call stack finds the engine's data. The
  look-ahead audit detects that; it does not detect a strategy that reads the data file itself. See
  [the methodology](docs/methodology.md#what-stops-a-strategy-from-looking-ahead-and-what-does-not).
* The holdout lock and the log prevent accidents, not intent.
* One symbol per run, no margin calls, no partial fills, unlimited liquidity at the fill price.
* Drawdown is measured at bar closes; the intrabar drawdown is larger.
* A Python loop: fine for hundreds of thousands of bars, too slow for ticks or very large grids.

## Development

```bash
uv run ruff format --check . && uv run ruff check .
uv run mypy
uv run pytest
uv run python tools/mutation_check.py   # breaks the code on purpose; every break must be caught
uv build
```

## License

MIT. This is a research tool. Nothing here is financial advice.
