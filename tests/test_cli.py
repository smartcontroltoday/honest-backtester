from __future__ import annotations

import json
from pathlib import Path

import pytest

from honest_bt.cli import main

EXAMPLE = str(Path(__file__).parent.parent / "examples" / "sma_cross.py") + ":SmaCross"


@pytest.fixture
def data(tmp_path: Path) -> str:
    path = str(tmp_path / "bars.csv")
    assert main(["generate", "--out", path, "--bars", "400", "--seed", "1"]) == 0
    return path


def test_backtest_reserves_a_holdout_by_default(
    data: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, log = tmp_path / "bt", tmp_path / "log.jsonl"
    args = ["backtest", data, "--strategy", EXAMPLE, "--param", "fast=3", "--param", "slow=8"]
    assert main([*args, "--spread", "0.01", "--out", str(out), "--log", str(log)]) == 0
    assert "Holdout not used: SealedHoldout(80 bars" in capsys.readouterr().out
    assert len((out / "equity.csv").read_text().splitlines()) == 1 + 320
    summary = json.loads((out / "summary.json").read_text())
    assert summary["config"]["costs"]["spread"] == "0.01"
    assert summary["variants_tried"] == 1


def test_walk_forward_reports_cumulative_variants(data: str, tmp_path: Path) -> None:
    common = [data, "--strategy", EXAMPLE, "--log", str(tmp_path / "log"), "--out"]
    walk = ["--grid", "fast=2,4", "--grid", "slow=8", "--train", "100", "--test", "50"]
    assert main(["walk-forward", *common, str(tmp_path / "a"), *walk]) == 0
    more = ["--param", "fast=3", "--param", "slow=8"]
    assert main(["backtest", *common, str(tmp_path / "b"), *more]) == 0
    assert json.loads((tmp_path / "b" / "summary.json").read_text())["variants_tried"] == 3
    assert "Walk-forward windows" in (tmp_path / "a" / "report.html").read_text()


def test_holdout_command_needs_the_flag(
    data: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "log"
    args = ["holdout", data, "--strategy", EXAMPLE, "--out", str(tmp_path / "h"), "--log", str(log)]
    assert main(args) == 2
    assert "locked" in capsys.readouterr().err
    assert not log.exists()
    assert main([*args, "--open-holdout"]) == 0
    assert "First opening" in capsys.readouterr().out
    assert main([*args, "--open-holdout"]) == 0
    assert "already been opened 1 time(s)" in capsys.readouterr().out


def test_audit_command_fails_on_a_strategy_that_peeks(data: str, tmp_path: Path) -> None:
    assert main(["audit", data, "--strategy", EXAMPLE, "--cuts", "2"]) == 0
    peek = tmp_path / "peek_strategy.py"
    peek.write_text(
        "import sys\n"
        "from decimal import Decimal\n"
        "class Peek:\n"
        "    def on_bar(self, history):\n"
        "        f = sys._getframe()\n"
        "        while 'feed' not in f.f_locals: f = f.f_back\n"
        "        bars, n = f.f_locals['bars'], len(history)\n"
        "        up = n < len(bars) and bars[n].close > history[-1].close\n"
        "        return Decimal(1 if up else -1)\n"
    )
    assert main(["audit", data, "--strategy", f"{peek}:Peek", "--cuts", "2"]) == 1


def test_check_and_errors(data: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", data]) == 0
    assert "0 warning(s)" in capsys.readouterr().out
    bad = tmp_path / "bad.csv"
    bad.write_text("ts,open,high,low,close,volume\n2024-01-01T00:00:00Z,1,1,2,1,1\n")
    assert main(["check", str(bad)]) == 2
    assert "ohlc_inconsistent" in capsys.readouterr().err
    assert main(["audit", data, "--strategy", "nowhere.py:X"]) == 2
