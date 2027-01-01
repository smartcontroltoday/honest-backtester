from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import given
from hypothesis import strategies as st

from honest_bt.data import (
    Bar,
    Bars,
    DataQualityError,
    canonical,
    check_bars,
    generate_bars,
    load_bars,
    write_bars,
)

T0 = datetime(2024, 1, 1, tzinfo=UTC)


def bar(i: int = 0, **changes: object) -> Bar:
    base = Bar(T0 + timedelta(hours=i), "X", D(10), D(12), D(9), D(11), D(5))
    return base._replace(**changes)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([bar(0), bar(0)], "duplicate_ts"),
        ([bar(1), bar(0)], "out_of_order"),
        ([bar(high=D("10.5"))], "ohlc_inconsistent"),
        ([bar(low=D("10.5"))], "ohlc_inconsistent"),
        ([bar(low=D(0))], "non_positive_price"),
        ([bar(volume=D(-1))], "negative_volume"),
        ([bar(close=D("NaN"))], "not_finite"),
        ([bar(ts=datetime(2024, 1, 1))], "not_utc"),  # noqa: DTZ001
        ([bar(0), bar(1, symbol="Y")], "mixed_symbols"),
    ],
)
def test_bad_data_is_reported_and_refused(rows: list[Bar], code: str) -> None:
    assert code in {i.code for i in check_bars(rows).errors}
    with pytest.raises(DataQualityError, match=code):
        Bars(rows)


def test_suspicious_data_is_a_warning() -> None:
    rows = [bar(0), bar(1), bar(2), bar(5, volume=D(0)), bar(6, open=D(20), high=D(20))]
    report = check_bars(rows)
    assert not report.errors
    assert {i.code for i in report.warnings} == {"gap", "zero_volume", "price_jump"}
    assert report.interval == timedelta(hours=1)


def test_csv_and_parquet_give_identical_bars(tmp_path: Path) -> None:
    bars = generate_bars(50, seed=3)
    for name in ("a.csv", "a.parquet"):
        write_bars(bars, tmp_path / name)
        loaded = load_bars(tmp_path / name)
        assert loaded == bars
        assert loaded.fingerprint() == bars.fingerprint()
        assert [str(b.close) for b in loaded] == [str(b.close) for b in bars]


def test_parquet_with_float_prices_and_other_timezone(tmp_path: Path) -> None:
    ts = pa.array([T0], pa.timestamp("ms", tz="Europe/Berlin"))
    table = pa.table({"ts": ts, **{c: [0.1] for c in ("open", "high", "low", "close", "volume")}})
    pq.write_table(table, tmp_path / "f.parquet")
    loaded = load_bars(tmp_path / "f.parquet", symbol="Z")
    assert loaded[0] == Bar(T0, "Z", *[D("0.1")] * 5)
    assert loaded[0].ts.utcoffset() == timedelta(0)


def _csv(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "x.csv"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_naive_timestamps_need_an_explicit_choice(tmp_path: Path) -> None:
    path = _csv(tmp_path, "ts,open,high,low,close,volume", "2024-01-01T00:00:00,1,1,1,1,1")
    with pytest.raises(DataQualityError, match="no timezone"):
        load_bars(path)
    assert load_bars(path, assume_utc=True)[0].ts == T0


def test_several_symbols_need_an_explicit_choice(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "ts,symbol,open,high,low,close,volume",
        "2024-01-01T00:00:00Z,A,1,1,1,1,1",
        "2024-01-01T00:00:00Z,B,2,2,2,2,1",
    )
    with pytest.raises(DataQualityError, match="several symbols"):
        load_bars(path)
    assert load_bars(path, symbol="B")[0].close == 2
    with pytest.raises(DataQualityError, match="no bars"):
        load_bars(path, symbol="C")


@pytest.mark.parametrize("cell", ["", "abc", "nan", "inf"])
def test_broken_cells_are_refused(tmp_path: Path, cell: str) -> None:
    path = _csv(tmp_path, "ts,open,high,low,close,volume", f"2024-01-01T00:00:00Z,1,1,1,{cell},1")
    with pytest.raises(DataQualityError):
        load_bars(path)


def test_missing_column(tmp_path: Path) -> None:
    with pytest.raises(DataQualityError, match="volume"):
        load_bars(_csv(tmp_path, "ts,open,high,low,close", "2024-01-01T00:00:00Z,1,1,1,1"))


def test_generator_depends_only_on_the_seed() -> None:
    assert generate_bars(100, seed=1) == generate_bars(100, seed=1)
    assert generate_bars(100, seed=1) != generate_bars(100, seed=2)
    # Same seed, longer series: the common part is unchanged.
    assert generate_bars(100, seed=1) == generate_bars(150, seed=1)[:100]


def test_generator_volatility_is_roughly_what_was_asked() -> None:
    bars = generate_bars(4000, seed=5, volatility_bps=50)
    returns = [float(b.close / b.open - 1) for b in bars]
    std = (sum(r * r for r in returns) / len(returns)) ** 0.5
    assert 0.0045 < std < 0.0055


@given(
    st.decimals(
        allow_nan=False, allow_infinity=False, places=6, min_value=-(10**9), max_value=10**9
    )
)
def test_canonical_keeps_the_value(value: D) -> None:
    result = canonical(value)
    assert result == value
    assert "E" not in str(canonical(abs(value).quantize(D("0.0001"))))
    assert canonical(result).as_tuple() == result.as_tuple()


def test_bars_sequence_behaviour() -> None:
    bars = generate_bars(10, seed=1)
    assert bars[-1] is bars[9]
    assert len(bars[2:5]) == 3
    assert isinstance(bars[2:5], Bars)
    assert bars.closes(3) == tuple(b.close for b in bars)[-3:]
    assert bars.closes(0) == ()
    assert bars.between(bars[2].ts, bars[4].ts) == bars[2:4]
    with pytest.raises(AttributeError):
        bars._n = 3  # type: ignore[misc]
    with pytest.raises(ValueError, match="step"):
        bars[::-1]
