# Test datasets

Hand-written, reproducible files. They are NOT real market data.

`es_nq_sample.csv` (12 rows), with known defects:

| Row | Defect | Expected result |
|---|---|---|
| ESZ6 seq 3 | appears twice | duplicate rejected |
| ESZ6 seq 7 | seq 4–6 missing | gap of 3 reported, event accepted |
| ESZ6 seq 8 | 6000.10 is not on the 0.25 tick grid | rejected (off_tick) |
| ESZ6 seq 10 | bid 6000.25 > ask 6000.00 | rejected (crossed_quote) |
| NQ.c.0 | continuous symbol | rejected (continuous_not_executable) |
| NQZ6 seq 4 | 22:30 UTC = 17:30 ET, maintenance halt | rejected (outside_session) |

Expected totals: 12 rows, 7 accepted (1 quote, 6 trades), 5 rejected, 1 gap (seq 4–6).
The rejected off-tick print (seq 8) was *received*, so seq 9 does not report a second gap.
Expected 1-minute bars: ESZ6 15:00 (O 6000.25 H 6000.50 L 6000.00 C 6000.00, V 7),
ESZ6 15:01 (5999.75, V 3), NQZ6 15:00 (O 21000.25 C 21001.00, V 3).
