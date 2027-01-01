"""Append-only log of what was tried. One JSON object per line.

It answers two questions a single backtest cannot: how many parameter variants were tried before
this one, and whether the holdout period has been looked at before.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from honest_bt.data import Bars

Params = Mapping[str, Any]


def params_key(params: Params) -> str:
    """Stable identity of a parameter set: key order and 1 vs "1" do not matter."""
    return json.dumps({k: str(v) for k, v in params.items()}, sort_keys=True)


class RunLog:
    """The log is the only part of the package that reads the clock."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def add(
        self,
        kind: str,
        strategy: str,
        variants: Iterable[Params],
        bars: Bars,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        record = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": kind,
            "strategy": strategy,
            "variants": [{k: str(v) for k, v in p.items()} for p in variants],
            "symbol": bars.symbol,
            "first_ts": bars[0].ts.isoformat(),
            "last_ts": bars[-1].ts.isoformat(),
            "data_fingerprint": bars.fingerprint(),
            "details": dict(details or {}),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")

    def variants_tried(self, strategy: str | None = None) -> int:
        """Distinct (strategy, parameters) pairs over the whole log, on any data."""
        seen = {
            (record["strategy"], params_key(params))
            for record in self.records()
            if strategy is None or record["strategy"] == strategy
            for params in record["variants"]
        }
        return len(seen)

    def holdout_openings(self, bars: Bars) -> int:
        """How often a holdout overlapping this period and symbol was opened, by any strategy."""
        first, last = bars[0].ts, bars[-1].ts
        return sum(
            record["kind"] == "holdout"
            and record["symbol"] == bars.symbol
            and datetime.fromisoformat(record["first_ts"]) <= last
            and datetime.fromisoformat(record["last_ts"]) >= first
            for record in self.records()
        )
