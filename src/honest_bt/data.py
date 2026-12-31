"""Bars: the immutable price container, file loading, quality checks and synthetic data.

``Bars`` is both the full data set and the ``history`` a strategy receives. In the second case
the object physically holds closed bars only: the engine appends each bar to a private feed
after that bar has closed, so there is no parent array with the future behind it.
"""

from __future__ import annotations

import csv
import hashlib
import random
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, NamedTuple, overload

PRICE_COLUMNS = ("open", "high", "low", "close", "volume")
COLUMNS = ("ts", "symbol", *PRICE_COLUMNS)
DEFAULT_SYMBOL = "UNKNOWN"


class DataQualityError(ValueError):
    """The input data cannot be trusted. Nothing is ever repaired silently."""


class Bar(NamedTuple):
    """One closed bar. ``ts`` is the bar's OPEN time in UTC.

    A named tuple, because even ``object.__setattr__`` cannot modify a tuple in place.
    """

    ts: datetime
    symbol: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


class Bars(Sequence[Bar]):
    """Immutable, time-ordered sequence of bars for one symbol.

    Supports ``len``, iteration, ``bars[-1]`` and slices (which return ``Bars``). An index
    outside the sequence raises ``IndexError``; there is no way to index past the last bar.
    """

    __slots__ = ("_n", "_store")

    _store: list[Bar]
    _n: int

    def __init__(self, bars: Iterable[Bar] = ()) -> None:
        store = list(bars)
        report = check_bars(store)
        if report.errors:
            shown = "; ".join(str(issue) for issue in report.errors[:5])
            raise DataQualityError(f"{len(report.errors)} data error(s): {shown}")
        object.__setattr__(self, "_store", store)
        object.__setattr__(self, "_n", len(store))

    @classmethod
    def _view(cls, store: list[Bar], n: int) -> Bars:
        """Wrap already validated bars without copying. Internal."""
        view = object.__new__(cls)
        object.__setattr__(view, "_store", store)
        object.__setattr__(view, "_n", n)
        return view

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("Bars is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("Bars is immutable")

    def __len__(self) -> int:
        return self._n

    @overload
    def __getitem__(self, index: int) -> Bar: ...
    @overload
    def __getitem__(self, index: slice) -> Bars: ...
    def __getitem__(self, index: int | slice) -> Bar | Bars:
        if isinstance(index, slice):
            start, stop, step = index.indices(self._n)
            if step != 1:
                raise ValueError("Bars slices must be contiguous and in time order (step 1)")
            part = self._store[start:stop]
            return Bars._view(part, len(part))
        position = index + self._n if index < 0 else index
        if not 0 <= position < self._n:
            raise IndexError(f"bar index {index} out of range for {self._n} closed bars")
        return self._store[position]

    def __iter__(self) -> Iterator[Bar]:
        for i in range(self._n):
            yield self._store[i]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Bars):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other, strict=True))

    def __hash__(self) -> int:
        return hash((self._n, self[0] if self._n else None, self[-1] if self._n else None))

    def __repr__(self) -> str:
        if not self._n:
            return "Bars(empty)"
        return (
            f"Bars({self.symbol}, n={self._n}, "
            f"{self[0].ts.isoformat()} .. {self[-1].ts.isoformat()})"
        )

    def _tail(self, last: int | None) -> list[Bar]:
        if last is not None and last < 0:
            raise ValueError("last must be >= 0")
        start = 0 if last is None else max(0, self._n - last)
        return self._store[start : self._n]

    @property
    def symbol(self) -> str:
        return self._store[0].symbol if self._n else DEFAULT_SYMBOL

    def timestamps(self, last: int | None = None) -> tuple[datetime, ...]:
        """Bar open times; ``last`` limits the result to the most recent bars."""
        return tuple(b.ts for b in self._tail(last))

    def opens(self, last: int | None = None) -> tuple[Decimal, ...]:
        return tuple(b.open for b in self._tail(last))

    def highs(self, last: int | None = None) -> tuple[Decimal, ...]:
        return tuple(b.high for b in self._tail(last))

    def lows(self, last: int | None = None) -> tuple[Decimal, ...]:
        return tuple(b.low for b in self._tail(last))

    def closes(self, last: int | None = None) -> tuple[Decimal, ...]:
        return tuple(b.close for b in self._tail(last))

    def volumes(self, last: int | None = None) -> tuple[Decimal, ...]:
        return tuple(b.volume for b in self._tail(last))

    def between(self, start: datetime | None = None, end: datetime | None = None) -> Bars:
        """Bars with ``start <= ts < end``."""
        part = [b for b in self if (start is None or b.ts >= start) and (end is None or b.ts < end)]
        return Bars._view(part, len(part))

    def fingerprint(self) -> str:
        """SHA-256 over the canonical CSV form. Identifies the exact data a run used."""
        digest = hashlib.sha256()
        for bar in self:
            digest.update((",".join(_csv_row(bar)) + "\n").encode())
        return digest.hexdigest()


# --------------------------------------------------------------------------- quality checks


class Issue(NamedTuple):
    severity: Literal["error", "warning"]
    code: str
    ts: datetime | None
    detail: str

    def __str__(self) -> str:
        where = f" at {self.ts.isoformat()}" if self.ts else ""
        return f"{self.code}{where}: {self.detail}"


class QualityReport(NamedTuple):
    n_bars: int
    interval: timedelta | None
    issues: tuple[Issue, ...]

    @property
    def errors(self) -> tuple[Issue, ...]:
        return tuple(i for i in self.issues if i.severity == "error")

    @property
    def warnings(self) -> tuple[Issue, ...]:
        return tuple(i for i in self.issues if i.severity == "warning")


def check_bars(bars: Iterable[Bar], *, jump_threshold: Decimal = Decimal("0.25")) -> QualityReport:
    """Check bars without changing them.

    Errors make the data unusable (``Bars`` refuses to be built from it). Warnings - gaps,
    zero volume, close-to-open jumps above ``jump_threshold`` - may be legitimate, so they are
    reported and left to the reader.
    """
    rows = list(bars)
    issues: list[Issue] = []

    def error(code: str, ts: datetime | None, detail: str) -> None:
        issues.append(Issue("error", code, ts, detail))

    def warn(code: str, ts: datetime | None, detail: str) -> None:
        issues.append(Issue("warning", code, ts, detail))

    steps: Counter[timedelta] = Counter()
    aware = True
    previous: Bar | None = None
    for bar in rows:
        ts = bar.ts
        if ts.utcoffset() != timedelta(0):
            error("not_utc", ts, "timestamp must be timezone-aware UTC")
            aware = False
            continue
        numbers = (bar.open, bar.high, bar.low, bar.close, bar.volume)
        if not all(isinstance(x, Decimal) and x.is_finite() for x in numbers):
            error("not_finite", ts, "prices and volume must be finite Decimals")
            previous = None
            continue
        if min(bar.open, bar.high, bar.low, bar.close) <= 0:
            error("non_positive_price", ts, "prices must be > 0")
        if bar.volume < 0:
            error("negative_volume", ts, f"volume {bar.volume}")
        if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close):
            error("ohlc_inconsistent", ts, "high/low do not contain open and close")
        if bar.volume == 0:
            warn("zero_volume", ts, "no volume")
        if previous is not None:
            if bar.symbol != previous.symbol:
                error("mixed_symbols", ts, f"{previous.symbol} and {bar.symbol}")
            if ts == previous.ts:
                error("duplicate_ts", ts, "same timestamp twice")
            elif ts < previous.ts:
                error("out_of_order", ts, f"follows {previous.ts.isoformat()}")
            else:
                steps[ts - previous.ts] += 1
            if previous.close > 0 and abs(bar.open / previous.close - 1) > jump_threshold:
                warn("price_jump", ts, f"open {bar.open} after close {previous.close}")
        previous = bar

    # Most common spacing; ties go to the shorter one so the result is deterministic.
    interval = min(steps, key=lambda s: (-steps[s], s)) if steps else None
    if interval is not None and aware:
        for a, b in pairwise(rows):
            if b.ts - a.ts > interval:
                warn("gap", b.ts, f"{b.ts - a.ts} since previous bar, expected {interval}")
    return QualityReport(len(rows), interval, tuple(issues))


# --------------------------------------------------------------------------- files


def canonical(value: Decimal) -> Decimal:
    """Strip trailing zeros so 1.50 (CSV) and 1.500000 (Parquet) behave identically."""
    if not value.is_finite():
        return value
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    if value == 0:
        return Decimal(0)
    kept = list(digits)
    while exponent < 0 and kept[-1] == 0:
        kept.pop()
        exponent += 1
    if exponent > 0:
        kept.extend([0] * exponent)
        exponent = 0
    return Decimal((sign, tuple(kept), exponent))


def _to_decimal(raw: Any, column: str, row: int) -> Decimal:
    if raw is None or raw == "":
        raise DataQualityError(f"row {row}: missing value in column '{column}'")
    try:
        # repr() of a float is its shortest round-trip form: 0.1 becomes Decimal("0.1").
        value = Decimal(repr(raw)) if isinstance(raw, float) else Decimal(raw)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise DataQualityError(f"row {row}: bad number {raw!r} in column '{column}'") from exc
    return canonical(value)


def _to_utc(raw: Any, row: int, assume_utc: bool) -> datetime:
    try:
        ts = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw))
    except ValueError as exc:
        raise DataQualityError(f"row {row}: bad timestamp {raw!r}") from exc
    if ts.tzinfo is None:
        if not assume_utc:
            raise DataQualityError(
                f"row {row}: timestamp {raw!r} has no timezone; "
                "pass assume_utc=True only if you know it is UTC"
            )
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _read_rows(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            rows: list[dict[str, Any]] = list(reader)
            return list(reader.fieldnames or ()), rows
    if path.suffix.lower() in (".parquet", ".pq"):
        import pyarrow as pa
        import pyarrow.parquet as pq

        table = pq.read_table(path)
        if "ts" in table.column_names:
            index = table.column_names.index("ts")
            kind = table.schema.field("ts").type
            if pa.types.is_timestamp(kind):
                # Safe cast: raises instead of dropping sub-microsecond digits.
                table = table.set_column(
                    index, "ts", table.column("ts").cast(pa.timestamp("us", tz=kind.tz))
                )
        return list(table.column_names), table.to_pylist()
    raise ValueError(f"unsupported file type '{path.suffix}' (use .csv or .parquet)")


def load_bars(path: str | Path, *, symbol: str | None = None, assume_utc: bool = False) -> Bars:
    """Load one symbol from CSV or Parquet and validate it.

    ``symbol`` selects rows when the file has a symbol column, and names the data when it does
    not. A file holding several symbols needs an explicit choice.
    """
    names, rows = _read_rows(Path(path))
    missing = [c for c in ("ts", *PRICE_COLUMNS) if c not in names]
    if missing:
        raise DataQualityError(f"missing column(s): {', '.join(missing)}")
    has_symbol = "symbol" in names
    bars: list[Bar] = []
    for number, row in enumerate(rows, start=1):
        name = str(row["symbol"]) if has_symbol else (symbol or DEFAULT_SYMBOL)
        if has_symbol and symbol is not None and name != symbol:
            continue
        values = [_to_decimal(row[c], c, number) for c in PRICE_COLUMNS]
        bars.append(Bar(_to_utc(row["ts"], number, assume_utc), name, *values))
    if not bars:
        raise DataQualityError("no bars" + (f" for symbol {symbol!r}" if symbol else ""))
    found = sorted({b.symbol for b in bars})
    if len(found) > 1:
        raise DataQualityError(f"file holds several symbols {found}; pass symbol=...")
    return Bars(bars)


def _csv_row(bar: Bar) -> list[str]:
    return [bar.ts.isoformat(), bar.symbol, *(format(canonical(v), "f") for v in bar[2:])]


def write_bars(bars: Bars, path: str | Path) -> None:
    """Write CSV or Parquet in the shared Bars format."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".csv":
        with target.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(COLUMNS)
            writer.writerows(_csv_row(b) for b in bars)
        return
    if target.suffix.lower() in (".parquet", ".pq"):
        import pyarrow as pa
        import pyarrow.parquet as pq

        number = pa.decimal128(38, 12)  # raises if a value needs more than 12 decimals
        fields = [("ts", pa.timestamp("us", tz="UTC")), ("symbol", pa.string())]
        schema = pa.schema(fields + [(c, number) for c in PRICE_COLUMNS])
        columns = {c: [getattr(b, c) for b in bars] for c in COLUMNS}
        pq.write_table(pa.table(columns, schema=schema), target)
        return
    raise ValueError(f"unsupported file type '{target.suffix}' (use .csv or .parquet)")


# --------------------------------------------------------------------------- synthetic data


def generate_bars(
    n: int,
    *,
    seed: int,
    symbol: str = "SYNTH",
    start: datetime = datetime(2020, 1, 1, tzinfo=UTC),
    interval: timedelta = timedelta(hours=1),
    start_price: Decimal = Decimal(100),
    volatility_bps: int = 40,
    drift_bps: Decimal = Decimal(0),
) -> Bars:
    """Generate a random walk with no exploitable pattern.

    ``volatility_bps`` is the approximate standard deviation of one bar's return. All arithmetic
    is on integers, so a seed gives the same bars on every platform and Python version.
    """
    if n < 1 or volatility_bps < 1 or start_price <= 0:
        raise ValueError("n, volatility_bps and start_price must be positive")
    rng = random.Random(seed)
    scale = 10**4  # price ticks per unit
    steps = 8  # sub-steps per bar; the bar's high and low come from this path

    def shock() -> int:
        # Sum of 12 uniforms is close to normal with variance 12 * (2**16)**2 / 12.
        return sum(rng.getrandbits(16) for _ in range(12)) - 6 * (2**16 - 1)

    # price * shock * vol_bps / (2**16 * 10_000 * sqrt(8)); sqrt(8) = 2828/1000
    denominator = 2**16 * 10_000 * 2828
    drift_num, drift_den = (drift_bps / 10_000 / steps).as_integer_ratio()
    price = int(start_price * scale)
    if price < 1:
        raise ValueError("start_price is below the generator's resolution of 0.0001")
    bars: list[Bar] = []
    for i in range(n):
        path = [price]
        for _ in range(steps):
            move = price * shock() * volatility_bps * 1000 // denominator
            price = max(1, price + move + price * drift_num // drift_den)
            path.append(price)
        volume = 100 + rng.getrandbits(10)
        ohlc = (path[0], max(path), min(path), path[-1])
        values = [canonical(Decimal(v) / scale) for v in ohlc] + [Decimal(volume)]
        bars.append(Bar(start + i * interval, symbol, *values))
    return Bars(bars)
