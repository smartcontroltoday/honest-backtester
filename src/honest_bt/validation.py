"""Validation on unseen data: look-ahead audit, walk-forward and a sealed holdout."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from itertools import product, zip_longest
from typing import Any, NamedTuple

from honest_bt.data import Bar, Bars
from honest_bt.engine import (
    BacktestConfig,
    BacktestResult,
    EquityPoint,
    run_backtest,
)
from honest_bt.metrics import Metrics, compute_metrics
from honest_bt.orders import Order, RoundTrip, Signal, Strategy, Trade
from honest_bt.runlog import Params, RunLog, params_key

# Called as factory(**params). A fresh strategy per run keeps state from leaking between runs.
StrategyFactory = Callable[..., Strategy]
Objective = Callable[[Metrics], Decimal | None]


# --------------------------------------------------------------------------- look-ahead audit


class Divergence(NamedTuple):
    cut: datetime  # data after this bar was changed ...
    poison: str
    what: str  # ... and this record at or before it changed too
    original: object
    poisoned: object


@dataclass(frozen=True, slots=True)
class AuditReport:
    runs: int
    divergences: tuple[Divergence, ...]

    @property
    def passed(self) -> bool:
        return not self.divergences


def poison_future(bars: Bars, cut: int, factor: Decimal) -> Bars:
    """Copy of ``bars`` in which everything after index ``cut`` is different."""

    def spoil(bar: Bar, step: int) -> Bar:
        # A growing factor changes both the level and the direction of every later bar.
        f = factor**step if step < 20 else factor**20
        body = (bar.open * f, bar.close * f * factor)
        high, low = max(*body, bar.high * f), min(*body, bar.low * f)
        return bar._replace(
            open=body[0], high=high, low=low, close=body[1], volume=bar.volume * 7 + 1
        )

    past = list(bars[: cut + 1])
    return Bars(past + [spoil(b, i) for i, b in enumerate(bars[cut + 1 :], start=1)])


def audit_lookahead(
    bars: Bars,
    factory: StrategyFactory,
    params: Params | None = None,
    config: BacktestConfig | None = None,
    *,
    cuts: int = 8,
) -> AuditReport:
    """Poisoned-future test for your own strategy.

    Rerun it on data whose future is pushed up and pushed down after several cut points and
    compare every signal, order, trade and equity point up to the cut. A strategy that uses the
    future of the given data, by whatever route, diverges. It cannot catch a strategy that
    reads the original data from elsewhere, for example from the source file.
    """
    if len(bars) < 2 or cuts < 1:
        raise ValueError("the audit needs at least 2 bars and 1 cut")
    chosen = dict(params or {})
    base = run_backtest(bars, factory(**chosen), config)
    positions = sorted({(i + 1) * (len(bars) - 1) // (cuts + 1) for i in range(cuts)})
    found: list[Divergence] = []
    runs = 0
    for cut in positions:
        for label, factor in (("up", Decimal("1.05")), ("down", Decimal("0.95"))):
            other = run_backtest(poison_future(bars, cut, factor), factory(**chosen), config)
            runs += 1
            difference = first_difference(base, other, bars[cut].ts)
            if difference:
                found.append(Divergence(bars[cut].ts, label, *difference))
    return AuditReport(runs, tuple(found))


def first_difference(
    a: BacktestResult, b: BacktestResult, until: datetime
) -> tuple[str, object, object] | None:
    """First record with a timestamp up to ``until`` that is not the same in both runs."""

    def records(r: BacktestResult) -> dict[str, list[object]]:
        return {
            "signal": [s for s in r.signals if s.ts <= until],
            "order": [o for o in r.orders if o.active_ts <= until],
            "trade": [t for t in r.trades if t.ts <= until],
            "equity": [p for p in r.equity if p.ts <= until],
        }

    left, right = records(a), records(b)
    for what in left:
        for x, y in zip_longest(left[what], right[what]):
            if x != y:
                return what, x, y
    return None


# --------------------------------------------------------------------------- walk-forward


def parameter_grid(**options: Iterable[Any]) -> list[dict[str, Any]]:
    """All combinations: ``parameter_grid(fast=[5, 10], slow=[20, 50])`` has 4 entries."""
    values = [list(v) for v in options.values()]
    return [dict(zip(options, combo, strict=True)) for combo in product(*values)]


class Window(NamedTuple):
    train_start: datetime
    train_end: datetime  # last bar of the training part
    test_start: datetime
    test_end: datetime  # last bar of the test part
    params: dict[str, Any]
    train_score: Decimal | None  # None if no variant had a defined score
    train_metrics: Metrics
    test_metrics: Metrics


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    windows: tuple[Window, ...]
    variants_tried: int
    train_runs: int
    unused_bars: int  # bars at the end, too few for another window
    out_of_sample: BacktestResult  # the test parts joined into one run

    def metrics(self) -> Metrics:
        return compute_metrics(self.out_of_sample)


def walk_forward(
    bars: Bars,
    factory: StrategyFactory,
    grid: Sequence[Params],
    *,
    train_bars: int,
    test_bars: int,
    config: BacktestConfig | None = None,
    objective: Objective = lambda m: m.sharpe,
    log: RunLog | None = None,
    strategy_name: str | None = None,
) -> WalkForwardResult:
    """Choose parameters on each training window, then trade them on the bars that follow.

    Windows roll forward by ``test_bars``, so test parts never overlap. A test part starts flat,
    sees its training bars as warm-up history, and is closed at its last close with costs. Its
    starting cash is what the previous part ended with. Ties go to the earlier grid entry.
    """
    config = replace(config or BacktestConfig(), flatten_at_end=True)
    variants = list({params_key(p): dict(p) for p in grid}.values())
    if not variants:
        raise ValueError("the parameter grid is empty")
    if train_bars < 2 or test_bars < 2:
        raise ValueError("train_bars and test_bars must be at least 2")
    if len(bars) < train_bars + test_bars:
        raise ValueError(f"{len(bars)} bars are too few for one window")
    if log is not None:
        name = strategy_name or _name_of(factory)
        log.add("walk_forward", name, variants, bars, {"train": train_bars, "test": test_bars})

    windows: list[Window] = []
    parts: list[BacktestResult] = []
    cash = config.initial_cash
    start = 0
    while start + train_bars + test_bars <= len(bars):
        train = bars[start : start + train_bars]
        both = bars[start : start + train_bars + test_bars]
        test_start = both[train_bars].ts

        best: tuple[Decimal | None, dict[str, Any], Metrics] | None = None
        for params in variants:
            metrics = compute_metrics(run_backtest(train, factory(**params), config))
            score = objective(metrics)
            if best is None or (score is not None and (best[0] is None or score > best[0])):
                best = (score, params, metrics)
        assert best is not None
        score, params, train_metrics = best

        part = run_backtest(
            both, factory(**params), replace(config, initial_cash=cash), trade_from=test_start
        )
        parts.append(part)
        windows.append(
            Window(
                train[0].ts,
                train[-1].ts,
                test_start,
                both[-1].ts,
                params,
                score,
                train_metrics,
                compute_metrics(part),
            )
        )
        start += test_bars
        cash = part.final_equity
        if cash <= 0:
            break
    unused = len(bars) - (start + train_bars)
    return WalkForwardResult(
        windows=tuple(windows),
        variants_tried=len(variants),
        train_runs=len(variants) * len(windows),
        unused_bars=unused,
        out_of_sample=_join(parts, config, bars),
    )


def _join(parts: list[BacktestResult], config: BacktestConfig, bars: Bars) -> BacktestResult:
    equity: list[EquityPoint] = []
    signals: list[Signal] = []
    orders: list[Order] = []
    trades: list[Trade] = []
    trips: list[RoundTrip] = []
    for part in parts:
        equity += part.equity
        signals += part.signals
        orders += [o._replace(order_id=len(orders) + i) for i, o in enumerate(part.orders, 1)]
        trades += [t._replace(trade_id=len(trades) + i) for i, t in enumerate(part.trades, 1)]
        trips += part.round_trips
    return BacktestResult(
        symbol=bars.symbol,
        config=config,
        data_fingerprint=bars.fingerprint(),
        equity=tuple(equity),
        signals=tuple(signals),
        orders=tuple(orders),
        trades=tuple(trades),
        round_trips=tuple(trips),
        open_position=parts[-1].open_position,
        financing=sum((p.financing for p in parts), Decimal(0)),
        ruined_at=parts[-1].ruined_at,
    )


def _name_of(factory: StrategyFactory) -> str:
    return str(getattr(factory, "__qualname__", type(factory).__qualname__))


# --------------------------------------------------------------------------- holdout


class HoldoutLockedError(PermissionError):
    """Raised when the holdout is used without the explicit flag."""


class SealedHoldout:
    """The final part of the data. Nothing but ``run_holdout(open_holdout=True)`` reads it."""

    __slots__ = ("_bars", "_warmup")

    def __init__(self, warmup: Bars, bars: Bars) -> None:
        self._warmup = warmup
        self._bars = bars

    def __len__(self) -> int:
        return len(self._bars)

    @property
    def start(self) -> datetime:
        return self._bars[0].ts

    @property
    def end(self) -> datetime:
        return self._bars[-1].ts

    def __repr__(self) -> str:
        return f"SealedHoldout({len(self)} bars, {self.start:%Y-%m-%d} .. {self.end:%Y-%m-%d})"


class Split(NamedTuple):
    research: Bars
    holdout: SealedHoldout


def split_holdout(
    bars: Bars, *, fraction: Decimal | None = None, start: datetime | None = None
) -> Split:
    """Set aside the last ``fraction`` of the bars, or everything from ``start`` on.

    Prefer ``start`` for data that keeps growing: a fraction moves the border with every update.
    """
    if (fraction is None) == (start is None):
        raise ValueError("give either fraction or start")
    if start is not None:
        border = len(bars.between(end=start))
    else:
        assert fraction is not None
        if not 0 < fraction < 1:
            raise ValueError("fraction must be between 0 and 1")
        border = len(bars) - int(len(bars) * fraction)
    if not 0 < border < len(bars):
        raise ValueError("both the research part and the holdout need at least one bar")
    research = bars[:border]
    return Split(research, SealedHoldout(research, bars[border:]))


class HoldoutResult(NamedTuple):
    result: BacktestResult
    previous_openings: int  # above 0 means this is no longer unseen data


def run_holdout(
    holdout: SealedHoldout,
    factory: StrategyFactory,
    params: Params | None = None,
    config: BacktestConfig | None = None,
    *,
    log: RunLog,
    open_holdout: bool = False,
    strategy_name: str | None = None,
) -> HoldoutResult:
    """Run once on the holdout. Needs ``open_holdout=True`` and a log.

    The opening is written to the log before the run starts, so a crash or an unwelcome result
    still counts as having looked.
    """
    if not open_holdout:
        raise HoldoutLockedError(
            f"{holdout!r} is locked. Pass open_holdout=True when research is finished; "
            "the opening will be logged."
        )
    chosen = dict(params or {})
    previous = log.holdout_openings(holdout._bars)
    log.add(
        "holdout",
        strategy_name or _name_of(factory),
        [chosen],
        holdout._bars,
        {"previous_openings": previous},
    )
    joined = Bars([*holdout._warmup, *holdout._bars])
    result = run_backtest(joined, factory(**chosen), config, trade_from=holdout.start)
    return HoldoutResult(result, previous)
