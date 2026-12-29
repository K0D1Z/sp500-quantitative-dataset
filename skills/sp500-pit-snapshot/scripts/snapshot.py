# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pandas>=2.2.0",
#   "requests>=2.31.0",
#   "lxml>=5.0.0",
#   "pyarrow>=15.0.0",
#   "yfinance>=0.2.50",
# ]
# ///
"""
S&P 500 Point-in-Time Snapshot Generator (Agensi Skill CLI).

Reconstructs exact survivorship-bias-free daily S&P 500 index constituents,
corporate index events, and strict point-in-time OHLCV snapshots for any
historical date window (2015-present).

Repository: https://github.com/K0D1Z/sp500-quantitative-dataset
License: MIT
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from io import StringIO
from pathlib import Path

import pandas as pd
import requests

SKILL_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = SKILL_ROOT / "data"
DEFAULT_COMPANY_TICKERS_PATH = DATA_DIR / "company_tickers.json"
DEFAULT_FALLBACK_CIKS_PATH = DATA_DIR / "fallback_ciks.json"

WIKI_CONSTITUENTS_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
WIKI_CHANGES_URL = (
    "https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500"
)
DEFAULT_USER_AGENT = (
    "SP500-PIT-Snapshot/1.0 (https://github.com/K0D1Z/sp500-quantitative-dataset)"
)


def get_user_agent(explicit: str | None = None) -> str:
    """Resolve HTTP User-Agent from CLI flag, environment, or clean default."""
    if explicit and explicit.strip():
        return explicit.strip()
    env_ua = os.environ.get("SP500_USER_AGENT", "").strip()
    return env_ua or DEFAULT_USER_AGENT


def format_ticker_for_yahoo(ticker: str) -> str:
    """Convert canonical dot tickers (e.g. BRK.B) to Yahoo/Tiingo hyphen format."""
    if pd.isna(ticker):
        return ""
    return str(ticker).strip().replace(".", "-")


def format_ticker_canonical(ticker: str) -> str:
    """Convert Yahoo/Tiingo hyphen tickers back to canonical dot format."""
    if pd.isna(ticker):
        return ""
    return str(ticker).strip().replace("-", ".")


def _flatten_columns(df: pd.DataFrame) -> list[str]:
    if isinstance(df.columns, pd.MultiIndex):
        return [
            " ".join(str(c) for c in col if str(c) != "nan").strip().lower()
            for col in df.columns.values
        ]
    return [str(c).strip().lower() for c in df.columns]


def _find_table(
    tables: list[pd.DataFrame], required_keyword_groups: list[list[str]]
) -> pd.DataFrame:
    for df in tables:
        flat_cols = _flatten_columns(df)
        if all(
            any(keyword in col for col in flat_cols for keyword in group)
            for group in required_keyword_groups
        ):
            return df
    raise ValueError(
        "Could not locate expected S&P 500 table on Wikipedia. "
        "The Wikipedia page layout may have changed."
    )


def fetch_wikipedia_tables(
    user_agent: str | None = None, timeout: int = 30
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fetch current S&P 500 constituents and full historical changes from Wikipedia."""
    headers = {"User-Agent": get_user_agent(user_agent)}

    resp_constituents = requests.get(
        WIKI_CONSTITUENTS_URL, headers=headers, timeout=timeout
    )
    resp_constituents.raise_for_status()
    tables_constituents = pd.read_html(StringIO(resp_constituents.text))

    companies_raw = _find_table(
        tables_constituents,
        required_keyword_groups=[
            ["symbol", "ticker"],
            ["security", "company"],
            ["cik"],
            ["date added", "date"],
        ],
    )

    companies_col_mapping: dict[object, str] = {}
    for col in companies_raw.columns:
        col_str = str(col).strip().lower()
        if col_str == "cik":
            companies_col_mapping[col] = "CIK"
        elif col_str in ("symbol", "ticker"):
            companies_col_mapping[col] = "Ticker"
        elif col_str in ("security", "company"):
            companies_col_mapping[col] = "Company Name"
        elif "gics sector" in col_str and "sub" not in col_str:
            companies_col_mapping[col] = "GICS Sector"
        elif "gics sub" in col_str:
            companies_col_mapping[col] = "GICS Sub-Industry"
        elif "date added" in col_str or col_str == "date":
            companies_col_mapping[col] = "Date Added"

    companies = companies_raw.rename(columns=companies_col_mapping)
    required_company_cols = [
        "CIK",
        "Ticker",
        "GICS Sector",
        "GICS Sub-Industry",
        "Company Name",
        "Date Added",
    ]
    for rc in required_company_cols:
        if rc not in companies.columns:
            companies[rc] = None
    companies = companies[required_company_cols].copy()
    companies["Ticker"] = companies["Ticker"].astype(str).str.strip()
    companies["CIK"] = (
        companies["CIK"]
        .dropna()
        .astype(str)
        .str.replace(r"\.0$", "", regex=True)
        .str.strip()
        .str.zfill(10)
    )
    companies["Date Added"] = pd.to_datetime(companies["Date Added"], errors="coerce")

    resp_changes = requests.get(WIKI_CHANGES_URL, headers=headers, timeout=timeout)
    resp_changes.raise_for_status()
    tables_changes = pd.read_html(StringIO(resp_changes.text))

    changes_raw = _find_table(
        tables_changes,
        required_keyword_groups=[["date"], ["ticker", "symbol"], ["removed"]],
    ).copy()

    if isinstance(changes_raw.columns, pd.MultiIndex):
        changes_raw.columns = [
            "_".join(str(c) for c in col if str(c) != "nan").strip()
            for col in changes_raw.columns.values
        ]
    else:
        changes_raw.columns = [str(c).strip() for c in changes_raw.columns]

    col_mapping: dict[str, str] = {}
    for col in changes_raw.columns:
        col_str = str(col).lower()
        if "date" in col_str:
            col_mapping[col] = "Date"
        elif ("add" in col_str) and ("ticker" in col_str or "symbol" in col_str):
            col_mapping[col] = "Added Ticker"
        elif ("add" in col_str) and (
            "compan" in col_str or "name" in col_str or "security" in col_str
        ):
            col_mapping[col] = "Added Company Name"
        elif ("rem" in col_str) and ("ticker" in col_str or "symbol" in col_str):
            col_mapping[col] = "Removed Ticker"
        elif ("rem" in col_str) and (
            "compan" in col_str or "name" in col_str or "security" in col_str
        ):
            col_mapping[col] = "Removed Company Name"
        elif "reas" in col_str or "note" in col_str or "cause" in col_str:
            col_mapping[col] = "Change Reason"

    historical_changes = changes_raw.rename(columns=col_mapping)
    required_change_cols = [
        "Date",
        "Added Ticker",
        "Added Company Name",
        "Removed Ticker",
        "Removed Company Name",
        "Change Reason",
    ]
    for rc in required_change_cols:
        if rc not in historical_changes.columns:
            historical_changes[rc] = None
    historical_changes = historical_changes[required_change_cols].copy()
    historical_changes["Date"] = pd.to_datetime(
        historical_changes["Date"], errors="coerce"
    )
    historical_changes = (
        historical_changes.dropna(subset=["Date"])
        .sort_values(by="Date", ascending=True)
        .reset_index(drop=True)
    )

    return companies, historical_changes


def build_cik_lookup(
    current_companies: pd.DataFrame,
    company_tickers_path: Path = DEFAULT_COMPANY_TICKERS_PATH,
    fallback_ciks_path: Path = DEFAULT_FALLBACK_CIKS_PATH,
) -> dict[str, str]:
    """Build canonical Ticker -> 10-digit zero-padded CIK dictionary."""
    lookup: dict[str, str] = {}

    # 1. Lowest priority: bundled fallback_ciks.json (verified historical/delisted)
    if fallback_ciks_path.exists():
        with open(fallback_ciks_path, "r", encoding="utf-8") as f:
            fallback_raw = json.load(f)
        for ticker, payload in fallback_raw.items():
            cik_val = payload.get("CIK") if isinstance(payload, dict) else payload
            if cik_val is not None and str(cik_val).strip():
                lookup[str(ticker).strip()] = str(cik_val).strip().zfill(10)

    # 2. Middle priority: SEC company_tickers.json
    if company_tickers_path.exists():
        with open(company_tickers_path, "r", encoding="utf-8") as f:
            sec_raw = json.load(f)
        for entry in sec_raw.values():
            ticker = str(entry.get("ticker", "")).strip()
            cik_str = entry.get("cik_str")
            if ticker and cik_str is not None:
                # Normalize SEC hyphen tickers too (e.g. BRK-B -> BRK.B)
                canonical = format_ticker_canonical(ticker)
                padded = str(cik_str).strip().zfill(10)
                lookup[ticker] = padded
                lookup[canonical] = padded

    # 3. Highest priority: current S&P 500 table from Wikipedia
    if current_companies is not None and not current_companies.empty:
        for _, row in current_companies.iterrows():
            ticker = row.get("Ticker")
            cik = row.get("CIK")
            if pd.notna(ticker) and pd.notna(cik):
                t_clean = str(ticker).strip()
                c_clean = str(cik).replace(".0", "").strip()
                if t_clean and c_clean:
                    lookup[t_clean] = c_clean.zfill(10)

    return lookup


def _revert_change_row(active_tickers: set[str], row: pd.Series) -> None:
    """Revert a single index change row when walking backwards in time."""
    added = row.get("Added Ticker")
    removed = row.get("Removed Ticker")

    if pd.notna(added):
        added_ticker = str(added).strip()
        if added_ticker:
            active_tickers.discard(added_ticker)

    if pd.notna(removed):
        removed_ticker = str(removed).strip()
        if removed_ticker:
            active_tickers.add(removed_ticker)


def reconstruct_daily_composition(
    current_companies: pd.DataFrame,
    historical_changes: pd.DataFrame,
    start_date: str | pd.Timestamp,
    end_date: str | pd.Timestamp,
    cik_lookup: dict[str, str] | None = None,
    calendar_freq: str = "D",
    tickers_filter: list[str] | None = None,
    sector_filter: str | None = None,
) -> tuple[pd.DataFrame, dict]:
    """
    Reconstruct exact point-in-time S&P 500 daily composition for [start_date, end_date].

    Starts from current_companies, rewinds every change strictly AFTER end_date
    in descending chronological order, and then walks backwards day-by-day through
    [start_date, end_date].
    """
    start_ts = pd.to_datetime(start_date)
    end_ts = pd.to_datetime(end_date)
    if start_ts > end_ts:
        raise ValueError(
            f"start_date ({start_ts.date()}) must be on or before end_date ({end_ts.date()})."
        )
    if calendar_freq not in ("D", "B"):
        raise ValueError(f"calendar_freq must be 'D' or 'B', got {calendar_freq!r}.")

    cik_lookup = cik_lookup or {}

    changes = historical_changes.copy()
    if not changes.empty:
        changes["Date"] = pd.to_datetime(changes["Date"], errors="coerce")
        changes = changes.dropna(subset=["Date"])

    current_tickers = {
        str(t).strip()
        for t in current_companies["Ticker"].dropna().tolist()
        if str(t).strip()
    }
    active_tickers = set(current_tickers)

    # 1. Rewind all changes strictly after end_date (newest -> oldest)
    if not changes.empty:
        post_end_changes = changes[changes["Date"] > end_ts].sort_values(
            by="Date", ascending=False
        )
        for _, row in post_end_changes.iterrows():
            _revert_change_row(active_tickers, row)

    # 2. Walk backwards day-by-day across [start_ts, end_ts]
    window_changes = (
        changes[(changes["Date"] >= start_ts) & (changes["Date"] <= end_ts)]
        if not changes.empty
        else pd.DataFrame(columns=["Date", "Added Ticker", "Removed Ticker"])
    )
    changes_by_date = (
        window_changes.groupby("Date") if not window_changes.empty else None
    )

    # Always step daily internally so weekend/holiday effective dates are reverted cleanly
    full_days_desc = pd.date_range(start=start_ts, end=end_ts, freq="D")[::-1]
    emit_dates = set(pd.date_range(start=start_ts, end=end_ts, freq=calendar_freq))

    sector_map: dict[str, str | None] = {}
    sub_industry_map: dict[str, str | None] = {}
    if not current_companies.empty:
        for _, row in current_companies.iterrows():
            t = str(row.get("Ticker", "")).strip()
            if t:
                sector_map[t] = (
                    row.get("GICS Sector") if pd.notna(row.get("GICS Sector")) else None
                )
                sub_industry_map[t] = (
                    row.get("GICS Sub-Industry")
                    if pd.notna(row.get("GICS Sub-Industry"))
                    else None
                )

    requested_tickers = (
        {format_ticker_canonical(t.upper()) for t in tickers_filter if t.strip()}
        if tickers_filter
        else None
    )

    records: list[dict] = []
    all_window_tickers: set[str] = set()

    for current_date in full_days_desc:
        if current_date in emit_dates:
            for ticker in active_tickers:
                all_window_tickers.add(ticker)
                if requested_tickers is not None and ticker not in requested_tickers:
                    continue
                sec = sector_map.get(ticker)
                if sector_filter and (
                    not sec or sector_filter.lower() not in str(sec).lower()
                ):
                    continue
                records.append(
                    {
                        "Date": current_date,
                        "Ticker": ticker,
                        "CIK": cik_lookup.get(ticker),
                        "GICS Sector": sec,
                        "GICS Sub-Industry": sub_industry_map.get(ticker),
                    }
                )

        if changes_by_date is not None and current_date in changes_by_date.groups:
            for _, row in changes_by_date.get_group(current_date).iterrows():
                _revert_change_row(active_tickers, row)

    composition_df = pd.DataFrame(
        records,
        columns=["Date", "Ticker", "CIK", "GICS Sector", "GICS Sub-Industry"],
    )
    if not composition_df.empty:
        composition_df = composition_df.sort_values(by=["Date", "Ticker"]).reset_index(
            drop=True
        )

    emitted_tickers = (
        set(composition_df["Ticker"].unique()) if not composition_df.empty else set()
    )
    removed_since_end = sorted(emitted_tickers - current_tickers)
    missing_ciks = (
        sorted(
            composition_df.loc[composition_df["CIK"].isna(), "Ticker"].unique().tolist()
        )
        if not composition_df.empty
        else []
    )

    changes_in_window_summary = []
    if not window_changes.empty:
        for _, row in window_changes.sort_values("Date").iterrows():
            changes_in_window_summary.append(
                {
                    "Date": row["Date"].strftime("%Y-%m-%d"),
                    "Added Ticker": (
                        str(row["Added Ticker"]).strip()
                        if pd.notna(row.get("Added Ticker"))
                        else None
                    ),
                    "Removed Ticker": (
                        str(row["Removed Ticker"]).strip()
                        if pd.notna(row.get("Removed Ticker"))
                        else None
                    ),
                    "Change Reason": (
                        str(row["Change Reason"]).strip()
                        if pd.notna(row.get("Change Reason"))
                        else None
                    ),
                }
            )

    summary = {
        "start_date": start_ts.strftime("%Y-%m-%d"),
        "end_date": end_ts.strftime("%Y-%m-%d"),
        "calendar_freq": calendar_freq,
        "rows": len(composition_df),
        "unique_tickers": len(emitted_tickers),
        "total_sp500_tickers_in_window": len(all_window_tickers),
        "removed_since_end_count": len(removed_since_end),
        "removed_since_end": removed_since_end,
        "changes_in_window_count": len(changes_in_window_summary),
        "changes_in_window": changes_in_window_summary,
        "missing_ciks": missing_ciks,
    }

    return composition_df, summary


def categorize_reason(reason_text: object) -> str:
    """Map unstructured Wikipedia removal reasons to standardized corporate event tags."""
    if not isinstance(reason_text, str):
        return "OTHER"
    reason_lower = reason_text.lower()
    if any(
        word in reason_lower
        for word in [
            "acquir",
            "acquisit",
            "merg",
            "bought",
            "takeover",
            "taken over",
            "purchased",
        ]
    ):
        return "ACQUISITION"
    if any(
        word in reason_lower
        for word in ["market cap", "capitalization", "size", "valuation"]
    ):
        return "MARKET_CAP"
    if any(word in reason_lower for word in ["spin", "split", "separat", "spun"]):
        return "SPIN_OFF"
    if any(
        word in reason_lower
        for word in ["bankruptcy", "chapter 11", "liquidat", "insolven", "receivership"]
    ):
        return "BANKRUPTCY"
    return "OTHER"


def extract_corporate_events(
    historical_changes: pd.DataFrame,
    start_date: str | pd.Timestamp,
    end_date: str | pd.Timestamp,
) -> pd.DataFrame:
    """Extract and categorize S&P 500 corporate removal events within [start_date, end_date]."""
    start_ts = pd.to_datetime(start_date)
    end_ts = pd.to_datetime(end_date)
    if start_ts > end_ts:
        raise ValueError(
            f"start_date ({start_ts.date()}) must be on or before end_date ({end_ts.date()})."
        )

    columns = [
        "Date",
        "Removed Ticker",
        "Removed Company Name",
        "Added Ticker",
        "Change Reason",
        "Event Type",
    ]
    if historical_changes is None or historical_changes.empty:
        return pd.DataFrame(columns=columns)

    df = historical_changes.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df[(df["Date"] >= start_ts) & (df["Date"] <= end_ts)]
    df = df.dropna(subset=["Removed Ticker", "Change Reason"])
    if df.empty:
        return pd.DataFrame(columns=columns)

    df["Event Type"] = df["Change Reason"].apply(categorize_reason)
    out = df[
        [
            "Date",
            "Removed Ticker",
            "Removed Company Name",
            "Added Ticker",
            "Change Reason",
            "Event Type",
        ]
    ].sort_values(by="Date", ascending=True)
    return out.reset_index(drop=True)


def add_cum_split_factor(prices_df: pd.DataFrame) -> pd.DataFrame:
    """Calculate backward cumulative split factor per ticker."""
    if prices_df.empty:
        out = prices_df.copy()
        out["Cum Split Factor"] = pd.Series(dtype="float64")
        return out

    df = prices_df.copy()
    df["Date"] = pd.to_datetime(df["Date"])
    if "Stock Splits" not in df.columns:
        df["Stock Splits"] = 0.0
    df["Stock Splits"] = df["Stock Splits"].fillna(0.0)
    split_mult = df["Stock Splits"].replace(0.0, 1.0)

    df = df.assign(_split_mult=split_mult).sort_values(
        by=["Ticker", "Date"], ascending=[True, False]
    )
    split_shifted = df.groupby("Ticker")["_split_mult"].shift(1).fillna(1.0)
    df["Cum Split Factor"] = (
        df.assign(_split_shifted=split_shifted)
        .groupby("Ticker")["_split_shifted"]
        .cumprod()
    )
    df = df.drop(columns=["_split_mult"])
    return df.sort_values(by=["Date", "Ticker"]).reset_index(drop=True)


def _normalize_yfinance_frame(
    raw: pd.DataFrame, yahoo_tickers: list[str]
) -> pd.DataFrame:
    """Normalize yfinance output (single-ticker or multi-ticker) to flat DataFrame."""
    if raw is None or raw.empty:
        return pd.DataFrame()

    if isinstance(raw.columns, pd.MultiIndex):
        level_names = list(raw.columns.names)
        if "Ticker" in level_names:
            ticker_level = level_names.index("Ticker")
        else:
            # Default yfinance group_by='column' puts Ticker at level 1
            ticker_level = 1
        flat = (
            raw.stack(level=ticker_level, future_stack=True)
            .rename_axis(["Date", "Ticker"])
            .reset_index()
        )
    else:
        flat = raw.reset_index()
        if "Date" not in flat.columns and "index" in flat.columns:
            flat = flat.rename(columns={"index": "Date"})
        ticker_label = yahoo_tickers[0] if len(yahoo_tickers) == 1 else ""
        flat["Ticker"] = ticker_label

    if "Close" in flat.columns:
        flat = flat.dropna(subset=["Close"])
    if flat.empty:
        return pd.DataFrame()

    flat["Date"] = (
        pd.to_datetime(flat["Date"])
        .dt.tz_localize(None)
        .dt.normalize()
        .astype("datetime64[ns]")
    )
    flat["Ticker"] = flat["Ticker"].astype(str).map(format_ticker_canonical)

    expected_cols = [
        "Date",
        "Ticker",
        "Open",
        "High",
        "Low",
        "Close",
        "Adj Close",
        "Volume",
        "Stock Splits",
    ]
    for col in expected_cols:
        if col not in flat.columns:
            flat[col] = 0.0 if col == "Stock Splits" else pd.NA

    return flat[expected_cols].sort_values(by=["Date", "Ticker"]).reset_index(drop=True)


class TiingoBackfillAbortError(RuntimeError):
    """Raised when Tiingo returns auth failure (401/403) or rate limit (429)."""


def fetch_tiingo_prices(
    ticker: str, start_date: str, end_date: str, api_key: str, timeout: int = 30
) -> pd.DataFrame:
    """Fetch historical daily OHLCV for one ticker from Tiingo API."""
    headers = {"Content-Type": "application/json", "Authorization": f"Token {api_key}"}
    url = (
        f"https://api.tiingo.com/tiingo/daily/{format_ticker_for_yahoo(ticker)}/prices"
        f"?startDate={start_date}&endDate={end_date}"
    )
    try:
        response = requests.get(url, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        print(
            f"Warning: Tiingo network error for {ticker}: {exc}",
            file=sys.stderr,
        )
        return pd.DataFrame()

    if response.status_code in (401, 403):
        raise TiingoBackfillAbortError(
            f"Tiingo authentication failed (HTTP {response.status_code}); stopping backfill."
        )
    if response.status_code == 429:
        raise TiingoBackfillAbortError(
            "Tiingo hourly rate limit hit (HTTP 429); stopping backfill."
        )
    if response.status_code != 200:
        return pd.DataFrame()

    payload = response.json()
    if not payload:
        return pd.DataFrame()

    df = pd.DataFrame(payload).rename(
        columns={
            "date": "Date",
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "adjClose": "Adj Close",
            "volume": "Volume",
            "splitFactor": "Stock Splits",
        }
    )
    if "Stock Splits" not in df.columns:
        df["Stock Splits"] = 0.0
    else:
        # Tiingo reports splitFactor=1.0 on non-split days; normalize to yfinance convention (0.0)
        df["Stock Splits"] = df["Stock Splits"].where(df["Stock Splits"] != 1.0, 0.0)

    df["Ticker"] = format_ticker_canonical(ticker)
    df["Date"] = (
        pd.to_datetime(df["Date"])
        .dt.tz_localize(None)
        .dt.normalize()
        .astype("datetime64[ns]")
    )
    return df[
        [
            "Date",
            "Ticker",
            "Open",
            "High",
            "Low",
            "Close",
            "Adj Close",
            "Volume",
            "Stock Splits",
        ]
    ]


def build_ohlcv_snapshot(
    composition_df: pd.DataFrame,
    start_date: str | pd.Timestamp,
    end_date: str | pd.Timestamp,
    tiingo_backfill: bool = False,
    max_tiingo_requests: int = 40,
    yf_download_fn=None,
) -> tuple[pd.DataFrame, list[dict]]:
    """
    Download daily OHLCV for all tickers in composition_df and inner-join strictly
    on active S&P 500 membership dates.
    """
    output_cols = [
        "Date",
        "Ticker",
        "CIK",
        "Open",
        "High",
        "Low",
        "Close",
        "Adj Close",
        "Volume",
        "Stock Splits",
        "Cum Split Factor",
        "GICS Sector",
        "GICS Sub-Industry",
    ]
    if composition_df.empty:
        return pd.DataFrame(columns=output_cols), []

    if yf_download_fn is None:
        import yfinance as yf

        yf_download_fn = yf.download

    comp = composition_df.copy()
    comp["Date"] = pd.to_datetime(comp["Date"]).dt.normalize().astype("datetime64[ns]")

    unique_tickers = sorted(comp["Ticker"].dropna().unique().tolist())
    yahoo_tickers = [format_ticker_for_yahoo(t) for t in unique_tickers]

    start_str = pd.to_datetime(start_date).strftime("%Y-%m-%d")
    # yfinance end date is exclusive
    end_exclusive_str = (pd.to_datetime(end_date) + pd.Timedelta(days=1)).strftime(
        "%Y-%m-%d"
    )
    end_inclusive_str = pd.to_datetime(end_date).strftime("%Y-%m-%d")

    raw_prices = yf_download_fn(
        yahoo_tickers,
        start=start_str,
        end=end_exclusive_str,
        auto_adjust=False,
        actions=True,
        progress=False,
    )
    flat_prices = _normalize_yfinance_frame(raw_prices, yahoo_tickers)

    downloaded_tickers = (
        set(flat_prices["Ticker"].unique()) if not flat_prices.empty else set()
    )
    missing_tickers = [t for t in unique_tickers if t not in downloaded_tickers]

    # Optional bounded Tiingo backfill for delisted tickers
    tiingo_api_key = os.environ.get("TIINGO_API_KEY", "").strip()
    if tiingo_backfill and tiingo_api_key and missing_tickers:
        tiingo_frames: list[pd.DataFrame] = []
        still_missing: list[str] = []
        for idx, ticker in enumerate(missing_tickers):
            if idx >= max_tiingo_requests:
                still_missing.extend(missing_tickers[idx:])
                break
            try:
                t_df = fetch_tiingo_prices(
                    ticker, start_str, end_inclusive_str, tiingo_api_key
                )
            except TiingoBackfillAbortError as exc:
                print(f"Warning: {exc}", file=sys.stderr)
                still_missing.extend(missing_tickers[idx:])
                break
            if t_df.empty:
                still_missing.append(ticker)
            else:
                tiingo_frames.append(t_df)
            time.sleep(0.1)
        if tiingo_frames:
            backfilled = pd.concat(tiingo_frames, ignore_index=True)
            flat_prices = (
                pd.concat([flat_prices, backfilled], ignore_index=True)
                .drop_duplicates(subset=["Date", "Ticker"])
                .sort_values(by=["Date", "Ticker"])
                .reset_index(drop=True)
            )
        missing_tickers = still_missing

    # Build rich missing_tickers report (ideal for Agensi tool backfill handoff)
    ticker_bounds = (
        comp.groupby("Ticker")
        .agg(
            first_date=("Date", "min"),
            last_date=("Date", "max"),
            cik=("CIK", "first"),
        )
        .to_dict(orient="index")
    )
    missing_report: list[dict] = []
    for ticker in missing_tickers:
        meta = ticker_bounds.get(ticker, {})
        missing_report.append(
            {
                "Ticker": ticker,
                "CIK": meta.get("cik") if pd.notna(meta.get("cik")) else None,
                "First Active Date": (
                    meta["first_date"].strftime("%Y-%m-%d")
                    if "first_date" in meta
                    else start_str
                ),
                "Last Active Date": (
                    meta["last_date"].strftime("%Y-%m-%d")
                    if "last_date" in meta
                    else end_inclusive_str
                ),
                "Reason": "No OHLCV returned by yfinance (likely delisted/acquired/bankrupt)",
            }
        )

    if flat_prices.empty:
        return pd.DataFrame(columns=output_cols), missing_report

    # Compute backward cumulative split factor on full fetched price history first
    flat_prices["Date"] = (
        pd.to_datetime(flat_prices["Date"]).dt.normalize().astype("datetime64[ns]")
    )
    flat_prices = add_cum_split_factor(flat_prices)

    # Strict Point-in-Time inner join: keep ONLY dates when ticker was in S&P 500
    pit_ohlcv = pd.merge(
        comp[["Date", "Ticker", "CIK", "GICS Sector", "GICS Sub-Industry"]],
        flat_prices,
        on=["Date", "Ticker"],
        how="inner",
    )
    pit_ohlcv = (
        pit_ohlcv[output_cols].sort_values(by=["Date", "Ticker"]).reset_index(drop=True)
    )
    return pit_ohlcv, missing_report


def save_dataframe(
    df: pd.DataFrame, output_dir: Path, stem: str, fmt: str
) -> list[str]:
    """Save DataFrame to parquet, csv, or both and return written paths."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    if fmt in ("csv", "both"):
        csv_path = output_dir / f"{stem}.csv"
        df.to_csv(csv_path, index=False)
        written.append(str(csv_path))
    if fmt in ("parquet", "both"):
        pq_path = output_dir / f"{stem}.parquet"
        df.to_parquet(pq_path, index=False)
        written.append(str(pq_path))
    return written


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate survivorship-bias-free S&P 500 point-in-time snapshots."
    )
    parser.add_argument(
        "--start", required=True, help="Start date inclusive (YYYY-MM-DD)."
    )
    parser.add_argument("--end", required=True, help="End date inclusive (YYYY-MM-DD).")
    parser.add_argument(
        "--mode",
        choices=["composition", "ohlcv", "events"],
        default="composition",
        help="Snapshot mode (default: composition).",
    )
    parser.add_argument(
        "--output-dir",
        default="./sp500_snapshot",
        help="Directory to write output datasets and summary.json.",
    )
    parser.add_argument(
        "--format",
        choices=["parquet", "csv", "both"],
        default="both",
        help="Output file format (default: both).",
    )
    parser.add_argument(
        "--calendar-freq",
        choices=["D", "B"],
        default="D",
        help="Daily composition frequency: D (calendar days) or B (business days).",
    )
    parser.add_argument(
        "--tickers",
        default=None,
        help="Optional comma-separated ticker subset (e.g. AAPL,JPM,SIVB).",
    )
    parser.add_argument(
        "--sector",
        default=None,
        help="Optional case-insensitive GICS Sector filter (current constituents only).",
    )
    parser.add_argument(
        "--tiingo-backfill",
        action="store_true",
        help="Backfill delisted tickers missing from yfinance via TIINGO_API_KEY.",
    )
    parser.add_argument(
        "--max-tiingo-requests",
        type=int,
        default=40,
        help="Max Tiingo API requests per run (default: 40).",
    )
    parser.add_argument(
        "--user-agent",
        default=None,
        help="Custom HTTP User-Agent (overrides SP500_USER_AGENT env var).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    current_companies, historical_changes = fetch_wikipedia_tables(
        user_agent=args.user_agent
    )

    tickers_filter = (
        [t.strip() for t in args.tickers.split(",") if t.strip()]
        if args.tickers
        else None
    )

    if args.mode == "events":
        events_df = extract_corporate_events(historical_changes, args.start, args.end)
        written = save_dataframe(events_df, output_dir, "sp500_events", args.format)
        summary = {
            "mode": "events",
            "start_date": args.start,
            "end_date": args.end,
            "events_count": len(events_df),
            "event_type_counts": (
                events_df["Event Type"].value_counts().to_dict()
                if not events_df.empty
                else {}
            ),
            "files": written,
        }
        summary_path = output_dir / "summary.json"
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))
        return 0

    cik_lookup = build_cik_lookup(current_companies)
    composition_df, summary = reconstruct_daily_composition(
        current_companies=current_companies,
        historical_changes=historical_changes,
        start_date=args.start,
        end_date=args.end,
        cik_lookup=cik_lookup,
        calendar_freq=args.calendar_freq,
        tickers_filter=tickers_filter,
        sector_filter=args.sector,
    )
    summary["mode"] = args.mode
    written_files = save_dataframe(
        composition_df, output_dir, "sp500_composition", args.format
    )

    if args.mode == "ohlcv":
        ohlcv_df, missing_report = build_ohlcv_snapshot(
            composition_df=composition_df,
            start_date=args.start,
            end_date=args.end,
            tiingo_backfill=args.tiingo_backfill,
            max_tiingo_requests=args.max_tiingo_requests,
        )
        written_files.extend(
            save_dataframe(ohlcv_df, output_dir, "sp500_ohlcv", args.format)
        )
        missing_path = output_dir / "missing_tickers.json"
        missing_path.write_text(json.dumps(missing_report, indent=2), encoding="utf-8")
        written_files.append(str(missing_path))
        summary["ohlcv_rows"] = len(ohlcv_df)
        summary["ohlcv_tickers_covered"] = (
            int(ohlcv_df["Ticker"].nunique()) if not ohlcv_df.empty else 0
        )
        summary["missing_tickers_count"] = len(missing_report)
        summary["missing_tickers_sample"] = [m["Ticker"] for m in missing_report[:15]]

    summary["files"] = written_files
    summary_path = output_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
