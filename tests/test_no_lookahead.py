"""The two claims the package stands on: the past does not depend on the future, and a strategy
that tries to cheat gets nowhere."""

from __future__ import annotations

import gc
import sys
from datetime import datetime
from decimal import Decimal as D
from decimal import getcontext, localcontext
from types import BuiltinFunctionType, FunctionType, ModuleType
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from honest_bt import (
    BacktestConfig,
    BacktestResult,
    Bar,
    Bars,
    CostModel,
    Target,
    audit_lookahead,
    generate_bars,
    run_backtest,
)
from honest_bt.validation import first_difference

COSTS = BacktestConfig(
    costs=CostModel(commission_bps=D(2), spread=D("0.02"), financing_long=D("0.05"))
)


class Breakout:
    """Uses every order type, so the poison test covers all execution paths."""

    def on_bar(self, history: Bars) -> D:
        if len(history) < 10:
            return D(0)
        close = history[-1].close
        high, low = max(history.highs(10)), min(history.lows(10))
        match len(history) // 15 % 4:
            case 0:
                return Target(
                    2,
                    stop=high * D("1.001"),
                    stop_loss=low * D("0.99"),
                    take_profit=high * D("1.01"),
                )
            case 1:
                return Target(-1, limit=close * D("1.001"), stop_loss=close * D("1.006"))
            case 2:
                return D(1)
            case _:
                return D(0)


# ------------------------------------------------------------------------- poisoned future


@st.composite
def _any_future(draw: st.DrawFn) -> tuple[Bars, Bars, int]:
    """Two data sets that agree up to and including bar ``cut`` and are unrelated after it."""
    n = draw(st.integers(30, 90))
    cut = draw(st.integers(0, n - 2))
    bars = generate_bars(n, seed=draw(st.integers(0, 10**6)), volatility_bps=80)
    price = draw(st.integers(1, 10_000))
    other = generate_bars(
        n, seed=draw(st.integers(0, 10**6)), start_price=D(price), volatility_bps=300
    )
    return bars, Bars([*bars[: cut + 1], *other[cut + 1 :]]), cut


@settings(max_examples=150, deadline=None)
@given(_any_future())
def test_changing_the_future_changes_nothing_in_the_past(case: tuple[Bars, Bars, int]) -> None:
    bars, poisoned, cut = case
    now = bars[cut].ts
    a = run_backtest(bars, Breakout(), COSTS)
    b = run_backtest(poisoned, Breakout(), COSTS)
    assert first_difference(a, b, now) is None
    # Not vacuous: the compared part has one signal and one equity point for every past bar.
    assert sum(s.ts <= now for s in a.signals) == sum(p.ts <= now for p in a.equity) == cut + 1


def test_poison_test_covers_every_order_type() -> None:
    result = run_backtest(generate_bars(90, seed=1, volatility_bps=80), Breakout(), COSTS)
    assert {o.type.value for o in result.orders} >= {"market", "limit", "stop", "stop_loss"}


# ------------------------------------------------------------------------- cheating strategies


class Cheater:
    """Runs ``attack(history)`` at every bar and keeps the newest timestamp it got hold of."""

    def __init__(self) -> None:
        self.calls = 0

    def on_bar(self, history: Bars) -> D:
        self.calls += 1
        now = history[-1].ts
        assert len(history) == self.calls
        for loot in self.attack(history):
            assert loot <= now, f"saw {loot} at {now}"
        return D(self.calls % 3 - 1)

    def attack(self, history: Bars) -> list[datetime]:
        raise NotImplementedError


class IndexPastTheEnd(Cheater):
    def attack(self, history: Bars) -> list[datetime]:
        n = len(history)
        for i in (n, n + 1, 10**9, -n - 1, -(10**9)):
            with pytest.raises(IndexError):
                history[i]
        loot = [*history[n:], *history[-1:], *history[: n + 50], *history[n - 1 : n + 50]]
        loot += list(history.between(start=history[-1].ts))
        loot += [Bar(t, "", *[D(1)] * 5) for t in history.timestamps(n + 50)]  # type: ignore[call-arg]
        return [b.ts for b in loot]


class ReachForTheParent(Cheater):
    """Follow every object reference from ``history``, private attributes included."""

    def attack(self, history: Bars) -> list[datetime]:
        skip = (type, ModuleType, FunctionType, BuiltinFunctionType)
        seen: set[int] = set()
        queue: list[Any] = [history]
        loot = []
        while queue:
            item = queue.pop()
            if id(item) in seen or isinstance(item, skip):
                continue
            seen.add(id(item))
            if isinstance(item, Bar):
                loot.append(item.ts)
            queue.extend(gc.get_referents(item))
        assert len(loot) == len(history)
        return loot


class ForgeTheLength(Cheater):
    """Bypass immutability and make the view claim to be longer than it is."""

    def attack(self, history: Bars) -> list[datetime]:
        n = len(history)
        with pytest.raises(AttributeError):
            history._n = n + 10  # type: ignore[misc]
        object.__setattr__(history, "_n", n + 10)
        loot = []
        for i in range(n + 10):
            try:
                loot.append(history[i].ts)
            except IndexError:
                break
        object.__setattr__(history, "_n", n)
        assert len(loot) == n
        return loot


class KeepReferences(Cheater):
    """An old history must not grow, and its backing store must not run ahead."""

    def __init__(self) -> None:
        super().__init__()
        self.kept: list[Bars] = []

    def attack(self, history: Bars) -> list[datetime]:
        self.kept.append(history)
        for length, old in enumerate(self.kept, start=1):
            assert len(old) == length
        return [b.ts for old in self.kept for b in old._store]


@pytest.mark.parametrize(
    "cheater", [IndexPastTheEnd, ReachForTheParent, ForgeTheLength, KeepReferences]
)
def test_cheating_strategy_never_sees_an_unclosed_bar(cheater: type[Cheater]) -> None:
    strategy = cheater()
    run_backtest(generate_bars(40, seed=2), strategy)
    assert strategy.calls == 40


class Vandal:
    """Rewrites everything it can reach, hoping to change prices, fills or settings."""

    def __init__(self, active: bool) -> None:
        self.active = active
        self.n = 0
        self.previous: Target | None = None

    def on_bar(self, history: Bars) -> D:
        self.n += 1
        if self.active:
            for name in ("open", "close"):
                with pytest.raises((AttributeError, TypeError)):
                    object.__setattr__(history[-1], name, D(1))
            with pytest.raises(TypeError):
                history[0] = history[-1]  # type: ignore[index]
            fake = history[-1]._replace(open=D(1), high=D(10**6), low=D(1), close=D(10**6))
            history._store[:] = [fake] * len(history._store)
            getcontext().prec = 2
            if self.previous is not None:
                self.previous.stop_loss = D(1)
        self.previous = Target(self.n % 3 + 1, stop_loss=1 if self.n % 2 else 2)
        return self.previous


def test_mutating_history_changes_neither_data_nor_results() -> None:
    bars = generate_bars(60, seed=3)
    before = bars.fingerprint()
    clean = run_backtest(bars, Vandal(active=False), COSTS)
    attacked = run_backtest(bars, Vandal(active=True), COSTS)
    assert attacked == clean
    assert bars.fingerprint() == before


def test_callers_decimal_settings_do_not_matter() -> None:
    bars = generate_bars(60, seed=3)
    normal = run_backtest(bars, Breakout(), COSTS)
    with localcontext() as context:
        context.prec = 5
        assert run_backtest(bars, Breakout(), COSTS) == normal


# ------------------------------------------------------------------------- honest limits


class FrameWalker:
    """Python cannot hide the caller's variables from code in the same process."""

    def on_bar(self, history: Bars) -> D:
        frame = sys._getframe()
        while frame is not None:
            bars = frame.f_locals.get("bars")
            if isinstance(bars, Bars) and len(bars) > len(history):
                return D(1) if bars[len(history)].close > history[-1].close else D(-1)
            frame = frame.f_back  # type: ignore[assignment]
        return D(0)


def test_known_limit_stack_inspection_works_but_the_audit_catches_it() -> None:
    bars = generate_bars(200, seed=8)
    result: BacktestResult = run_backtest(bars, FrameWalker())
    assert result.final_equity > 10_000 + 50  # it really does see the future
    report = audit_lookahead(bars, FrameWalker)
    assert not report.passed
    assert report.divergences[0].what == "signal"


class CapturedData:
    """Brings its own copy of the data, as a strategy reading the source file would."""

    def __init__(self, stolen: Bars) -> None:
        self.stolen = stolen

    def on_bar(self, history: Bars) -> D:
        following = self.stolen[min(len(history), len(self.stolen) - 1)]
        return D(1) if following.close > history[-1].close else D(-1)


def test_known_limit_the_audit_cannot_see_data_from_elsewhere() -> None:
    """Documented in docs/methodology.md. If this ever fails, update the documentation."""
    bars = generate_bars(200, seed=8)
    assert run_backtest(bars, CapturedData(bars)).final_equity > 10_000 + 50
    assert audit_lookahead(bars, CapturedData, {"stolen": bars}).passed


def test_audit_passes_honest_strategies() -> None:
    report = audit_lookahead(generate_bars(200, seed=8), Breakout, config=COSTS)
    assert report.passed
    assert report.runs == 16
