"""
This module contains unit test for `generate_daily_composition` function in the function in the
`sp500_quantitative_dataset.generate_daily_composition` module.
"""

import pandas as pd
import pytest

from sp500_quantitative_dataset.generate_daily_composition import (
    generate_daily_composition,
)


MOCK_CONFIG = {
    "date_range": {"start_date": "2023-01-01", "end_date": "2023-01-03"},
    "paths": {
        "daily_composition_csv": "fake_composition.csv",
        "daily_composition_parquet": "fake_composition.parquet",
    },
}

MOCK_CURRENT_COMPANIES = pd.DataFrame(
    {"Ticker": ["AAPL", "TSLA"], "Company Name": ["Apple", "Tesla"]}
)

# Historical change: 2nd January TSLA replaces F
MOCK_HISTORICAL_CHANGES = pd.DataFrame(
    {
        "Date": ["2023-01-02"],
        "Added Ticker": ["TSLA"],
        "Added Company Name": ["Tesla"],
        "Removed Ticker": ["F"],
        "Removed Company Name": ["Ford"],
        "Reason": ["Market cap"],
    }
)

# CIK mapping (map_ticker_to_cik return DataFrame)
MOCK_CIK_MAPPING = pd.DataFrame(
    {
        "Ticker": ["AAPL", "TSLA", "F"],
        "CIK": ["0000320193", "0001318605", "0000037996"],
        "Company Name": ["Apple", "Tesla", "Ford"],
    }
)


def test_generate_daily_composition(mocker):
    """
    Checks whether generate_daily_composition module correctly
    rolls back index changes traversing backwards from end_date to start_date.
    """
    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.config", MOCK_CONFIG
    )

    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.retrieve_companies",
        return_value=(MOCK_CURRENT_COMPANIES, MOCK_HISTORICAL_CHANGES),
    )

    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.map_ticker_to_cik",
        return_value=MOCK_CIK_MAPPING,
    )

    mocker.patch("os.makedirs")
    mocker.patch.object(pd.DataFrame, "to_csv")
    mocker.patch.object(pd.DataFrame, "to_parquet")

    result_df = generate_daily_composition()

    assert isinstance(result_df, pd.DataFrame)

    # Expected 3 days (01.01, 02.01, 03.01) for each exactly 2 firms
    assert len(result_df) == 6

    # 3rd January (End Date) ->  AAPL & TSLA should be there
    jan_3 = result_df[result_df["Date"] == pd.to_datetime("2023-01-03")]
    tickers_jan_3 = set(jan_3["Ticker"].tolist())
    assert tickers_jan_3 == {"AAPL", "TSLA"}

    # 1st January (Start Date) -> Returning BEFORE the change. TSLA should be gone, F comes back.
    jan_1 = result_df[result_df["Date"] == pd.to_datetime("2023-01-01")]
    tickers_jan_1 = set(jan_1["Ticker"].tolist())
    assert tickers_jan_1 == {"AAPL", "F"}

    # Had CIKs been properly mapped
    f_row = jan_1[jan_1["Ticker"] == "F"].iloc[0]
    assert f_row["CIK"] == "0000037996"


def test_generate_daily_composition_rewinds_post_end_date_changes(mocker):
    """
    Ensures that when end_date is in the past, all changes occurring strictly AFTER
    end_date are rewound in reverse chronological order before emitting daily snapshots.
    Covers multi-hop churn (a ticker added after end_date and later removed) as well
    as changes occurring on end_date itself.
    """
    historical_window_config = {
        "date_range": {"start_date": "2023-01-01", "end_date": "2023-01-03"},
        "paths": {
            "daily_composition_csv": "fake_composition.csv",
            "daily_composition_parquet": "fake_composition.parquet",
        },
    }

    # Today's index (e.g. 2026) has NEW and AAPL.
    # Timeline:
    # - 2023-01-02 (in window): TSLA replaces F
    # - 2024-01-10 (post-end):  TEMP replaces TSLA
    # - 2025-06-01 (post-end):  NEW replaces TEMP
    current_companies = pd.DataFrame(
        {"Ticker": ["AAPL", "NEW"], "Company Name": ["Apple", "NewCo"]}
    )
    historical_changes = pd.DataFrame(
        {
            "Date": ["2023-01-02", "2024-01-10", "2025-06-01"],
            "Added Ticker": ["TSLA", "TEMP", "NEW"],
            "Added Company Name": ["Tesla", "TempCo", "NewCo"],
            "Removed Ticker": ["F", "TSLA", "TEMP"],
            "Removed Company Name": ["Ford", "Tesla", "TempCo"],
            "Change Reason": ["Market cap", "Market cap", "Market cap"],
        }
    )
    cik_mapping = pd.DataFrame(
        {
            "Ticker": ["AAPL", "TSLA", "F", "TEMP", "NEW"],
            "CIK": [
                "0000320193",
                "0001318605",
                "0000037996",
                "0000000001",
                "0000000002",
            ],
            "Company Name": ["Apple", "Tesla", "Ford", "TempCo", "NewCo"],
        }
    )

    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.config",
        historical_window_config,
    )
    mock_retrieve = mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.retrieve_companies",
        return_value=(current_companies, historical_changes),
    )
    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.map_ticker_to_cik",
        return_value=cik_mapping,
    )
    mocker.patch("os.makedirs")
    mocker.patch.object(pd.DataFrame, "to_csv")
    mocker.patch.object(pd.DataFrame, "to_parquet")

    result_df = generate_daily_composition()

    # Must ask retrieve_companies for post-end_date changes
    mock_retrieve.assert_called_once_with(filter_end_date=False)

    # 2023-01-03: NEW and TEMP must be rewound; TSLA must be restored
    jan_3 = set(
        result_df[result_df["Date"] == pd.to_datetime("2023-01-03")]["Ticker"].tolist()
    )
    assert jan_3 == {"AAPL", "TSLA"}

    # 2023-01-02: TSLA joined on this date
    jan_2 = set(
        result_df[result_df["Date"] == pd.to_datetime("2023-01-02")]["Ticker"].tolist()
    )
    assert jan_2 == {"AAPL", "TSLA"}

    # 2023-01-01: before TSLA replaced F
    jan_1 = set(
        result_df[result_df["Date"] == pd.to_datetime("2023-01-01")]["Ticker"].tolist()
    )
    assert jan_1 == {"AAPL", "F"}


def test_generate_daily_composition_invalid_date_range(mocker):
    """
    Raises ValueError if start_date > end_date.
    """
    invalid_config = {
        "date_range": {"start_date": "2023-05-01", "end_date": "2023-01-01"},
        "paths": {
            "daily_composition_csv": "fake_composition.csv",
            "daily_composition_parquet": "fake_composition.parquet",
        },
    }
    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.config", invalid_config
    )
    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.retrieve_companies",
        return_value=(MOCK_CURRENT_COMPANIES, MOCK_HISTORICAL_CHANGES),
    )
    mocker.patch(
        "sp500_quantitative_dataset.generate_daily_composition.map_ticker_to_cik",
        return_value=MOCK_CIK_MAPPING,
    )

    with pytest.raises(ValueError, match="start_date"):
        generate_daily_composition()
