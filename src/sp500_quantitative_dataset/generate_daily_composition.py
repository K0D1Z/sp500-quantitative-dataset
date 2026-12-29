"""
This module generates a daily composition of the S&P 500 index over a specified date range.
It uses the current composition and historically logged changes to reverse-engineer the
index constituents day by day, mapping each ticker to its exact CIK.
"""

import os
import pandas as pd
from sp500_quantitative_dataset import config
from sp500_quantitative_dataset.retrieve_companies import (
    retrieve_companies,
)
from sp500_quantitative_dataset.map_ticker_to_cik import map_ticker_to_cik


def _revert_change_row(active_tickers: set[str], row: pd.Series) -> None:
    """
    Reverts a single historical constituent change row when walking backwards in time.
    """
    added = row.get("Added Ticker")
    removed = row.get("Removed Ticker")

    # If a company was added on this day, it was NOT in the index the day before
    if pd.notna(added):
        added_ticker = str(added).strip()
        if added_ticker:
            active_tickers.discard(added_ticker)

    # If a company was removed on this day, it WAS in the index the day before
    if pd.notna(removed):
        removed_ticker = str(removed).strip()
        if removed_ticker:
            active_tickers.add(removed_ticker)


def generate_daily_composition() -> pd.DataFrame:
    """
    Generates a DataFrame containing the daily composition of the S&P 500 index.
    The algorithm starts from today's constituents, rewinds all changes strictly
    after ``end_date`` in reverse chronological order, and then iterates backwards
    from ``end_date`` to ``start_date`` to reconstruct the index day by day.

    Returns:
        pd.DataFrame: A DataFrame with columns ['Date', 'Ticker', 'CIK'].
    """
    current_companies, historical_changes = retrieve_companies(filter_end_date=False)
    historical_changes = historical_changes.copy()
    historical_changes["Date"] = pd.to_datetime(historical_changes["Date"])

    cik_mapping_df = map_ticker_to_cik()

    # Create a fast lookup dictionary for O(1) CIK retrieval
    ticker_to_cik = dict(zip(cik_mapping_df["Ticker"], cik_mapping_df["CIK"]))

    start_date = pd.to_datetime(config["date_range"]["start_date"])
    end_date = pd.to_datetime(config["date_range"]["end_date"])

    if start_date > end_date:
        raise ValueError(
            f"start_date ({start_date.date()}) must be on or before end_date ({end_date.date()})."
        )

    # Create a descending date range for the backward iteration
    date_range = pd.date_range(start=start_date, end=end_date, freq="D")[::-1]

    # Initialize the active set of tickers with the current S&P 500 composition
    active_tickers = {
        str(t).strip()
        for t in current_companies["Ticker"].dropna().tolist()
        if str(t).strip()
    }

    # Rewind any changes strictly after end_date (newest to oldest) so active_tickers
    # accurately reflects the composition as of end_date.
    post_end_changes = historical_changes[
        historical_changes["Date"] > end_date
    ].sort_values(by="Date", ascending=False)
    for _, row in post_end_changes.iterrows():
        _revert_change_row(active_tickers, row)

    # Group changes within [start_date, end_date] by date for O(1) daily lookup
    window_changes = historical_changes[
        (historical_changes["Date"] >= start_date)
        & (historical_changes["Date"] <= end_date)
    ]
    changes_by_date = window_changes.groupby("Date")

    daily_records = []

    # Iterate backwards day by day
    for current_date in date_range:
        # 1. Snapshot the current state for this specific date
        for ticker in active_tickers:
            daily_records.append(
                {
                    "Date": current_date,
                    "Ticker": ticker,
                    "CIK": ticker_to_cik.get(ticker, None),
                }
            )

        # 2. Revert the changes that took effect on this date to prepare the set for the day BEFORE
        if current_date in changes_by_date.groups:
            day_changes = changes_by_date.get_group(current_date)

            for _, row in day_changes.iterrows():
                _revert_change_row(active_tickers, row)

    # Convert the records list into a DataFrame and sort chronologically
    daily_composition_df = pd.DataFrame(daily_records)
    daily_composition_df = daily_composition_df.sort_values(
        by=["Date", "Ticker"]
    ).reset_index(drop=True)

    # Save output to CSV
    output_path_csv = config["paths"].get(
        "daily_composition_csv", "data/s_and_p_500_daily_composition.csv"
    )
    if output_path_csv and os.path.dirname(output_path_csv):
        os.makedirs(os.path.dirname(output_path_csv), exist_ok=True)
    daily_composition_df.to_csv(output_path_csv, index=False)

    # Save output to Parquet
    output_path_parquet = config["paths"].get(
        "daily_composition_parquet", "data/s_and_p_500_daily_composition.parquet"
    )
    if output_path_parquet and os.path.dirname(output_path_parquet):
        os.makedirs(os.path.dirname(output_path_parquet), exist_ok=True)
    daily_composition_df.to_parquet(output_path_parquet, index=False)

    return daily_composition_df


if __name__ == "__main__":
    daily_composition = generate_daily_composition()

    print(daily_composition.head())
    print(f"Total rows generated: {len(daily_composition)}")
