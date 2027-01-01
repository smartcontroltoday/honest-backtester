# A backtest worked out by hand

`tests/test_hand_calculated.py` runs these 16 daily bars (`tests/fixtures/hand_calculated.csv`)
and compares every fill, every round trip and the totals with the numbers below.

Costs: commission 10 bps of notional, spread 0.20 (half = 0.10), slippage 0.05, financing on longs
3.65 % a year, which is exactly 0.0001 of notional a day. A market or stop buy therefore pays
price + 0.15, a sell receives price - 0.15. Limit fills get the limit price. Start: 10 000.

| Jan | O | H | L | C | Working since the previous close | Fill | Commission | Financing |
|---|---|---|---|---|---|---|---|---|
| 1 | 100 | 101 | 99 | 100 | - | - | | |
| 2 | 100 | 104 | 99 | 103 | target +10 | buy 10 at 100 + 0.15 = 100.15 | 1.0015 | |
| 3 | 104 | 106 | 103 | 105 | target +10 | - | | 10 x 103 x 0.0001 = 0.103 |
| 4 | 106 | 107 | 104 | 105 | target 0 | sell 10 at 106 - 0.15 = 105.85 | 1.0585 | 10 x 105 x 0.0001 = 0.105 |
| 5 | 105 | 106 | 101 | 102 | target -10, SL 108, TP 100 | sell 10 at 104.85 | 1.0485 | |
| 6 | 102 | 109 | 99 | 101 | same | SL and TP both inside the bar: SL, buy 10 at 108.15 | 1.0815 | |
| 7 | 101 | 103 | 100 | 102 | same | none: still short after a stop does not re-enter | | |
| 8 | 102 | 103 | 99 | 101 | +10 limit 100, SL 95, TP 104 | ask low 99.10 < 100: buy 10 at 100.00 | 1.0000 | |
| 9 | 101 | 105 | 100 | 104 | same | bid high 104.90 > 104: sell 10 at 104.00 | 1.0400 | 10 x 101 x 0.0001 = 0.101 |
| 10 | 104 | 105 | 103 | 104 | target 0 | none; the zero target also allows a new long after the take profit | | |
| 11 | 104 | 107 | 103 | 106 | +5 stop 106 | buy 5 at 106.15 | 0.53075 | |
| 12 | 107 | 108 | 104 | 105 | target +10 | buy 5 at 107.15 | 0.53575 | 5 x 106 x 0.0001 = 0.053 |
| 13 | 104 | 105 | 102 | 103 | target -10 | sell 20 at 103.85 (10 close, 10 open) | 2.0770 | 10 x 105 x 0.0001 = 0.105 |
| 14 | 100 | 101 | 98 | 99 | target 0 | buy 10 at 100.15 | 1.0015 | |
| 15 | 99 | 100 | 98 | 99.5 | +10, SL 97 | buy 10 at 99.15 | 0.9915 | |
| 16 | 95 | 97 | 94 | 96 | same | gap through the stop: sell 10 at the open, 94.85 | 0.9485 | 10 x 99.5 x 0.0001 = 0.0995 |

| # | Direction | Gross PnL | Commission | Financing | Net |
|---|---|---|---|---|---|
| 1 | long | 10 x (105.85 - 100.15) = 57.00 | 2.0600 | 0.2080 | 54.7320 |
| 2 | short | 10 x (104.85 - 108.15) = -33.00 | 2.1300 | 0 | -35.1300 |
| 3 | long | 10 x (104.00 - 100.00) = 40.00 | 2.0400 | 0.1010 | 37.8590 |
| 4 | long | 1038.50 - 530.75 - 535.75 = -28.00 | 0.53075 + 0.53575 + 1.0385 = 2.1050 | 0.1580 | -30.2630 |
| 5 | short | 10 x (103.85 - 100.15) = 37.00 | 1.0385 + 1.0015 = 2.0400 | 0 | 34.9600 |
| 6 | long | 10 x (94.85 - 99.15) = -43.00 | 1.9400 | 0.0995 | -45.0395 |
| | **Total** | **30.00** | **12.3150** | **0.5665** | **17.1185** |

Final equity 10 017.1185. Of the difference between fill prices and mid prices, spread is
120 units x 0.10 = 12.00 and slippage is 100 units x 0.05 = 5.00 (the 20 units filled by limit
orders pay no slippage).
