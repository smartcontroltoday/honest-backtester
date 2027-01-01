# Methodology

## Time

`ts` is the open time of a bar. The loop for bar t is: charge financing for the time since bar
t-1, execute the instructions given at the close of t-1, mark equity at the close of t, show bar t
to the strategy. So a decision made with bar t is filled at the open of t+1 or later, and a
decision on the last bar is never filled.

## Fills inside one bar

OHLC prices are treated as **mid** prices. A bar says which prices were reached, not in which order.

| Order | Triggered when | Fill price |
|---|---|---|
| Market | always | open ± (half spread + slippage) |
| Stop, stop loss | mid touches the level | level ± (half spread + slippage); if the bar opens beyond it, the open |
| Limit, take profit | bid/ask trades **through** the level; a touch is not enough | the level, no slippage; if the open is already better, the open's bid/ask |

If the bar leaves the order of events open, the worse outcome is taken:

* stop loss and take profit both in range: **stop loss**;
* entry order and stop loss both in range: entered, then stopped out;
* limit entry and take profit both in range: entered, but the profit counts only if the close is
  beyond it, because the favourable extreme may have come before the entry;
* open position, scale-in limit and take profit in range: profit on the old position only;
* open position, scale-out limit and stop loss in range: the whole position is stopped.

`test_engine_result_is_the_worst_path_that_can_really_happen` checks this against an independent
simulator that walks the price unit by unit: with zero costs the engine's result must equal the
worst of the possible paths (high first, low first, each with and without an early visit to the
entry price).

What stays optimistic: unlimited liquidity at the fill price, no partial fills, no queue position,
no rejected orders, constant spread and slippage.

## Costs

Every fill pays half the spread. Market and stop fills also pay slippage. Commission is
`max(minimum, per unit + bps of notional)` per fill; a reversal is one fill. Financing is annual
rate x notional at the previous close x elapsed time / 365 days, charged on the next bar. Weekend
time therefore counts. The reported spread and slippage totals are already contained in the PnL;
they are shown so that they can be questioned.

All costs default to zero and the report lists them, so a zero-cost run is visible as such.

## Metrics

* Net return: final equity / initial cash - 1. An open position is marked at the last close.
* Drawdown: loss from the running peak of bar-close equity. Intrabar drawdown is not measured and
  is larger.
* Sharpe: mean / sample standard deviation of per-bar returns x sqrt(bars per year), risk-free
  rate 0. Sortino: same numerator, root mean square of negative returns as denominator. Bars per
  year come from the data's own time span unless given.
* Profit factor and win rate: closed flat-to-flat trades after commission and financing.
* Exposure: share of bar closes with an open position.
* Undefined values (no trades, no losses) are `n/a`, never 0 or infinity.

An annualised Sharpe ratio has a standard error of roughly 1 / sqrt(years). On three months of
data that is about 2, so a Sharpe of 1.5 there says nothing.

## Validation

**Walk-forward.** For each window all variants run on the training bars, the best by the objective
trades the following test bars, and only test parts are joined into the reported curve. Test parts
do not overlap, start flat and are closed with costs at the end of each window.

**Holdout.** `split_holdout` separates the last part of the data and the CLI does it by default.
Opening it needs an explicit flag and is logged before the run. The log counts earlier openings of
any overlapping period for the same symbol. Deleting the log or reading the file directly defeats
this; the mechanism guards against accident and self-deception, not against intent.

**Variants.** The log counts distinct (strategy, parameters) pairs over all runs. Running with
default parameters and running with the same values written out count as two: the count errs on
the high side. Changing the code of a strategy is a new variant too, and the log cannot see that.

## What stops a strategy from looking ahead, and what does not

The strategy receives a `Bars` object backed by a list into which the engine puts each bar only
after it closed. Future bars are not hidden behind an interface; they are not in the object. Tests
in `tests/test_no_lookahead.py` try: indexing past the end and with large negative numbers, slices,
following every reference reachable from the object including private ones, forging its length,
keeping old histories, and overwriting its contents. Bars are tuples and cannot be edited in
place. Overwriting the private list only changes what the same strategy sees later; prices, fills
and equity come from the engine's own data.

Python has no security boundary inside one process. A strategy can still:

1. walk the call stack (`sys._getframe`) or scan the heap (`gc.get_objects`) and find the engine's
   data;
2. read the data file itself, or receive the data in its constructor;
3. remember prices in a global variable from an earlier run over the same period;
4. monkeypatch this package.

`audit_lookahead` detects route 1: it reruns the strategy on data with a changed future and
compares the past. It does not detect route 2, and a test documents that. Route 3 is detected only
if the remembered data differ from the poisoned data at the cut in a way that changes decisions.
For untrusted code, run the strategy in a separate process that is sent one closed bar at a time
and has no access to the data file. This package does not do that.

The more common leak is none of these: a parameter, an indicator or a list of symbols chosen after
seeing the whole period. No code can detect it. The holdout and the variant count exist for it.

## Determinism

Accounting and metrics use `Decimal` with a fixed private context (50 digits), and the generator
uses integers, so results do not depend on platform, hash seed, time zone or the caller's decimal
settings. Output files contain no clock. The only file with timestamps is the run log. The report
shows the variant count from that log, so the log is one of a report's inputs.
