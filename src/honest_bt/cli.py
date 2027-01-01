"""Command line: generate, check, audit, backtest, walk-forward, holdout."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import sys
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from honest_bt.costs import CostModel
from honest_bt.data import Bars, check_bars, generate_bars, load_bars, write_bars
from honest_bt.engine import BacktestConfig, BacktestResult, run_backtest
from honest_bt.metrics import Metrics, compute_metrics
from honest_bt.report import Table, metric_rows, write_outputs
from honest_bt.runlog import RunLog
from honest_bt.validation import (
    Split,
    StrategyFactory,
    WalkForwardResult,
    audit_lookahead,
    parameter_grid,
    run_holdout,
    split_holdout,
    walk_forward,
)

COST_OPTIONS = {
    "commission_per_unit": "commission per unit and fill",
    "commission_bps": "commission in basis points of notional",
    "commission_min": "minimum commission per fill",
    "spread": "full bid-ask spread in price units",
    "spread_bps": "full bid-ask spread in basis points",
    "slippage": "slippage per unit in price units (market and stop fills)",
    "slippage_bps": "slippage in basis points",
    "financing_long": "annual financing rate for longs, 0.05 = 5 %%",
    "financing_short": "annual financing rate for shorts",
}


def _decimal(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None


def _utc(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError("the date needs a timezone, e.g. 2024-01-01T00:00:00Z")
    return value


def _value(text: str) -> int | Decimal | str:
    """Parameter values: integer if possible, then Decimal, else text."""
    for kind in (int, Decimal):
        try:
            return kind(text)
        except (ValueError, InvalidOperation):
            continue
    return text


def _pair(text: str) -> tuple[str, str]:
    name, equals, value = text.partition("=")
    if not (name and equals and value):
        raise argparse.ArgumentTypeError(f"expected name=value, got {text!r}")
    return name, value


def load_strategy(spec: str) -> tuple[StrategyFactory, str]:
    """Import ``path/to/file.py:Name`` or ``package.module:Name``. Runs that code."""
    source, colon, name = spec.rpartition(":")
    if not colon:
        raise ValueError("--strategy must look like path/to/file.py:ClassName")
    if source.endswith(".py"):
        path = Path(source)
        loader = importlib.util.spec_from_file_location(path.stem, path)
        if loader is None or loader.loader is None or not path.exists():
            raise ValueError(f"cannot load {source}")
        module = importlib.util.module_from_spec(loader)
        sys.modules[path.stem] = module
        loader.loader.exec_module(module)
        label = path.stem
    else:
        module = importlib.import_module(source)
        label = source
    if not hasattr(module, name):
        raise ValueError(f"{source} has no {name}")
    factory: StrategyFactory = getattr(module, name)
    return factory, f"{label}:{name}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="honest-bt", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    source = argparse.ArgumentParser(add_help=False)
    source.add_argument("data", type=Path, help="CSV or Parquet file with bars")
    source.add_argument("--symbol")
    source.add_argument(
        "--assume-utc", action="store_true", help="accept timestamps without a timezone as UTC"
    )

    run = argparse.ArgumentParser(add_help=False, parents=[source])
    run.add_argument("--strategy", required=True, help="path/to/file.py:ClassName")
    run.add_argument("--cash", type=_decimal, default=Decimal(10_000), help="initial cash")
    run.add_argument("--multiplier", type=_decimal, default=Decimal(1), help="contract size")
    border = run.add_mutually_exclusive_group()
    border.add_argument(
        "--holdout-fraction",
        type=_decimal,
        default=Decimal("0.2"),
        help="final share of the data reserved as holdout (default 0.2; 0 reserves nothing)",
    )
    border.add_argument("--holdout-start", type=_utc, help="reserve everything from this time on")
    costs = run.add_argument_group("costs (all default to 0)")
    for name, text in COST_OPTIONS.items():
        costs.add_argument(
            f"--{name.replace('_', '-')}", type=_decimal, default=Decimal(0), help=text
        )

    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--out", type=Path, required=True, help="directory for the report")
    output.add_argument(
        "--log", type=Path, default=Path("honest-bt-runs.jsonl"), help="run log (append-only)"
    )

    params = argparse.ArgumentParser(add_help=False)
    params.add_argument("--param", type=_pair, action="append", default=[], metavar="NAME=VALUE")

    generate = commands.add_parser("generate", help="write synthetic random-walk bars")
    generate.add_argument("--out", type=Path, required=True)
    generate.add_argument("--bars", type=int, default=5000)
    generate.add_argument("--seed", type=int, required=True)
    generate.add_argument("--volatility-bps", type=int, default=40)

    commands.add_parser("check", help="report data quality problems", parents=[source])

    audit = commands.add_parser(
        "audit", help="poisoned-future test for a strategy", parents=[run, params]
    )
    audit.add_argument("--cuts", type=int, default=8)

    commands.add_parser(
        "backtest", help="one run on the research data", parents=[run, params, output]
    )

    walk = commands.add_parser(
        "walk-forward", help="rolling train/test on the research data", parents=[run, output]
    )
    walk.add_argument("--grid", type=_pair, action="append", required=True, metavar="NAME=A,B,C")
    walk.add_argument("--train", type=int, required=True, help="bars per training window")
    walk.add_argument("--test", type=int, required=True, help="bars per test window")

    holdout = commands.add_parser(
        "holdout", help="final run on the reserved data", parents=[run, params, output]
    )
    holdout.add_argument(
        "--open-holdout", action="store_true", help="required; the opening is logged"
    )
    return parser


def _config(args: argparse.Namespace) -> BacktestConfig:
    costs = CostModel(**{name: getattr(args, name) for name in COST_OPTIONS})
    return BacktestConfig(args.cash, costs, args.multiplier)


def _load(args: argparse.Namespace) -> Bars:
    bars = load_bars(args.data, symbol=args.symbol, assume_utc=args.assume_utc)
    warnings = check_bars(bars).warnings
    if warnings:
        print(f"Data: {len(warnings)} warning(s), run 'honest-bt check' to see them")
    return bars


def _split(args: argparse.Namespace, bars: Bars) -> Split | None:
    if args.holdout_start is not None:
        return split_holdout(bars, start=args.holdout_start)
    if args.holdout_fraction == 0:
        return None
    return split_holdout(bars, fraction=args.holdout_fraction)


def _research(args: argparse.Namespace) -> tuple[Bars, str]:
    bars = _load(args)
    split = _split(args, bars)
    if split is None:
        return bars, "No holdout was reserved: this run used all the data."
    return split.research, f"Holdout not used: {split.holdout!r}."


def _print_metrics(metrics: Metrics) -> None:
    for label, value in metric_rows(metrics):
        print(f"  {label:<15}{value:>14}")


def window_table(result: WalkForwardResult) -> Table:
    """Walk-forward windows as a report table."""

    def short(value: Decimal | None) -> str:
        return "n/a" if value is None else f"{value:.2f}"

    return Table(
        "Walk-forward windows",
        ("Test from", "Test to", "Chosen parameters", "Train Sharpe", "Test Sharpe", "Test return"),
        [
            (
                f"{w.test_start:%Y-%m-%d %H:%M}",
                f"{w.test_end:%Y-%m-%d %H:%M}",
                ", ".join(f"{k}={v}" for k, v in w.params.items()),
                short(w.train_metrics.sharpe),
                short(w.test_metrics.sharpe),
                f"{w.test_metrics.net_return * 100:.2f}%",
            )
            for w in result.windows
        ],
    )


def _finish(
    args: argparse.Namespace,
    result: BacktestResult,
    title: str,
    tried: int,
    notes: list[str],
    tables: Sequence[Table] = (),
) -> None:
    metrics = compute_metrics(result)
    report = write_outputs(
        args.out, result, metrics, title=title, variants_tried=tried, notes=notes, tables=tables
    )
    print(title)
    _print_metrics(metrics)
    print(f"  {'Variants tried':<15}{tried:>14}")
    for note in notes:
        print(f"  {note}")
    print(f"Report: {report}")


def _command(args: argparse.Namespace) -> int:
    if args.command == "generate":
        bars = generate_bars(args.bars, seed=args.seed, volatility_bps=args.volatility_bps)
        write_bars(bars, args.out)
        print(f"Wrote {bars!r} to {args.out}")
        return 0
    if args.command == "check":
        # Building Bars refuses data with errors; that is reported by main().
        bars = load_bars(args.data, symbol=args.symbol, assume_utc=args.assume_utc)
        quality = check_bars(bars)
        for issue in quality.warnings:
            print(f"warning: {issue}")
        print(f"{bars!r}, interval {quality.interval}, {len(quality.warnings)} warning(s)")
        return 0

    factory, name = load_strategy(args.strategy)
    config = _config(args)
    params: dict[str, Any] = {k: _value(v) for k, v in getattr(args, "param", [])}

    if args.command == "audit":
        bars, _ = _research(args)
        audit = audit_lookahead(bars, factory, params, config, cuts=args.cuts)
        for d in audit.divergences:
            print(f"LOOK-AHEAD: changing data after {d.cut.isoformat()} ({d.poison}) "
                  f"changed a past {d.what}")  # fmt: skip
        verdict = "passed" if audit.passed else "FAILED"
        print(f"Look-ahead audit {verdict}: {audit.runs} poisoned runs")
        return 0 if audit.passed else 1

    log = RunLog(args.log)
    if args.command == "backtest":
        bars, note = _research(args)
        log.add("backtest", name, [params], bars)
        result = run_backtest(bars, factory(**params), config)
        shown = ", ".join(f"{k}={v}" for k, v in params.items()) or "default parameters"
        _finish(args, result, f"Backtest {name} ({shown})", log.variants_tried(name), [note])
        return 0
    if args.command == "walk-forward":
        bars, note = _research(args)
        grid = parameter_grid(**{k: [_value(x) for x in v.split(",")] for k, v in args.grid})
        walk = walk_forward(
            bars, factory, grid, train_bars=args.train, test_bars=args.test,
            config=config, log=log, strategy_name=name,
        )  # fmt: skip
        notes = [
            f"Out-of-sample results only: {len(walk.windows)} windows, "
            f"{walk.variants_tried} variants each, {walk.train_runs} training runs, "
            f"{walk.unused_bars} bars at the end unused.",
            note,
        ]
        _finish(
            args, walk.out_of_sample, f"Walk-forward {name}", log.variants_tried(name), notes,
            [window_table(walk)],
        )  # fmt: skip
        return 0

    split = _split(args, _load(args))
    if split is None:
        raise ValueError("there is no holdout: --holdout-fraction is 0")
    opened = run_holdout(
        split.holdout, factory, params, config,
        log=log, open_holdout=args.open_holdout, strategy_name=name,
    )  # fmt: skip
    note = (
        "First opening of this holdout according to the log."
        if opened.previous_openings == 0
        else f"This holdout had already been opened {opened.previous_openings} time(s): "
        "it is no longer unseen data."
    )
    _finish(args, opened.result, f"Holdout {name}", log.variants_tried(name), [note])
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _command(args)
    except (ValueError, TypeError, OSError, ImportError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
