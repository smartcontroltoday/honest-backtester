"""honest-backtester: an event-driven bar backtester built to be hard to fool.

The names in ``__all__`` are the public API described in docs/api.md.
"""

from honest_bt.costs import CostModel
from honest_bt.data import (
    Bar,
    Bars,
    DataQualityError,
    Issue,
    QualityReport,
    check_bars,
    generate_bars,
    load_bars,
    write_bars,
)
from honest_bt.engine import BacktestConfig, BacktestResult, EquityPoint, run_backtest
from honest_bt.metrics import Metrics, compute_metrics
from honest_bt.orders import (
    Order,
    OrderStatus,
    Reason,
    RoundTrip,
    Side,
    Signal,
    Strategy,
    Target,
    Trade,
)
from honest_bt.report import Table, render_report, write_outputs
from honest_bt.runlog import RunLog
from honest_bt.validation import (
    AuditReport,
    HoldoutLockedError,
    HoldoutResult,
    SealedHoldout,
    Split,
    WalkForwardResult,
    Window,
    audit_lookahead,
    parameter_grid,
    run_holdout,
    split_holdout,
    walk_forward,
)

__version__ = "0.1.0"

__all__ = [
    "AuditReport",
    "BacktestConfig",
    "BacktestResult",
    "Bar",
    "Bars",
    "CostModel",
    "DataQualityError",
    "EquityPoint",
    "HoldoutLockedError",
    "HoldoutResult",
    "Issue",
    "Metrics",
    "Order",
    "OrderStatus",
    "QualityReport",
    "Reason",
    "RoundTrip",
    "RunLog",
    "SealedHoldout",
    "Side",
    "Signal",
    "Split",
    "Strategy",
    "Table",
    "Target",
    "Trade",
    "WalkForwardResult",
    "Window",
    "__version__",
    "audit_lookahead",
    "check_bars",
    "compute_metrics",
    "generate_bars",
    "load_bars",
    "parameter_grid",
    "render_report",
    "run_backtest",
    "run_holdout",
    "split_holdout",
    "walk_forward",
    "write_bars",
    "write_outputs",
]
