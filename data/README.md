# Data

Raw price data is not included in this repository: it comes from the data vendors' terms, not mine to redistribute.
The scripts work with either source below.

## Option A: MetaTrader 5 (what the published results use)
1. In MT5, connect to any demo server (the results used MetaQuotes-Demo).
2. Open a chart of the market, switch to H1 and scroll back (Home key) so the history downloads.
3. View → Symbols → **Bars** tab → choose the market, timeframe **H1**, dates 2015.01.01 to today → **Request** → **Export Bars**.
4. Save the files into `data/raw/` (default names such as `EURUSD_H1_201501020900_202611272300.csv` are fine).
5. `python3 src/convert_mt5.py data/raw/*.csv --out data/clean`

MT5 timestamps are in the broker's server time. The converter assumes the common "New York close" convention and can
verify it against a UTC reference file with `--reference`.
MT5's `<SPREAD>` column is the *minimum* spread in each bar, so the research uses typical spreads instead.

## Option B: Dukascopy
Hourly candles are published as monthly LZMA files at
`https://datafeed.dukascopy.com/datafeed/<SYMBOL>/<YEAR>/<MONTH-1>/BID_candles_hour_1.bi5`.
Bundle them as `{"EURUSD|BID|2015|0": "<base64>", ...}` and run
`python3 src/decode_dukascopy.py bundle.json --out data/clean`.
The server rate-limits heavily, so fetch slowly.
