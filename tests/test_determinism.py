from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path

from helpers import Scripted

from honest_bt import BacktestConfig, CostModel, generate_bars, run_backtest, write_outputs

ROOT = Path(__file__).parent.parent


def test_two_processes_write_byte_identical_files(tmp_path: Path) -> None:
    """Different hash seeds, time zones and directories. Only the run log reads the clock."""
    trees = []
    for name, hash_seed, zone in (("a", "1", "UTC"), ("b", "2", "Asia/Tokyo")):
        out = tmp_path / name
        subprocess.run(
            [sys.executable, str(ROOT / "examples" / "sma_cross.py"), "--out", str(out)],
            check=True,
            capture_output=True,
            env={**os.environ, "PYTHONHASHSEED": hash_seed, "TZ": zone},
        )
        files = sorted(p for p in out.rglob("*") if p.is_file() and p.name != "runs.jsonl")
        trees.append({str(p.relative_to(out)): p.read_bytes() for p in files})
    assert len(trees[0]) == 13  # data + 2 x 6 output files
    assert trees[0] == trees[1]


def test_result_is_the_same_on_every_platform(tmp_path: Path) -> None:
    """Golden hashes: no float is involved, so Linux CI must reproduce them exactly.

    They change only if the generator, the engine or the metrics change on purpose.
    """
    costs = CostModel(commission_bps=D(3), spread_bps=D(2), financing_long=D("0.05"))
    script = Scripted([D((i // 9) % 3 - 1) for i in range(500)])
    result = run_backtest(generate_bars(500, seed=42), script, BacktestConfig(costs=costs))
    write_outputs(tmp_path, result)
    digests = {
        name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()[:16]
        for name in ("equity.csv", "trades.csv", "summary.json")
    }
    assert digests == {
        "equity.csv": "a1b31a6db01ed65c",
        "trades.csv": "93a9e2af30aa2b45",
        "summary.json": "3a0e1757aaab8e42",
    }
