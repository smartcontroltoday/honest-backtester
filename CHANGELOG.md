# Changelog

## 0.1.0 - 2027-01-01

First version.

- CSV and Parquet loading with quality checks; integer-based synthetic data generator.
- Event-driven engine: market, limit and stop orders, protective stop loss and take profit, worst
  case inside the bar, fills no earlier than the next open.
- Commission, spread, slippage and financing.
- Metrics, self-contained HTML report, CSV and JSON output.
- Look-ahead audit, walk-forward, sealed holdout, log of variants and holdout openings.
- Command line `honest-bt`.
