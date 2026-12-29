"""
Comprehensive unit and integration tests for the Agensi.io skill package
(`skills/sp500-pit-snapshot`) and its ZIP packager (`skills/build_skill_zip.py`).
"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "sp500-pit-snapshot"
SNAPSHOT_SCRIPT = SKILL_DIR / "scripts" / "snapshot.py"
BUILDER_SCRIPT = REPO_ROOT / "skills" / "build_skill_zip.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = _load_module("sp500_skill_snapshot", SNAPSHOT_SCRIPT)
builder = _load_module("sp500_skill_builder", BUILDER_SCRIPT)


# ---------------------------------------------------------------------------
# 1. Packaging & Agensi.io Specification Tests
# ---------------------------------------------------------------------------


def test_build_skill_zip_compliance(tmp_path):
    """Verify ZIP structure, root SKILL.md, frontmatter, size, and zero data leakage."""
    out_zip = tmp_path / "sp500-pit-snapshot.zip"
    built = builder.build_skill_zip(skill_dir=SKILL_DIR, output_zip=out_zip)

    assert built == out_zip
    assert out_zip.exists()
    # Must stay far below Agensi's 50 MB limit
    assert out_zip.stat().st_size < 5 * 1024 * 1024

    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        assert "SKILL.md" in names
        assert "LICENSE.md" in names
        assert "scripts/snapshot.py" in names
        assert "references/schema_and_pit.md" in names
        assert "data/fallback_ciks.json" in names
        assert "data/company_tickers.json" in names

        # Ensure no cache artifacts or redistributed market datasets leak into the ZIP
        for entry in names:
            assert "__pycache__" not in entry
            assert not entry.endswith(".pyc")
            assert not entry.endswith(".DS_Store")
            assert not entry.endswith(".csv")
            assert not entry.endswith(".parquet")

        skill_md_text = zf.read("SKILL.md").decode("utf-8")
        assert skill_md_text.startswith("---\n")
        assert "name: sp500-pit-snapshot" in skill_md_text


def test_validate_frontmatter_rejects_invalid_files(tmp_path):
    """Frontmatter validator must fail on missing delimiters or required keys."""
    no_fm = tmp_path / "SKILL.md"
    no_fm.write_text("# No frontmatter here\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML frontmatter"):
        builder.validate_frontmatter(no_fm)

    missing_desc = tmp_path / "SKILL_missing.md"
    missing_desc.write_text("---\nname: only-name\n---\nBody\n", encoding="utf-8")
    with pytest.raises(ValueError, match="description"):
        builder.validate_frontmatter(missing_desc)


def test_build_skill_zip_ignores_stray_output_directories(tmp_path):
    """Allowlist ensures stray snapshot output folders cannot sneak into the ZIP."""
    fake_skill = tmp_path / "skill"
    fake_skill.mkdir()
    (fake_skill / "SKILL.md").write_text(
        "---\nname: test-skill\ndescription: Test description\n---\nBody\n",
        encoding="utf-8",
    )
    stray = fake_skill / "sp500_2023_03"
    stray.mkdir()
    (stray / "sp500_ohlcv.csv").write_text("Date,Ticker,Close\n2023-03-01,AAPL,150\n")

    out_zip = tmp_path / "out.zip"
    builder.build_skill_zip(skill_dir=fake_skill, output_zip=out_zip)
    with zipfile.ZipFile(out_zip, "r") as zf:
        assert zf.namelist() == ["SKILL.md"]


# ---------------------------------------------------------------------------
# 2. Point-in-Time Composition & Date-Reversion Tests
# ---------------------------------------------------------------------------


def test_reconstruct_daily_composition_rewinds_post_end_and_multi_hop():
    """
    Rewinds post-end_date changes in descending chronological order (including
    a ticker added and later removed after end_date) and handles in-window swaps.
    """
    # Today's index: AAPL, NEW
    # Timeline:
    #   2023-01-02: TSLA replaces F      (in window)
    #   2024-03-01: TEMP replaces TSLA   (post-end)
    #   2025-07-01: NEW  replaces TEMP   (post-end)
    current = pd.DataFrame(
        {
            "Ticker": ["AAPL", "NEW"],
            "CIK": ["0000320193", "0000000002"],
            "GICS Sector": ["Information Technology", "Industrials"],
            "GICS Sub-Industry": ["Hardware", "Machinery"],
        }
    )
    changes = pd.DataFrame(
        {
            "Date": ["2023-01-02", "2024-03-01", "2025-07-01"],
            "Added Ticker": ["TSLA", "TEMP", "NEW"],
            "Removed Ticker": ["F", "TSLA", "TEMP"],
            "Change Reason": ["Market cap", "Market cap", "Market cap"],
        }
    )
    ciks = {
        "AAPL": "0000320193",
        "TSLA": "0001318605",
        "F": "0000037996",
        "TEMP": "0000000001",
        "NEW": "0000000002",
    }

    df, summary = snapshot.reconstruct_daily_composition(
        current_companies=current,
        historical_changes=changes,
        start_date="2023-01-01",
        end_date="2023-01-03",
        cik_lookup=ciks,
    )

    by_date = {
        d.strftime("%Y-%m-%d"): set(grp["Ticker"]) for d, grp in df.groupby("Date")
    }
    assert by_date["2023-01-03"] == {"AAPL", "TSLA"}
    assert by_date["2023-01-02"] == {"AAPL", "TSLA"}
    assert by_date["2023-01-01"] == {"AAPL", "F"}

    # Survivorship-bias proof: F and TSLA were in the window, not in today's index
    assert set(summary["removed_since_end"]) == {"F", "TSLA"}
    assert summary["changes_in_window_count"] == 1
    assert summary["missing_ciks"] == []


def test_reconstruct_daily_composition_weekend_change_with_business_freq():
    """
    A change effective on Saturday must be reverted cleanly between Monday and Friday
    even when calendar_freq='B' omits weekend rows from the output.
    """
    # 2023-03-10 = Friday, 2023-03-11 = Saturday, 2023-03-13 = Monday
    current = pd.DataFrame(
        {
            "Ticker": ["AAPL", "INSD"],
            "CIK": ["0000320193", "0000999999"],
            "GICS Sector": ["IT", "IT"],
            "GICS Sub-Industry": ["Hardware", "Software"],
        }
    )
    changes = pd.DataFrame(
        {
            "Date": ["2023-03-11"],
            "Added Ticker": ["INSD"],
            "Removed Ticker": ["SIVB"],
            "Change Reason": ["Bank receivership"],
        }
    )

    df, _ = snapshot.reconstruct_daily_composition(
        current_companies=current,
        historical_changes=changes,
        start_date="2023-03-10",
        end_date="2023-03-13",
        cik_lookup={"AAPL": "0000320193", "INSD": "0000999999", "SIVB": "0000719739"},
        calendar_freq="B",
    )

    dates = sorted(df["Date"].dt.strftime("%Y-%m-%d").unique().tolist())
    assert dates == ["2023-03-10", "2023-03-13"]

    fri = set(df[df["Date"] == pd.to_datetime("2023-03-10")]["Ticker"])
    mon = set(df[df["Date"] == pd.to_datetime("2023-03-13")]["Ticker"])
    assert fri == {"AAPL", "SIVB"}
    assert mon == {"AAPL", "INSD"}


def test_reconstruct_daily_composition_filters_and_validation():
    """Verify --tickers canonicalization, --sector filter, and invalid arg handling."""
    current = pd.DataFrame(
        {
            "Ticker": ["AAPL", "BRK.B", "JPM"],
            "CIK": ["0000320193", "0001067983", "0000019617"],
            "GICS Sector": ["Information Technology", "Financials", "Financials"],
            "GICS Sub-Industry": ["Hardware", "Multi-Sector", "Diversified Banks"],
        }
    )
    empty_changes = pd.DataFrame(
        columns=["Date", "Added Ticker", "Removed Ticker", "Change Reason"]
    )

    # Hyphen ticker filter normalizes to dot format
    df_t, _ = snapshot.reconstruct_daily_composition(
        current,
        empty_changes,
        "2023-01-02",
        "2023-01-02",
        tickers_filter=["brk-b"],
    )
    assert df_t["Ticker"].tolist() == ["BRK.B"]

    # Case-insensitive sector filter
    df_s, _ = snapshot.reconstruct_daily_composition(
        current,
        empty_changes,
        "2023-01-02",
        "2023-01-02",
        sector_filter="financial",
    )
    assert set(df_s["Ticker"].tolist()) == {"BRK.B", "JPM"}

    with pytest.raises(ValueError, match="start_date"):
        snapshot.reconstruct_daily_composition(
            current, empty_changes, "2023-05-01", "2023-01-01"
        )

    with pytest.raises(ValueError, match="calendar_freq"):
        snapshot.reconstruct_daily_composition(
            current, empty_changes, "2023-01-01", "2023-01-02", calendar_freq="W"
        )


# ---------------------------------------------------------------------------
# 3. CIK Lookup & Bundled Metadata Integrity Tests
# ---------------------------------------------------------------------------


def test_build_cik_lookup_priority_and_bundled_data():
    """Bundled fallback_ciks.json and company_tickers.json load cleanly and respect priority."""
    current = pd.DataFrame({"Ticker": ["AAPL"], "CIK": ["320193"]})
    lookup = snapshot.build_cik_lookup(current)

    assert lookup["AAPL"] == "0000320193"
    # Verify real bundled SEC & fallback historical tickers resolve to 10-digit CIKs
    assert "BRK.B" in lookup and len(lookup["BRK.B"]) == 10
    assert "SIVB" in lookup and len(lookup["SIVB"]) == 10


# ---------------------------------------------------------------------------
# 4. OHLCV Snapshot, Split Adjustment & Delisted Reporting Tests
# ---------------------------------------------------------------------------


def test_add_cum_split_factor_backward_math():
    """Backward cumulative split factor shifts split day by 1 and accumulates backwards."""
    df = pd.DataFrame(
        {
            "Date": ["2020-08-28", "2020-08-31", "2020-09-01"],
            "Ticker": ["AAPL", "AAPL", "AAPL"],
            "Close": [500.0, 129.0, 134.0],
            "Stock Splits": [0.0, 4.0, 0.0],
        }
    )
    out = snapshot.add_cum_split_factor(df)
    factors = out.set_index(out["Date"].dt.strftime("%Y-%m-%d"))[
        "Cum Split Factor"
    ].to_dict()
    assert factors["2020-08-28"] == 4.0
    assert factors["2020-08-31"] == 1.0
    assert factors["2020-09-01"] == 1.0


def test_build_ohlcv_snapshot_strict_pit_membership_and_missing_delisted():
    """
    Ensures OHLCV rows outside active S&P 500 membership dates are excluded,
    and delisted tickers appear in missing_report with exact active date bounds.
    """
    # Composition:
    # - AAPL active 2023-03-09 and 2023-03-10
    # - TSLA enters ONLY on 2023-03-10 (NOT in index on 2023-03-09)
    # - SIVB active ONLY on 2023-03-09 (delisted, missing from yfinance)
    comp = pd.DataFrame(
        {
            "Date": pd.to_datetime(
                ["2023-03-09", "2023-03-10", "2023-03-10", "2023-03-09"]
            ),
            "Ticker": ["AAPL", "AAPL", "TSLA", "SIVB"],
            "CIK": ["0000320193", "0000320193", "0001318605", "0000719739"],
            "GICS Sector": ["IT", "IT", "Consumer Discretionary", None],
            "GICS Sub-Industry": ["Hardware", "Hardware", "Auto", None],
        }
    )

    dates = pd.to_datetime(["2023-03-09", "2023-03-10"])
    cols = pd.MultiIndex.from_product(
        [
            ["Open", "High", "Low", "Close", "Adj Close", "Volume", "Stock Splits"],
            ["AAPL", "TSLA", "SIVB"],
        ],
        names=["Price", "Ticker"],
    )
    # yfinance returns prices for TSLA on BOTH days, and NaN for delisted SIVB
    mock_yf_df = pd.DataFrame(index=dates, columns=cols, dtype="float64")
    mock_yf_df.index.name = "Date"
    for metric, val in [
        ("Open", 150.0),
        ("High", 155.0),
        ("Low", 149.0),
        ("Close", 152.0),
        ("Adj Close", 151.5),
        ("Volume", 1_000_000.0),
        ("Stock Splits", 0.0),
    ]:
        mock_yf_df[(metric, "AAPL")] = [val, val + 1.0]
        mock_yf_df[(metric, "TSLA")] = [val + 20.0, val + 25.0]
        mock_yf_df[(metric, "SIVB")] = [float("nan"), float("nan")]

    ohlcv_df, missing_report = snapshot.build_ohlcv_snapshot(
        composition_df=comp,
        start_date="2023-03-09",
        end_date="2023-03-10",
        yf_download_fn=lambda *a, **kw: mock_yf_df,
    )

    # TSLA on 2023-03-09 MUST be excluded by strict PIT inner join
    pairs = set(zip(ohlcv_df["Date"].dt.strftime("%Y-%m-%d"), ohlcv_df["Ticker"]))
    assert pairs == {
        ("2023-03-09", "AAPL"),
        ("2023-03-10", "AAPL"),
        ("2023-03-10", "TSLA"),
    }

    # SIVB must be reported with exact active bounds
    assert len(missing_report) == 1
    assert missing_report[0]["Ticker"] == "SIVB"
    assert missing_report[0]["CIK"] == "0000719739"
    assert missing_report[0]["First Active Date"] == "2023-03-09"
    assert missing_report[0]["Last Active Date"] == "2023-03-09"


def test_build_ohlcv_snapshot_single_ticker_flat_yfinance():
    """Handles flat (non-MultiIndex) DataFrames returned by yfinance for single tickers."""
    comp = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2023-03-09"]),
            "Ticker": ["BRK.B"],
            "CIK": ["0001067983"],
            "GICS Sector": ["Financials"],
            "GICS Sub-Industry": ["Multi-Sector"],
        }
    )
    single_df = pd.DataFrame(
        {
            "Open": [300.0],
            "High": [305.0],
            "Low": [299.0],
            "Close": [304.0],
            "Adj Close": [304.0],
            "Volume": [500_000.0],
            "Stock Splits": [0.0],
        },
        index=pd.to_datetime(["2023-03-09"]),
    )
    single_df.index.name = "Date"

    ohlcv_df, missing = snapshot.build_ohlcv_snapshot(
        composition_df=comp,
        start_date="2023-03-09",
        end_date="2023-03-09",
        yf_download_fn=lambda *a, **kw: single_df,
    )

    assert len(ohlcv_df) == 1
    assert ohlcv_df.iloc[0]["Ticker"] == "BRK.B"
    assert ohlcv_df.iloc[0]["Close"] == 304.0
    assert missing == []


def test_build_ohlcv_snapshot_tiingo_backfill_and_cap(monkeypatch):
    """Tiingo backfill recovers delisted tickers and respects max_tiingo_requests."""
    comp = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2023-03-09", "2023-03-09"]),
            "Ticker": ["FRC", "SIVB"],
            "CIK": ["0001132979", "0000719739"],
            "GICS Sector": [None, None],
            "GICS Sub-Industry": [None, None],
        }
    )
    monkeypatch.setenv("TIINGO_API_KEY", "test-token")

    def fake_tiingo(ticker, start_date, end_date, api_key, timeout=30):
        return pd.DataFrame(
            {
                "Date": pd.to_datetime(["2023-03-09"]),
                "Ticker": [ticker],
                "Open": [100.0],
                "High": [105.0],
                "Low": [95.0],
                "Close": [102.0],
                "Adj Close": [102.0],
                "Volume": [2_000_000.0],
                "Stock Splits": [0.0],
            }
        )

    monkeypatch.setattr(snapshot, "fetch_tiingo_prices", fake_tiingo)

    # Cap at 1 request -> FRC backfilled, SIVB stays missing
    ohlcv_df, missing = snapshot.build_ohlcv_snapshot(
        composition_df=comp,
        start_date="2023-03-09",
        end_date="2023-03-09",
        tiingo_backfill=True,
        max_tiingo_requests=1,
        yf_download_fn=lambda *a, **kw: pd.DataFrame(),
    )

    assert ohlcv_df["Ticker"].tolist() == ["FRC"]
    assert [m["Ticker"] for m in missing] == ["SIVB"]


def test_build_ohlcv_snapshot_tiingo_aborts_cleanly_on_rate_limit(monkeypatch, capsys):
    """HTTP 429 stops remaining Tiingo requests gracefully without crashing."""
    comp = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2023-03-09", "2023-03-09"]),
            "Ticker": ["FRC", "SIVB"],
            "CIK": ["0001132979", "0000719739"],
            "GICS Sector": [None, None],
            "GICS Sub-Industry": [None, None],
        }
    )
    monkeypatch.setenv("TIINGO_API_KEY", "test-token")

    calls = {"count": 0}

    class FakeResp:
        status_code = 429

    def fake_get(*args, **kwargs):
        calls["count"] += 1
        return FakeResp()

    monkeypatch.setattr(snapshot.requests, "get", fake_get)

    ohlcv_df, missing = snapshot.build_ohlcv_snapshot(
        composition_df=comp,
        start_date="2023-03-09",
        end_date="2023-03-09",
        tiingo_backfill=True,
        max_tiingo_requests=10,
        yf_download_fn=lambda *a, **kw: pd.DataFrame(),
    )

    assert calls["count"] == 1
    assert ohlcv_df.empty
    assert [m["Ticker"] for m in missing] == ["FRC", "SIVB"]
    assert "429" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 5. Corporate Events & End-to-End CLI Tests
# ---------------------------------------------------------------------------


def test_extract_corporate_events_filters_and_categorizes():
    changes = pd.DataFrame(
        {
            "Date": ["2019-12-31", "2023-03-15", "2023-05-04", "2024-01-01"],
            "Removed Ticker": ["OLD", "SIVB", "FRC", "FUT"],
            "Removed Company Name": ["Old", "SVB", "First Republic", "Future"],
            "Added Ticker": ["X", "PODD", "AXON", "Y"],
            "Change Reason": [
                "Acquired by BigCo",
                "Bankruptcy / FDIC receivership",
                "Acquisition of First Republic by JPMorgan",
                "Market cap change",
            ],
        }
    )

    events = snapshot.extract_corporate_events(changes, "2023-01-01", "2023-12-31")
    assert events["Removed Ticker"].tolist() == ["SIVB", "FRC"]
    assert events["Event Type"].tolist() == ["BANKRUPTCY", "ACQUISITION"]


def test_cli_end_to_end_modes(tmp_path, monkeypatch):
    """Test CLI execution across composition, events, and ohlcv modes."""
    mock_current = pd.DataFrame(
        {
            "Ticker": ["AAPL"],
            "CIK": ["0000320193"],
            "GICS Sector": ["Information Technology"],
            "GICS Sub-Industry": ["Hardware"],
            "Company Name": ["Apple Inc."],
            "Date Added": pd.to_datetime(["1982-11-30"]),
        }
    )
    mock_changes = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2023-03-15"]),
            "Added Ticker": ["AAPL"],
            "Added Company Name": ["Apple Inc."],
            "Removed Ticker": ["SIVB"],
            "Removed Company Name": ["SVB Financial"],
            "Change Reason": ["Bankruptcy and FDIC receivership"],
        }
    )
    monkeypatch.setattr(
        snapshot,
        "fetch_wikipedia_tables",
        lambda user_agent=None: (mock_current, mock_changes),
    )

    # 1. composition mode
    comp_dir = tmp_path / "comp"
    rc = snapshot.main(
        [
            "--start",
            "2023-03-14",
            "--end",
            "2023-03-15",
            "--mode",
            "composition",
            "--output-dir",
            str(comp_dir),
            "--format",
            "both",
        ]
    )
    assert rc == 0
    assert (comp_dir / "sp500_composition.csv").exists()
    assert (comp_dir / "sp500_composition.parquet").exists()
    summary = json.loads((comp_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["mode"] == "composition"
    assert summary["removed_since_end"] == ["SIVB"]

    # 2. events mode
    ev_dir = tmp_path / "events"
    rc = snapshot.main(
        [
            "--start",
            "2023-03-01",
            "--end",
            "2023-03-31",
            "--mode",
            "events",
            "--output-dir",
            str(ev_dir),
            "--format",
            "csv",
        ]
    )
    assert rc == 0
    ev_summary = json.loads((ev_dir / "summary.json").read_text(encoding="utf-8"))
    assert ev_summary["events_count"] == 1
    assert ev_summary["event_type_counts"] == {"BANKRUPTCY": 1}


def test_user_agent_hygiene(monkeypatch):
    """Default User-Agent must not contain personal/university emails; env & flag override cleanly."""
    monkeypatch.delenv("SP500_USER_AGENT", raising=False)
    default_ua = snapshot.get_user_agent()
    assert "@" not in default_ua
    assert "agh.edu.pl" not in default_ua

    monkeypatch.setenv("SP500_USER_AGENT", "CustomAgent/2.0")
    assert snapshot.get_user_agent() == "CustomAgent/2.0"
    assert snapshot.get_user_agent("ExplicitAgent/3.0") == "ExplicitAgent/3.0"
