# Public API

Everything listed here is importable from `honest_bt`; names not in `honest_bt.__all__` are
internal and may change. The package ships `py.typed`. Runtime dependency: `pyarrow`.
Within 0.x, a breaking change to this page means a new minor version and a CHANGELOG entry.

## Strategy contract

```python
from decimal import Decimal
from honest_bt import Bars


class BuyAfterUpBar:
    def on_bar(self, history: Bars) -> Decimal:
        bar = history[-1]  # newest closed bar
        return Decimal(1) if bar.close > bar.open else Decimal(0)
```

* A strategy is any object with `on_bar(history) -> Decimal` (`Strategy` is a `Protocol`, no base
  class is needed). It is called once per bar, after the bar has closed.
* The return value is the **target position in signed units**: `Decimal(2)` long 2, `Decimal(-1)`
  short 1, `Decimal(0)` flat. It is not a fraction of equity and not an order size. The engine
  trades the difference, by market order, at the next bar's open.
* Anything that is not a `Decimal` (also `int`, `float`, `None`) raises `TypeError`.

### Stop and limit orders: `Target`

`Target` is a subclass of `Decimal`, so the contract stays "return a Decimal":

```python
from honest_bt import Target

Target(1)  # same as Decimal(1)
Target(1, limit="99.5")  # get long with a limit order
Target(-1, stop="95")  # get short on a break of 95
Target(1, stop_loss="97", take_profit="106")  # enter at market, protected
Target(1, limit="99.5", stop_loss="97", take_profit="106")
```

Rules:

1. Each returned value **replaces all previous instructions**. An order works for one bar; return
   it again to keep it. To trail a stop, return a new `stop_loss`. Returning a plain `Decimal`
   removes the protection.
2. `limit` and `stop` describe how to get from the current position to the target. Once the
   position equals the target they do nothing, so a strategy can keep returning the same `Target`.
3. `stop_loss` and `take_profit` protect a position in the direction of the target and always
   close all of it.
4. After a protective exit the engine stays flat until the target goes to zero or changes sign.
   A strategy only sees prices, not its position, so "still long" must not mean "buy again".
5. Arithmetic on a `Target` returns a plain `Decimal` and loses the prices. Build it last.

A consumer that supports market orders only should refuse a `Target` whose prices are set
(check `target.limit`, `.stop`, `.stop_loss`, `.take_profit`) and not ignore them.

## Data

| Name | Meaning |
|---|---|
| `Bar` | Named tuple `ts, symbol, open, high, low, close, volume`. `ts` is the open time, UTC. |
| `Bars(iterable_of_bar)` | Immutable sequence for one symbol. Validates; raises `DataQualityError`. |
| `bars[i]`, `bars[a:b]`, `len`, iteration | Slices return `Bars`. Out of range raises `IndexError`. |
| `.opens/.highs/.lows/.closes/.volumes(last=None)` | Tuple of `Decimal`, optionally only the last n. |
| `.timestamps(last=None)`, `.symbol`, `.between(start, end)`, `.fingerprint()` | `between` is half-open. |
| `load_bars(path, symbol=None, assume_utc=False)` | CSV or Parquet. |
| `write_bars(bars, path)` | CSV or Parquet (decimal128, 12 decimals). |
| `check_bars(rows)` | `QualityReport` with `.errors`, `.warnings` (`Issue`), `.interval`. |
| `generate_bars(n, seed=..., volatility_bps=40, drift_bps=0, ...)` | Synthetic random walk. |

`Bars` can be built by hand, which is how a live runner can call the same strategy:
`strategy.on_bar(Bars(closed_bars))`.

## Running

```python
from honest_bt import BacktestConfig, CostModel, compute_metrics, generate_bars, run_backtest

config = BacktestConfig(
    initial_cash=Decimal(10_000),
    costs=CostModel(commission_bps=Decimal(2), spread=Decimal("0.02")),
    contract_multiplier=Decimal(1),
    flatten_at_end=False,
)
result = run_backtest(generate_bars(500, seed=1), BuyAfterUpBar(), config)
metrics = compute_metrics(result)
```

* `run_backtest(bars, strategy, config=None, *, trade_from=None)`. Bars before `trade_from` are
  warm-up history.
* `CostModel` fields, all `Decimal`, default 0: `commission_per_unit`, `commission_bps`,
  `commission_min`, `spread`, `spread_bps`, `slippage`, `slippage_bps`, `financing_long`,
  `financing_short`.
* `BacktestResult`: `equity` (`EquityPoint`), `signals` (`Signal`), `orders` (`Order`), `trades`
  (`Trade`), `round_trips` and `open_position` (`RoundTrip`), `financing`, `final_equity`,
  `ruined_at`, `config`, `symbol`, `data_fingerprint`.
* `Trade` is one **execution**; its first seven fields are the shared Trades contract:
  `trade_id` (int), `symbol`, `side` (`Side.BUY == "buy"`), `qty` (positive), `price` (after spread
  and slippage), `ts` (open time of the bar of the fill), `commission`. Then `reason`,
  `spread_cost`, `slippage_cost`.
* `Order.status` is an `OrderStatus` (`filled`, `expired`, `cancelled`); `Order.type` and
  `Trade.reason` are a `Reason` (`market`, `limit`, `stop`, `stop_loss`, `take_profit`,
  `end_of_run`). All three enums are `StrEnum`, so they compare equal to these strings.
* `RoundTrip` is a position from flat to flat. Win rate, profit factor and trade count use these.
* `Metrics`: `net_return`, `net_profit`, `max_drawdown`, `sharpe`, `sortino`, `profit_factor`,
  `win_rate`, `trade_count`, `exposure`, `max_leverage`, `periods_per_year`, `total_commission`,
  `total_spread`, `total_slippage`, `total_financing`. Undefined values are `None`.

## Output

`write_outputs(directory, result, metrics=None, *, title, variants_tried, notes, tables)` writes
`report.html`, `summary.json`, `trades.csv` (exactly the seven contract columns),
`round_trips.csv`, `orders.csv`, `equity.csv`. `render_report(...)` returns the HTML as a string.
`Table(title, header, rows)` adds a table to the report.

## Validation

A strategy factory is called as `factory(**params)` and must return a fresh strategy; a class works.

```python
from honest_bt import audit_lookahead, parameter_grid, split_holdout, walk_forward

research, holdout = split_holdout(generate_bars(600, seed=1), fraction=Decimal("0.2"))
assert audit_lookahead(research, BuyAfterUpBar).passed


class UpBars:
    def __init__(self, count: int) -> None:
        self.count = count

    def on_bar(self, history: Bars) -> Decimal:
        recent = history[-self.count :]
        return Decimal(int(all(b.close > b.open for b in recent)))


walk = walk_forward(
    research, UpBars, parameter_grid(count=[1, 2, 3]), train_bars=200, test_bars=100, config=config
)
print(walk.variants_tried, walk.metrics().sharpe, [w.params for w in walk.windows])
```

* `walk_forward(bars, factory, grid, *, train_bars, test_bars, config, objective, log,
  strategy_name)` returns `WalkForwardResult`: `windows` (`Window`), `variants_tried`,
  `train_runs`, `unused_bars`, `out_of_sample` (`BacktestResult`), `metrics()`. `objective` maps
  `Metrics` to a score; default Sharpe.
* `split_holdout(bars, *, fraction | start)` returns `Split(research, holdout)`; the second is a
  `SealedHoldout` with `.start`, `.end` and `len`, but no public access to its bars.
* `run_holdout(holdout, factory, params, config, *, log, open_holdout=False, strategy_name)` raises
  `HoldoutLockedError` unless `open_holdout=True`. Returns `HoldoutResult(result, previous_openings)`.
* `RunLog(path)`: append-only JSON Lines. `.variants_tried(strategy=None)`,
  `.holdout_openings(bars)`, `.records()`, `.add(kind, strategy, variants, bars, details)`.
* `audit_lookahead(bars, factory, params, config, *, cuts=8)` returns `AuditReport(runs,
  divergences)` with `.passed`.
