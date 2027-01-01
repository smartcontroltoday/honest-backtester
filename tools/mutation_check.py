"""Can the tests fail? Break the code in known ways and list the tests that notice.

    uv run python tools/mutation_check.py

Works on a temporary copy of the repository; the working tree is not touched.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
MUTATIONS = [
    ("history is a view over the full data", "engine.py",
     "Bars._view(feed, len(feed))", "Bars._view(bars._store, len(feed))"),
    ("history contains the next bar", "engine.py",
     "feed.append(bar)", "feed.append(bars[min(index + 1, last_index)])"),
    ("signal also fills on its own bar", "engine.py",
     "            working = signal\n",
     "            working = signal\n            ledger.apply("
     "market_fill(Decimal(1), bar.open, Reason.MARKET, config.costs), bar, index)\n"),
    ("equity uses the next close", "engine.py",
     "ledger.equity(bar.close)", "ledger.equity(bars[min(index + 1, last_index)].close)"),
    ("financing uses today's close", "engine.py",
     "self.position * previous.close", "self.position * bar.close"),
    ("strategy can change the decimal context", "engine.py",
     "with localcontext(engine_context(28)):", "if True:"),
    ("take profit wins over stop loss", "execution.py",
     "        profit_reached = False\n", "        loss_reached = not profit_reached\n"),
    ("limit fills on a touch", "execution.py",
     "touch(mid, direction)) > 0", "touch(mid, direction)) >= 0"),
    ("gap through a stop fills at the stop price", "execution.py",
     "-position, bar.open, Reason.STOP_LOSS", "-position, loss, Reason.STOP_LOSS"),
    ("no slippage", "execution.py",
     "mid + sign(qty) * (half + slip)", "mid + sign(qty) * half"),
    ("holdout opens without the flag", "validation.py", "if not open_holdout:", "if False:"),
    ("parameters are chosen with test data", "validation.py",
     "run_backtest(train, factory", "run_backtest(both, factory"),
    ("the report contains the clock", "report.py",
     "<p>Research tool", "<p>{__import__('time').time_ns()} Research tool"),
]  # fmt: skip


def main() -> int:
    survived = 0
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / "repo"
        skip = shutil.ignore_patterns(".git", ".venv", ".*_cache", ".hypothesis", "out", "dist")
        shutil.copytree(ROOT, copy, ignore=skip)
        env = {**os.environ, "PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1"}

        def failing() -> list[str]:
            run = subprocess.run(
                [sys.executable, "-m", "pytest", "--tb=no", "-p", "no:cacheprovider"],
                cwd=copy, env=env, capture_output=True, text=True, check=False,
            )  # fmt: skip
            return sorted(set(re.findall(r"(?m)^FAILED tests/([^\s\[]+)", run.stdout)))

        if failing():
            raise SystemExit("the tests must pass before the code is broken on purpose")
        for name, file, old, new in MUTATIONS:
            path = copy / "src" / "honest_bt" / file
            original = path.read_text()
            if original.count(old) != 1:
                raise SystemExit(f"{name}: expected exactly one match in {file}")
            path.write_text(original.replace(old, new))
            tests = failing()
            path.write_text(original)
            survived += not tests
            print(f"{'caught' if tests else 'MISSED'}: {name} ({len(tests)} failing tests)")
            for test in tests:
                print(f"    {test}")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
