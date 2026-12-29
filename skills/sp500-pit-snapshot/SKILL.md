---
name: sp500-pit-snapshot
description: Reconstruct survivorship-bias-free daily S&P 500 index constituents (2015-present), corporate index changes, and strict point-in-time OHLCV snapshots for any historical date window. Use when users need exact historical S&P 500 membership (including delisted/bankrupt companies such as SIVB, FRC, SBNY), backtesting universes without survivorship bias, Ticker-to-SEC CIK cross-walks, or period-bounded S&P 500 price datasets.
license: MIT
metadata:
  author: Konrad Zatorski
  repository: https://github.com/K0D1Z/sp500-quantitative-dataset
  version: "1.0.0"
---

# S&P 500 Point-in-Time Snapshot Generator

Generate exact, **survivorship-bias-free** snapshots of the S&P 500 index for any date range from 2015 onward — locally, on demand, without redistributing third-party market data.

> Full open-source ETL pipeline (Dockerized 2015-present SEC EDGAR XBRL fundamentals, TTM metrics, EDA notebooks, and Sphinx docs): https://github.com/K0D1Z/sp500-quantitative-dataset

## What This Skill Produces

1. **Daily S&P 500 Composition (`--mode composition`)**: Exact constituent list per date (`Date`, `Ticker`, `CIK`, plus `GICS Sector` / `GICS Sub-Industry` for currently active names) reconstructed by starting from current Wikipedia S&P 500 constituents and rewinding all historical changes in reverse chronological order back through the requested window.
2. **Point-in-Time OHLCV Snapshot (`--mode ohlcv`)**: Daily OHLCV + `Stock Splits` + backward `Cum Split Factor` fetched locally via `yfinance` and **strictly inner-joined** to active S&P 500 membership dates (preventing pre-inclusion and post-removal leakage), plus a `missing_tickers.json` report of delisted tickers with exact active date bounds.
3. **Corporate Events Ledger (`--mode events`)**: Categorized S&P 500 additions/removals inside the requested window (`ACQUISITION`, `MARKET_CAP`, `SPIN_OFF`, `BANKRUPTCY`, `OTHER`).

## Quick Start

Prefer `uv run` (PEP 723 inline dependencies — zero manual environment setup):

```bash
# 1. Exact S&P 500 membership during the March 2023 banking crisis (~3 seconds)
uv run scripts/snapshot.py \
  --start 2023-03-01 \
  --end 2023-03-31 \
  --mode composition \
  --output-dir ./sp500_2023_03

# 2. Point-in-time OHLCV snapshot for a custom window (e.g. Q1 2023)
uv run scripts/snapshot.py \
  --start 2023-01-01 \
  --end 2023-03-31 \
  --mode ohlcv \
  --output-dir ./sp500_q1_2023

# 3. Fast targeted OHLCV snapshot for specific tickers (verified against S&P 500 membership)
uv run scripts/snapshot.py \
  --start 2023-03-01 \
  --end 2023-03-31 \
  --mode ohlcv \
  --tickers AAPL,JPM,SIVB,SBNY,FRC \
  --output-dir ./sp500_banks_2023

# 4. Categorized index change events in a period
uv run scripts/snapshot.py \
  --start 2020-01-01 \
  --end 2023-12-31 \
  --mode events \
  --output-dir ./sp500_events_2020_2023
```

If `uv` is not installed, install dependencies once and invoke with `python`:

```bash
pip install pandas requests lxml pyarrow yfinance
python scripts/snapshot.py --start 2023-03-01 --end 2023-03-31 --mode composition
```

## CLI Options Reference

| Flag | Default | Description |
| --- | --- | --- |
| `--start` | *(required)* | Start date inclusive (`YYYY-MM-DD`, recommended `>= 2015-01-01`). |
| `--end` | *(required)* | End date inclusive (`YYYY-MM-DD`). |
| `--mode` | `composition` | `composition`, `ohlcv`, or `events`. |
| `--output-dir` | `./sp500_snapshot` | Directory for output files and `summary.json`. |
| `--format` | `both` | Output data format: `parquet`, `csv`, or `both`. |
| `--calendar-freq` | `D` | Composition frequency: `D` (calendar days) or `B` (business days). |
| `--tickers` | *(all active)* | Optional comma-separated ticker subset (e.g. `AAPL,MSFT,SIVB`). Still strictly filtered to dates when each ticker was in the S&P 500. |
| `--sector` | *(all)* | Optional case-insensitive substring filter on `GICS Sector` (note: only current constituents carry Wikipedia GICS metadata; removed historical companies lack sector tags and are excluded when `--sector` is set). |
| `--tiingo-backfill` | `false` | Optional: backfill delisted tickers missing from `yfinance` using `TIINGO_API_KEY` env var. |
| `--max-tiingo-requests` | `40` | Cap on Tiingo requests per run to avoid long interactive rate-limit waits. |
| `--user-agent` | `SP500-PIT-Snapshot/1.0` | Custom HTTP `User-Agent` (also reads `SP500_USER_AGENT` env var). |

## Workflow for Agents

Follow this sequence when a user asks for an S&P 500 historical snapshot or backtesting universe:

1. **Clarify the date window and scope**: Confirm `--start`, `--end`, and whether the user needs membership only (`composition`), prices (`ohlcv`), or change events (`events`). For quick exploration across short windows, `composition` runs in a few seconds with zero API keys.
2. **Run `scripts/snapshot.py`** and inspect `<output-dir>/summary.json` first. Highlight:
   - Total unique tickers active in the window.
   - `removed_since_end` — tickers that were genuine S&P 500 members during `[start, end]` but are no longer in today's index (proving survivorship bias has been removed).
   - `changes_in_window` — additions/removals that occurred inside `[start, end]`.
3. **Handle delisted tickers in `ohlcv` mode**: Check `<output-dir>/missing_tickers.json`.
   - `yfinance` often lacks price history for delisted, acquired, or bankrupt companies (e.g., `SIVB`, `FRC`, `SBNY`).
   - Each entry in `missing_tickers.json` includes `Ticker`, `CIK`, `First Active Date`, and `Last Active Date`.
   - **Backfill Option A (Agensi Market Data Tools):** If the user has Agensi financial tools enabled (such as Yahoo Finance, Finnhub, or Twelve Data historical OHLCV), ask the user before making paid tool calls, then fetch historical daily bars for the listed missing tickers between `First Active Date` and `Last Active Date` and append them to `sp500_ohlcv`.
   - **Backfill Option B (Tiingo API):** If the user has a free or paid `TIINGO_API_KEY`, re-run with `--tiingo-backfill`.
4. **Enforce Point-in-Time backtesting discipline**: Read `references/schema_and_pit.md` before writing downstream backtest or valuation code so you properly handle `Adj Close` vs unadjusted `Close`, `Cum Split Factor`, delisting terminal returns, and US-GAAP `NaN` values.

## Important Notes & Limitations

* **Data Licensing**: This skill ships **no** market price data — only open-source code (MIT) and public SEC CIK cross-walk metadata (`data/fallback_ciks.json`, `data/company_tickers.json`). Users fetch price data directly from upstream providers under those providers' terms.
* **Wikipedia Source Sensitivity**: Historical constituent reconstruction relies on live Wikipedia tables (`List_of_S%26P_500_companies` and `Historical_components_of_the_S%26P_500`). If Wikipedia changes table layouts, inspect the error message or open an issue on https://github.com/K0D1Z/sp500-quantitative-dataset.
* **Historical Horizon**: `data/fallback_ciks.json` is manually verified for delisted S&P 500 constituents from **2015 onward**. Earlier ranges work for composition, but some pre-2015 removed tickers may have `CIK = null`.
