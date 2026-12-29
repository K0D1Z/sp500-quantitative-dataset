# Schema & Point-in-Time (PIT) Backtesting Reference

This reference documents the files produced by `scripts/snapshot.py` and key quantitative pitfalls to avoid when analyzing or backtesting S&P 500 historical snapshots.

## 1. Output Files

Running `scripts/snapshot.py` creates `<output-dir>/`:

| File | Produced in Mode | Description |
| --- | --- | --- |
| `summary.json` | `composition`, `ohlcv`, `events` | Machine-readable run summary (counts, changes in window, tickers removed since `end`, missing CIKs/tickers). |
| `sp500_composition.{parquet,csv}` | `composition`, `ohlcv` | Daily S&P 500 constituent rows for `[start, end]`. |
| `sp500_ohlcv.{parquet,csv}` | `ohlcv` | Daily OHLCV strictly filtered to dates when each ticker was an active S&P 500 constituent. |
| `missing_tickers.json` | `ohlcv` | Tickers active during `[start, end]` that returned no OHLCV data from `yfinance` (usually delisted/bankrupt/acquired), with `CIK`, `First Active Date`, and `Last Active Date`. |
| `sp500_events.{parquet,csv}` | `events` | Categorized S&P 500 constituent removals/changes inside `[start, end]`. |

---

## 2. Column Schema

### `sp500_composition`

| Column | Type | Description |
| --- | --- | --- |
| `Date` | `datetime64` / `YYYY-MM-DD` | Snapshot date. |
| `Ticker` | `str` | Canonical S&P 500 ticker (dot format, e.g., `BRK.B`, `BF.B`). |
| `CIK` | `str` (10-digit zero-padded, nullable) | SEC Central Index Key resolved via current Wikipedia table, SEC `company_tickers.json`, and verified `fallback_ciks.json`. |
| `GICS Sector` | `str` (nullable) | GICS Sector (populated for currently listed S&P 500 constituents). |
| `GICS Sub-Industry` | `str` (nullable) | GICS Sub-Industry (populated for currently listed S&P 500 constituents). |

### `sp500_ohlcv`

| Column | Type | Description |
| --- | --- | --- |
| `Date` | `datetime64` / `YYYY-MM-DD` | Trading session date. |
| `Ticker` | `str` | Canonical equity ticker (dot format, e.g., `BRK.B`). |
| `CIK` | `str` (nullable) | 10-digit zero-padded SEC CIK. |
| `Open`, `High`, `Low`, `Close` | `float64` | Split-adjusted (ex-dividend) daily prices (USD) as returned by `yfinance` (`auto_adjust=False`). |
| `Adj Close` | `float64` | Split- and dividend-adjusted closing price (USD). |
| `Volume` | `float64` | Daily traded share volume. |
| `Stock Splits` | `float64` | Split ratio effective on `Date` (`0.0` if none; e.g., `4.0` for 4-for-1). |
| `Cum Split Factor` | `float64` | Backward cumulative product of split multipliers (`Split Shifted`), used to align historical point-in-time share counts and EPS with unadjusted prices. |
| `GICS Sector`, `GICS Sub-Industry` | `str` (nullable) | GICS metadata where available. |

### `sp500_events`

| Column | Type | Description |
| --- | --- | --- |
| `Date` | `datetime64` | Effective date of index change. |
| `Removed Ticker` | `str` | Ticker removed from S&P 500. |
| `Removed Company Name` | `str` | Company name removed. |
| `Added Ticker` | `str` (nullable) | Replacement ticker added on the same row. |
| `Change Reason` | `str` | Unstructured Wikipedia explanation. |
| `Event Type` | `str` | Standardized label: `ACQUISITION`, `MARKET_CAP`, `SPIN_OFF`, `BANKRUPTCY`, or `OTHER`. |

---

## 3. Backtesting & Point-in-Time Guardrails

1. **Never query today's S&P 500 list for historical tests**: Using current constituents introduces massive survivorship bias (excluding bankrupt/distressed removals like `SIVB`, `FRC`, `SBNY` and including future winners before they joined the index). Always filter positions by `sp500_composition` on each rebalance date `t`.
2. **Use `Adj Close` for total returns, `Close` + `Cum Split Factor` for valuation ratios**:
   - Daily returns: compute `pct_change()` on `Adj Close` per ticker.
   - Valuation ratios (Market Cap, P/E, P/B) with SEC XBRL filings: pair unadjusted `Close` with `Cum Split Factor`-adjusted historical shares/EPS, and merge fundamentals strictly on SEC `Filing Date` (`pd.merge_asof(..., direction="backward")`) — never `Period End`.
3. **Handle delisted tickers explicitly**:
   - A ticker listed in `missing_tickers.json` was genuinely in the S&P 500 during `[First Active Date, Last Active Date]`.
   - Dropping it silently reintroduces survivorship bias. Backfill it via Agensi financial data tools (Finnhub / Twelve Data / Yahoo Finance) or `--tiingo-backfill`, or document coverage gaps explicitly in your backtest report.
4. **Ticker formatting differences across providers**:
   - Canonical output uses dot notation (`BRK.B`, `BF.B`).
   - Yahoo Finance and Tiingo expect hyphen notation (`BRK-B`, `BF-B`). Convert `.` -> `-` when calling external quote tools and convert back to `.` before merging into `sp500_ohlcv`.

---

## 4. Backfilling `missing_tickers.json` with Agensi Tools

When `sp500_ohlcv` finishes with non-empty `missing_tickers.json`:

1. Read `missing_tickers.json` to inspect each missing ticker's `Ticker`, `First Active Date`, and `Last Active Date`.
2. Confirm with the user before invoking paid per-call Agensi data tools (e.g., Twelve Data, Finnhub, Yahoo Finance).
3. Fetch daily OHLCV bars for each ticker over `[First Active Date, Last Active Date]`.
4. Normalize column names to `Date, Ticker, Open, High, Low, Close, Adj Close, Volume, Stock Splits`, inner-join with `sp500_composition` on `["Date", "Ticker"]`, recompute `Cum Split Factor`, and save the merged table.
