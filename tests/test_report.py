from __future__ import annotations

import csv
import json
import re
from decimal import Decimal as D
from html.parser import HTMLParser
from pathlib import Path

from helpers import Scripted

from honest_bt.costs import CostModel
from honest_bt.data import generate_bars
from honest_bt.engine import BacktestConfig, BacktestResult, run_backtest
from honest_bt.report import Table, _sample, render_report, write_outputs


def example(n: int = 300) -> BacktestResult:
    script = Scripted([D((i // 9) % 3 - 1) for i in range(n)])
    costs = CostModel(commission_bps=D(3), financing_long=D("0.05"))
    return run_backtest(generate_bars(n, seed=4), script, BacktestConfig(costs=costs))


def test_report_is_self_contained_and_complete() -> None:
    result = example()
    html = render_report(result, title="T", variants_tried=12)
    assert not re.search(r"(src|href)\s*=|url\(|@import|https?://", html)
    assert html.count("<svg") == 2
    trades = html.split("Trades (flat to flat)")[1].split("Assumptions")[0]
    assert trades.count("<tr>") == 1 + len(result.round_trips) + (result.open_position is not None)
    assert "Parameter variants tried: 12" in html
    assert result.data_fingerprint in html


def test_report_markup_is_balanced_and_escaped() -> None:
    evil = "<script>alert(1)</script>"
    html = render_report(
        example(), title=evil, notes=[evil], tables=[Table(evil, [evil], [[evil]])]
    )
    assert "alert(1)</script>" not in html

    class Checker(HTMLParser):
        stack: list[str] = []  # noqa: RUF012

        def handle_startendtag(self, tag: str, attrs: object) -> None:
            pass  # <line/>, <path/>

        def handle_starttag(self, tag: str, attrs: object) -> None:
            if tag != "meta":
                self.stack.append(tag)

        def handle_endtag(self, tag: str) -> None:
            assert self.stack.pop() == tag

    checker = Checker()
    checker.feed(html)
    assert checker.stack == []


def test_long_curves_are_thinned_but_keep_extremes() -> None:
    values = [D(i % 7) for i in range(5000)]
    values[1234], values[4321] = D(-50), D(99)
    keep = _sample(values)
    assert len(keep) <= 1002
    assert {0, 1234, 4321, 4999} <= set(keep)


def test_output_files(tmp_path: Path) -> None:
    result = example()
    write_outputs(tmp_path, result, variants_tried=3)
    with (tmp_path / "trades.csv").open() as handle:
        rows = list(csv.DictReader(handle))
    assert list(rows[0]) == ["trade_id", "symbol", "side", "qty", "price", "ts", "commission"]
    assert len(rows) == len(result.trades)
    assert D(rows[0]["price"]) == result.trades[0].price
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["variants_tried"] == 3
    assert summary["config"]["costs"]["commission_bps"] == "3"
    assert {p.name for p in tmp_path.iterdir()} == {
        "report.html", "summary.json", "trades.csv", "round_trips.csv", "orders.csv", "equity.csv",
    }  # fmt: skip
