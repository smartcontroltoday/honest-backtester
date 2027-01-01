from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from honest_bt.data import Bar, Bars

T0 = datetime(2024, 1, 1, tzinfo=UTC)


class Scripted:
    """Returns prepared answers one by one, then repeats the last one."""

    def __init__(self, answers: Sequence[D]) -> None:
        self.answers = answers

    def on_bar(self, history: Bars) -> D:
        return self.answers[min(len(history), len(self.answers)) - 1]


def make_bars(*ohlc: tuple[object, object, object, object], step_hours: int = 24) -> Bars:
    return Bars(
        Bar(T0 + timedelta(hours=i * step_hours), "X", *[D(str(v)) for v in row], D(1))  # type: ignore[call-arg]
        for i, row in enumerate(ohlc)
    )
