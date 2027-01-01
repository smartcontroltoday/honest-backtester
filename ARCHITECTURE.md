# Architecture

| Module | Responsibility |
|---|---|
| `data.py` | `Bar`, `Bars`, loading, quality checks, synthetic generator |
| `orders.py` | `Target` and `Strategy` (the contract), records of signals, orders, executions |
| `costs.py` | `CostModel` |
| `execution.py` | One bar: position + signal + bar -> fills. Pure function. |
| `engine.py` | Event loop, ledger |
| `metrics.py` | Metrics from a result |
| `validation.py` | Look-ahead audit, walk-forward, holdout |
| `runlog.py` | Append-only log of variants and holdout openings |
| `report.py` | HTML, CSV, JSON |
| `cli.py` | Thin layer over the functions above |

Imports point from the bottom of this table to the top; `execution.py` does not know the ledger.

## Main trade-offs

**Event loop, not vectorised arrays.** A vectorised backtest holds the whole series in one array,
and one missing `shift(1)` leaks the future. Here the strategy is called bar by bar with an object
that does not contain the future. The price is speed: a run is a Python loop.

**The history is a growing list with fixed-length views.** Copying the past for each bar would be
quadratic. A view over the full data would be fast but would hold the future one private attribute
away. A feed that the engine extends after each close has neither problem. Old views keep their
length, though their backing list grows with bars that have closed since.

**`Target` is a `Decimal`.** Strategies return a target position; this contract is shared with other
projects. Stop and limit prices could have needed a second method or an order object. As a
`Decimal` subclass, simple strategies and existing type signatures stay as they are. The cost is a
trap: arithmetic drops the prices, and a consumer that ignores them turns a limit order into a
market order. Both are documented, and copying and pickling are overridden to keep them.

**Instructions are replaced on every bar.** There is no order book of resting orders to cancel and
no state to get out of step between strategy and engine. Orders that should rest are returned again.

**Flat after a protective exit.** The strategy cannot see its position. Without this rule a strategy
that is "still long" would buy back at the open after every stop. The alternative, passing the
position into `on_bar`, would change the shared contract.

**Worst case inside the bar.** The alternatives are guessing a path (for example open-high-low-close)
or lower-timeframe data. A guess is wrong in the flattering direction some of the time.

**`Decimal` everywhere, also in metrics.** It is slower than floats, but it makes the hand-calculated
test exact and the output identical on every platform without tolerances.

**Single symbol, signed units, no margin model.** Position sizing belongs to the strategy or to a
layer above. The report shows maximum leverage so that an impossible position is visible. A run
stops when equity reaches zero at a close.

**No dependency besides `pyarrow`.** Parquet needs it. Charts are inline SVG, the CLI is `argparse`.
